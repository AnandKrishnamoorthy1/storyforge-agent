"""Single Strands story agent using OpenAI, with validated state and a demo fallback."""
from __future__ import annotations

import json
import logging
import os
import re
from difflib import SequenceMatcher
from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)
STORY_LENGTH = 8
MAX_GENERATION_ATTEMPTS = 3


class StoryGenerationError(RuntimeError):
    """Raised when no candidate passes validation and the quality review."""


class SceneReview(BaseModel):
    continuity: int = Field(ge=1, le=5)
    choice_fit: int = Field(ge=1, le=5)
    cause_and_effect: int = Field(ge=1, le=5)
    story_direction: int = Field(ge=1, le=5)
    clarity: int = Field(ge=1, le=5)
    feedback: str = Field(max_length=600)

    @property
    def passes_threshold(self) -> bool:
        return min(self.continuity, self.choice_fit, self.cause_and_effect,
                   self.story_direction, self.clarity) >= 4


class StoryState(BaseModel):
    location: str = Field(max_length=120)
    clues: list[str] = Field(default_factory=list, max_length=12)
    items: list[str] = Field(default_factory=list, max_length=12)
    story_frame: str = ""
    character_goal: str = ""
    central_question: str = ""
    arc_plan: str = Field(default="", max_length=500)
    summary: str = Field(max_length=600)


class SceneOutput(BaseModel):
    scene: str = Field(description="A short, coherent scene with no more than four sentences and 75 words total. Put one sentence on each line.")
    voice_direction: str = Field(description="Short narration mood cue")
    story_frame: str = Field(description="Stable one-sentence premise for this story")
    character_goal: str = Field(description="The protagonist's current goal")
    central_question: str = Field(description="The main mystery or story question")
    arc_plan: str = Field(default="", description="A stable, spoiler-light path from the opening mystery to a satisfying resolution")
    is_ending: bool = Field(default=False, description="True only when the main story question is clearly resolved")
    choices: list[str] = Field(max_length=4, description="Either no choices for a quiet transition, or two to four distinct actions. Every action must name an exact person, object, clue, or place already stated in the scene.")
    location: str = Field(description="Current story location")
    clues: list[str] = Field(max_length=12)
    items: list[str] = Field(max_length=12)
    summary: str = Field(description="Short summary of important story events")

    @model_validator(mode="before")
    @classmethod
    def simplify_vocabulary(cls, values):
        if not isinstance(values, dict):
            return values
        replacements = {
            r"\bledger\b": "book",
            r"\bclasp\b": "metal catch",
            r"\barchivist\b": "librarian",
            r"\bbrass\b": "metal",
            r"\bspiral stairs?\b": "stairs",
            r"\bspiral staircase\b": "stairs",
            r"\bcorridor\b": "hall",
            r"\btome\b": "book",
            r"\bfootfalls\b": "steps",
            r"\bominous\b": "strange",
        }
        def simplify(text):
            for pattern, replacement in replacements.items():
                text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
            return text
        cleaned = dict(values)
        for key, value in cleaned.items():
            if isinstance(value, str):
                cleaned[key] = simplify(value)
            elif isinstance(value, list):
                cleaned[key] = [simplify(item) if isinstance(item, str) else item for item in value]
        return cleaned

    @field_validator("choices")
    @classmethod
    def choices_are_useful(cls, value):
        if value and not 2 <= len(value) <= 4:
            raise ValueError("A decision scene must have two to four choices")
        if any(not choice.strip() or len(choice) > 120 for choice in value):
            raise ValueError("Each choice must be a non-empty action under 120 characters")
        if any(len(choice.split()) > 12 for choice in value):
            raise ValueError("Keep each choice to 12 words or fewer")
        if not value:
            return value
        if len({choice.strip().casefold() for choice in value}) != len(value):
            raise ValueError("Choices must be distinct")
        return value

    @model_validator(mode="after")
    def validate_grounded_choices(self):
        if not 20 <= len(self.scene) <= 900:
            raise ValueError("Scene must be 20–900 characters")
        # Keep scenes compact for narration, while allowing the model some room
        # to finish a thought without rejecting an otherwise good scene.
        if len(self.scene.split()) > 75:
            raise ValueError("Scene must be no more than 75 words")
        sentence_count = len(re.findall(r"[.!?](?:[’”\"']?)(?:\s|$)", self.scene))
        if sentence_count > 4:
            raise ValueError("Scene must have no more than four sentences")
        if not self.location.strip() or len(self.location) > 120:
            raise ValueError("Location must be 1–120 characters")
        if not self.story_frame.strip() or len(self.story_frame) > 240:
            raise ValueError("Story premise must be clear and no more than 240 characters")
        if not self.character_goal.strip() or len(self.character_goal) > 180:
            raise ValueError("Character goal must be clear and no more than 180 characters")
        if not self.central_question.strip() or len(self.central_question) > 180:
            raise ValueError("Central story question must be clear and no more than 180 characters")
        if len(self.arc_plan) > 500:
            raise ValueError("Story arc plan must be no more than 500 characters")
        if self.is_ending and self.choices:
            raise ValueError("An ending must not offer more choices")
        if not self.summary.strip() or len(self.summary) > 600:
            raise ValueError("Summary must be 1–600 characters")
        if not self.choices:
            return self
        _choice_anchors(self.scene, self.choices)
        scene_words = {word.casefold() for word in re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?", self.scene)}
        person_directed_action = re.compile(
            r"\b(?:ask|talk\s+to|speak\s+to|tell|show|call(?:\s+for)?|question|contact|meet)\s+"
            r"(?:the|a|an)\s+([A-Za-z][A-Za-z'-]*)\b",
            re.IGNORECASE,
        )
        for choice in self.choices:
            match = person_directed_action.search(choice)
            if match and match.group(1).casefold() not in scene_words:
                raise ValueError(
                    f"Choice refers to a person not introduced in the scene: {match.group(1)}. "
                    "Remove that person from the choice or introduce them in the scene first."
                )
        return self

    def apply_to(self, previous: StoryState) -> dict:
        # The model proposes state, but code bounds and normalizes what is persisted.
        clues = list(dict.fromkeys([*previous.clues, *self.clues]))[-12:]
        items = list(dict.fromkeys([*previous.items, *self.items]))[-12:]
        return StoryState(
            location=self.location.strip(), clues=clues, items=items,
            story_frame=previous.story_frame or self.story_frame.strip(),
            character_goal=previous.character_goal or self.character_goal.strip(),
            central_question=previous.central_question or self.central_question.strip(),
            arc_plan=previous.arc_plan or self.arc_plan.strip() or (
                f"Follow the clues to achieve this goal: {self.character_goal.strip()} "
                f"Answer the central question, reveal its cause, and resolve it clearly: {self.central_question.strip()}"
            ),
            summary=self.summary.strip(),
        ).model_dump()


DEMO = {
    "mystery": [
        ("Rain taps the windows of the Bellweather Hotel in Longwood. Miles steps inside, tired after a day of business meetings. The quiet lobby smells of wet coats. As the clerk hands him a room key, a second key falls beside a note: ‘Room 12 does not exist.’", "The Bellweather Hotel"),
        ("The old lift rings by itself. Its doors open to a dark hall. At the end, the number 12 shines.", "The hidden floor"),
        ("A clock ticks behind Room 12's door. Then it stops. Someone inside whispers your name.", "Room 12"),
    ],
    "fantasy": [
        ("At sunset, you reach the edge of Brindle's forest. You have lost the road, and your map is no help. A silver fox steps from the trees and drops a cracked acorn at your feet. ‘The river has forgotten its name,’ it says.", "Moonlit wood"),
        ("The fox waits under a tree. The acorn glows in its paw. A voice in the woods calls your name.", "The blue path"),
        ("The river shines above the valley. A bridge of roots reaches toward you. A lantern swings on the far bank, with no one there.", "The sky river"),
    ],
    "sci-fi": [
        ("You pilot a survey shuttle to Nacre, a quiet ocean planet. Your job is to check the research station, which has stopped sending reports. As you enter orbit, the station flashes your ship's distress signal. Your console says the signal comes from inside your shuttle.", "Orbit above Nacre"),
        ("The station doors open. A screen shows your shuttle outside. A warning appears: ‘Do not let yourself aboard.’ The lock clicks shut.", "The research station"),
        ("A small figure stands behind the glass in your flight suit. It raises one hand. Your hand rises too.", "The observation deck"),
    ],
}

OPENING_CHOICES = {
    "mystery": ("Ask the clerk about Room 12", "Inspect the brass key", "Read the note beside the key"),
    "fantasy": ("Ask the fox about the river", "Examine the cracked acorn", "Enter Brindle's forest"),
    "sci-fi": ("Trace the signal inside your shuttle", "Scan your shuttle for the signal", "Contact the silent station"),
}
SECOND_CHOICES = {
    "mystery": ("Ask who last stayed in Room 12", "Ride the lift to the hidden floor", "Read the number on the brass key"),
    "fantasy": ("Ask the fox where the voice came from", "Follow the blue path", "Hold the acorn up to the light"),
    "sci-fi": ("Enter the research station", "Replay the warning message", "Follow the signal to the docking bay"),
}
THIRD_CHOICES = {
    "mystery": ("Open the door marked 12", "Ask who is whispering", "Inspect the clock behind the door"),
    "fantasy": ("Cross the root bridge", "Follow the swinging lantern", "Call across the river"),
    "sci-fi": ("Approach the figure behind the glass", "Check your reflection", "Scan the glass for a signal"),
}
CONTINUATION_CHOICES = {
    "mystery": (
        ("Open the door", "Follow the whisper downstairs", "Wind the stopped clock"),
        ("Look behind the mirror", "Open the wardrobe", "Read the room register"),
        ("Return to the lobby", "Follow the wet footprints", "Unlock the next door"),
    ),
    "fantasy": (
        ("Cross the root bridge", "Follow the lantern", "Show the acorn the river"),
        ("Ask the fox about the bell", "Enter the tower", "Call to the lantern keeper"),
        ("Climb the tower stairs", "Return the acorn to the river", "Follow the fox's shadow"),
    ),
    "sci-fi": (
        ("Open the observation hatch", "Answer the figure", "Scan the signal again"),
        ("Check the shuttle log", "Follow the signal below", "Ask the drone about the message"),
        ("Open the lower hatch", "Send a reply to the figure", "Search the station map"),
    ),
}


def _continue_demo(genre: str, choice: str, chapter: int):
    action = choice.lower()
    phase = (chapter - 4) % 3
    if genre == "mystery":
        scenes = [
            ("The hall is cold. A door, a stopped clock, wet footprints, and a whisper wait ahead.", "Room 12 hallway"),
            ("A green lamp lights a small office beyond the mirror. A wardrobe stands by the desk, where the guest book lies open.", "Room 12 office"),
            ("The lift returns to the lobby, where the clerk waits with a key like yours. Wet prints lead to another door.", "The hotel lobby"),
        ]
        if "whisper" in action or "voice" in action:
            ending = "The voice says, ‘You are getting close.’"
        elif "clock" in action or "wind" in action:
            ending = "The clock starts, and its hands point to midnight."
        elif "mirror" in action or "reflection" in action:
            ending = "Your reflection turns toward the door and mouths a name."
        elif "register" in action or "guest" in action:
            ending = "Fresh ink appears: ‘Do not trust the clerk.’"
        elif "footprint" in action:
            ending = "The wet prints stop at a blank wall, where three knocks answer from the other side."
        else:
            ending = "The metal key grows warm, and a lock clicks open nearby."
        location = scenes[phase][1]
    elif genre == "fantasy":
        scenes = [
            ("The river shines below the root bridge. The fox's shadow points to a lantern, and the acorn glows in your pocket.", "The sky river"),
            ("The fox follows the lantern to a silver tower. A bell rings inside as a tiny keeper waves from a high window.", "The lantern tower"),
            ("The acorn opens in your palm, and a tiny star settles in the fox's shadow. Across the river, stone stairs climb to a tower.", "The far riverbank"),
        ]
        if "lantern" in action or "light" in action:
            ending = "The lantern brightens and floats toward the tower, leaving a trail of blue sparks."
        elif "fox" in action or "shadow" in action:
            ending = "The fox's shadow steps away and bows; the fox looks afraid."
        elif "river" in action or "acorn" in action:
            ending = "The water speaks your name, and the fox falls quiet as if it knows the voice."
        elif "tower" in action or "stairs" in action:
            ending = "The bell rings again, and a warm light appears in the tower's highest window."
        else:
            ending = "The bridge shifts beneath your feet, making a path toward the far bank."
        location = scenes[phase][1]
    else:
        scenes = [
            ("The glass hums as a figure in your shuttle raises a hand. A warning light blinks over the hatch, and the distress signal crackles.", "Nacre observation deck"),
            ("The map shows a path to the lower lab. The drone turns toward the airlock as a message, shuttle log, and pulsing signal flash on screen.", "Lower research lab"),
            ("The shuttle lights turn on as the station map shows a message: ‘I found the way home.’ A figure appears while a hatch unlocks.", "Nacre docking bay"),
        ]
        if "signal" in action or "scan" in action:
            ending = "The signal moves to the lower lab, where the station map shows no room."
        elif "figure" in action or "answer" in action or "reply" in action:
            ending = "The figure writes, ‘You already know me,’ but your reflection does not move."
        elif "hatch" in action or "lower" in action or "below" in action:
            ending = "The hatch unlocks. Cold blue light spills up from the level below."
        elif "drone" in action or "message" in action:
            ending = "The drone repeats the warning in your voice: ‘Thank you.’"
        else:
            ending = "The ship answers with three quiet flashes. The station lights flash back in reply."
        location = scenes[phase][1]
    text = scenes[phase][0] + "\n" + ending
    return text, location, CONTINUATION_CHOICES[genre][phase]


def _narration_bridge_demo(genre: str, chapter: int):
    bridges = {
        "mystery": ("A bell rings in the lobby. The clerk calls your name. You turn back; Room 12's door is gone, and the metal key feels warm.", "The hidden floor", ("Follow the clerk downstairs", "Search the wall for Room 12", "Examine the metal key")),
        "fantasy": ("The river falls silent. Blue light rises from the acorn and draws a path toward the tower. The fox waits beside the root bridge, listening.", "The sky river", ("Follow the blue light", "Ask the fox what it hears", "Cross the root bridge")),
        "sci-fi": ("The station lights return. The shuttle's signal moves across the map toward a locked hatch. The drone turns to face you.", "The research station", ("Follow the signal on the map", "Open the locked hatch", "Ask the drone what it sees")),
    }
    text, location, choices = bridges[genre]
    return text, location, choices


_CHOICE_STOP_WORDS = {"a", "an", "about", "after", "again", "and", "are", "as", "ask", "at", "back", "be", "before", "beside", "but", "by", "call", "can", "check", "closely", "compare", "cross", "do", "down", "enter", "examine", "for", "from", "follow", "he", "her", "his", "how", "i", "in", "inside", "into", "is", "it", "its", "look", "me", "my", "of", "on", "open", "or", "our", "read", "return", "search", "she", "show", "the", "their", "them", "there", "they", "this", "to", "try", "turn", "up", "use", "was", "we", "were", "what", "when", "where", "who", "why", "with", "you", "your"}


def _choice_anchors(scene: str, choices: list[str]) -> list[str]:
    def normalize(word: str) -> str:
        word = word.casefold().replace("’", "'")
        if len(word) > 4 and word.endswith("ies"):
            return word[:-3] + "y"
        if len(word) > 4 and word.endswith("ves"):
            return word[:-3] + "f"
        if len(word) > 4 and word.endswith(("ches", "shes", "xes", "zes")):
            return word[:-2]
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            return word[:-1]
        return word

    raw_scene_words = re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?", scene)
    scene_words = {normalize(word) for word in raw_scene_words}
    scene_terms = [word for word in raw_scene_words
                   if word.casefold() not in _CHOICE_STOP_WORDS and len(word) > 2]
    allowed_terms = ", ".join(dict.fromkeys(scene_terms[:14])) or "(no usable details)"
    anchors = []
    for choice in choices:
        words = re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?", choice)
        candidates = [word for word in words if normalize(word) in scene_words and word.casefold() not in _CHOICE_STOP_WORDS]
        if not candidates:
            raise ValueError(
                f"Choice does not refer to a concrete detail in its scene: {choice}. "
                f"Scene words you may reuse: {allowed_terms}. Rewrite the choice using the same person, object, clue, or place "
                "named in the scene. Do not substitute a related object (for example, shelves for books), add an unmentioned "
                "detail (for example, a fallen book), or invent a new person, object, clue, or place."
            )
        anchors.append(max(candidates, key=len))
    return anchors


def _safe_demo_choices(scene: str, choices) -> list[str]:
    """Keep the mock story playable even when a canned option drifts from its scene."""
    choices = list(choices)
    if not choices:
        return []
    valid = []
    for choice in choices:
        try:
            _choice_anchors(scene, [choice])
            valid.append(choice)
        except ValueError:
            continue
    if len(valid) == len(choices):
        return valid

    extra_stop_words = {"along", "also", "always", "around", "away", "because", "between", "came", "come", "could", "each", "ever", "every", "get", "give", "goes", "going", "have", "here", "just", "like", "made", "make", "many", "more", "most", "much", "near", "only", "other", "over", "same", "some", "such", "than", "that", "then", "these", "those", "through", "under", "until", "very", "want", "which", "while", "would"}
    action_words = {"ask", "check", "compare", "examine", "follow", "inspect", "open", "read", "return", "search", "show", "study", "take", "touch", "try", "look", "move"}
    weak_details = {"dark", "old", "new", "green", "blue", "red", "small", "large", "quiet", "empty", "warm", "cold", "wet", "fresh", "golden", "silver", "hidden", "silent", "single", "last", "high", "low", "deep", "still", "locked", "strange", "little", "bright"}
    scene_terms = list(dict.fromkeys(
        word for word in re.findall(r"[A-Za-z0-9]+(?:['’][A-Za-z]+)?", scene)
        if len(word) >= 3 and word.islower() and word.casefold() not in _CHOICE_STOP_WORDS
        and word.casefold() not in extra_stop_words and word.casefold() not in action_words
        and word.casefold() not in weak_details
    ))
    result = list(valid)
    templates = ("Look at the {term}", "Ask about the {term}", "Move toward the {term}", "Examine the {term}")
    index = 0
    target_count = min(4, max(2, len(choices)))
    while len(result) < target_count and scene_terms:
        term = scene_terms[index % len(scene_terms)]
        option = templates[(index // len(scene_terms)) % len(templates)].format(term=term)
        index += 1
        if option.casefold() not in {item.casefold() for item in result}:
            result.append(option)
    return result[:4] if len(result) >= 2 else []


def _repeats_prior_scene(scene: str, history: list[dict]) -> bool:
    current = " ".join(re.findall(r"[a-z0-9]+", scene.casefold()))
    if not current:
        return False
    for event in history:
        previous = " ".join(re.findall(r"[a-z0-9]+", str(event.get("scene", "")).casefold()))
        if previous and SequenceMatcher(None, current, previous).ratio() >= 0.90:
            return True
    return False


def _demo(genre: str, character: str, state: StoryState, choice: Optional[str], opening: bool, history: list, chapter: int):
    index = min(chapter - 1, 2)
    if chapter >= 4 and choice:
        text, location, choices = _continue_demo(genre, choice, chapter)
    elif chapter >= 4 and choice is None:
        text, location, choices = _narration_bridge_demo(genre, chapter)
    else:
        text, location = DEMO[genre][index]
        choices = (OPENING_CHOICES if chapter == 1 else SECOND_CHOICES if chapter == 2 else THIRD_CHOICES)[genre]
    if chapter >= 4 and chapter % 4 == 0:
        choices = ()
    if character and opening:
        if genre == "mystery":
            text = text.replace("Miles", character)
        else:
            text = f"{character}, {text[0].lower()}{text[1:]}"
    # Make the first choice change the next reveal, so demo mode feels responsive too.
    if not opening and index == 1 and history:
        first_choice = history[-1]["choice"].lower()
        if genre == "mystery":
            if "clerk" in first_choice or "ask" in first_choice or "question" in first_choice:
                reveal = "‘Room 12 was sealed years ago,’ says the clerk. He hurries to the lift, but its doors open first. A button marked 12 glows inside."
                choices = ("Press the glowing 12 button", "Ask why Room 12 was sealed", "Inspect the lift panel")
            elif "note" in first_choice:
                reveal = "The note is on the back of a hotel receipt. Your name is written in blue ink. The receipt is dated tomorrow."
                choices = ("Read your name in blue ink", "Show the receipt to the clerk", "Check tomorrow's date")
            elif "key" in first_choice or "inspect" in first_choice:
                reveal = "The brass key feels cold in your palm. Its small tag reads 12. The old lift rings, and a new button appears on its dark panel."
                choices = ("Press the new lift button", "Read the number on the brass key", "Compare the key tag with 12")
            elif "book" in first_choice or "guest" in first_choice:
                reveal = "Tonight's guest book lists a Room 12 visitor. The name is yours, dated tomorrow. The clerk says you checked in alone."
                choices = ("Show the guest entry to the clerk", "Check the date beside your name", "Ask why your name is listed")
            elif "signal" in first_choice or "follow" in first_choice or "passage" in first_choice:
                reveal = "You follow the sound to the end of the hall. It stops at the door marked 12. Three slow knocks come from inside."
            else:
                reveal = "You step closer to read it. The brass number is wet, and a line of water runs from it toward your shoes."
        elif genre == "fantasy":
            if "path" in first_choice or "follow" in first_choice or "wood" in first_choice or "forest" in first_choice:
                reveal = "You enter the wood. A blue path leads to a still pond. Your reflection holds an unbroken acorn, but your hands are empty."
                choices = ("Speak to your reflection", "Touch the still pond", "Follow the blue path deeper")
            elif "fox" in first_choice or "ask" in first_choice or "question" in first_choice:
                reveal = "‘The river knows your name,’ says the fox. A voice in the trees calls you. Your shadow points toward a blue path."
                choices = ("Ask the fox about the blue path", "Follow your shadow", "Listen for the call again")
            else:
                reveal = "The acorn cracks open. A golden light flies between the trees. A voice calls your name."
                choices = ("Follow the golden light", "Call to the voice", "Look inside the cracked acorn")
        else:
            if "scan" in first_choice:
                reveal = "Your scan finds a second shuttle beside yours. A distress light blinks in its empty cabin. Its flight ID matches yours."
                choices = ("Zoom in on the second shuttle", "Answer its distress signal", "Compare the two flight IDs")
            elif "signal" in first_choice or "follow" in first_choice or "trace" in first_choice:
                reveal = "You trace the signal to the docking window. Your shuttle floats outside. A figure in your flight suit stands in the cockpit."
                choices = ("Ask the figure to turn around", "Replay the signal", "Inspect the shuttle cockpit")
            elif "ask" in first_choice or "question" in first_choice:
                reveal = "A small drone rolls from the dark. Its speaker uses your voice: ‘You came back.’ The station map shows no crew."
                choices = ("Ask what ‘came back’ means", "Follow the maintenance drone", "Inspect the speaker")
            elif "station" in first_choice or "contact" in first_choice:
                reveal = "A drone answers your call. Its screen says: ‘Two crew members.’ A list of names glows below. You are alone."
                choices = ("Ask where the other crew member is", "Follow the drone", "Check the crew list")
            else:
                reveal = "Your scan finds a second shuttle beside yours. A distress light blinks in its empty cabin. Its flight ID matches yours."
                choices = ("Zoom in on the second shuttle", "Answer its distress signal", "Compare the two flight IDs")
        text = reveal
    if chapter == 3 and choice:
        selected = choice.lower()
        if genre == "mystery":
            if "button" in selected or "lift" in selected or "door" in selected:
                text = "The lift descends below the lobby. Its doors open on a hall marked 12. A keyhole waits in the door, and a clock ticks behind it."
                choices = ("Try the brass key in the door", "Listen to the clock behind the door", "Read the number 12 on the door")
                location = "The hidden floor"
            elif "ask" in selected or "clerk" in selected or "guest" in selected:
                text = "The clerk says Room 12 was sealed after a guest disappeared. He points to the lift, but its doors close before he can explain. A wet footprint appears beside you."
                choices = ("Follow the wet footprint", "Ask the clerk about the missing guest", "Open the lift doors")
                location = "The hotel lobby"
            else:
                text = "The number 12 on the key matches the date beside your name in the guest book. The date reads tomorrow. Above you, the hotel clock strikes once."
                choices = ("Check tomorrow's date in the register", "Compare the number 12 marks", "Follow the sound of the clock")
                location = "The front desk"
        elif genre == "fantasy":
            if "fox" in selected or "ask" in selected or "question" in selected:
                text = "The fox steps onto the blue path. ‘The river knows your name,’ it says. A voice answers from a pond ahead, using the fox's voice."
                choices = ("Ask the fox about the river", "Look into the pond", "Follow the blue path")
                location = "The blue path"
            elif "reflection" in selected or "pond" in selected:
                text = "You look into the pond. Your reflection holds an unbroken acorn. It points toward the far bank, but your own hand points into the forest."
                choices = ("Ask the reflection about the acorn", "Look toward the far bank", "Follow the path into the forest")
                location = "The still pond"
            elif "call" in selected or "voice" in selected:
                text = "You call into the trees. The voice answers from beneath the ground. The fox presses one paw to the earth, and the soil begins to glow."
                choices = ("Ask the fox about the glowing soil", "Listen beneath the ground", "Follow the voice underground")
                location = "The moonlit wood"
            elif "path" in selected or "follow" in selected or "light" in selected:
                text = "The blue path ends at a still pond. Your reflection holds an unbroken acorn. Beside you, the fox's shadow points across the water."
                choices = ("Speak to your reflection", "Touch the still pond", "Follow the fox's shadow")
                location = "The still pond"
            else:
                text = "The acorn opens in your palm. A golden light rises and hovers above the path. The fox bows as if it recognizes the tiny star inside."
                choices = ("Follow the golden light", "Ask the fox about the star", "Look inside the open acorn")
                location = "The forest path"
        else:
            if "replay" in selected:
                text = "You replay the warning. Beneath the static, a voice says, ‘Do not let me aboard.’ The station map marks the signal inside your shuttle."
                choices = ("Replay the warning more slowly", "Check the shuttle on the station map", "Answer the voice in the recording")
                location = "The research station"
            elif "distress" in selected or "answer" in selected:
                text = "You answer the distress signal. The second shuttle's light turns green. A reply appears on your screen: ‘Thank you for coming back.’"
                choices = ("Reply to the message", "Zoom in on the second shuttle", "Check the flight ID")
                location = "Low orbit above Nacre"
            elif "signal" in selected or "trace" in selected:
                text = "The signal leads to the docking window. Your shuttle floats outside, but a figure in your flight suit stands in its cockpit. The station locks the airlock."
                choices = ("Ask the figure to turn around", "Replay the signal", "Inspect the shuttle cockpit")
                location = "The docking window"
            elif "station" in selected or "contact" in selected or "drone" in selected:
                text = "A maintenance drone answers from the dark. Its display reads ‘Crew count: two.’ A crew list glows beneath the message. You are alone in the corridor."
                choices = ("Ask where the other crew member is", "Follow the maintenance drone", "Check the glowing crew list")
                location = "The station corridor"
            else:
                text = "Your scan finds a second shuttle beside yours. Its cabin is empty, but a distress light blinks behind the pilot's seat. The flight ID matches your own."
                choices = ("Zoom in on the second shuttle", "Answer its distress signal", "Compare the two flight IDs")
                location = "Low orbit above Nacre"
    if chapter >= STORY_LENGTH:
        endings = {
            "mystery": ("Behind the clock, you find a letter from the hotel owner's sister. She escaped Room 12 years ago and left the key so someone could uncover the truth. The clerk admits he hid her letters. At sunrise, the locked room opens, empty at last.", "Room 12"),
            "fantasy": ("The fox gives the acorn its true name. Its light flows into the river, and the lost names return, including the fox's own. The river is quiet again. At dawn, you and the fox follow the road to Brindle.", "The riverbank"),
            "sci-fi": ("The figure is a recording left by the missing crew, sent from the shuttle before it vanished. It shows where they landed, alive, on Nacre. You send their location to the station. The signal stops, and the crew answers your call.", "The research station"),
        }
        text, location = endings[genre]
        choices = ()

    clue = {"mystery": "Room 12 note", "fantasy": "cracked acorn", "sci-fi": "signal from inside the shuttle"}[genre]
    clues = list(dict.fromkeys([*state.clues, clue]))
    items = list(state.items)
    if chapter == 1 and genre == "mystery" and "brass key" not in items:
        items.append("brass key")
    if chapter == 1 and genre == "fantasy" and "cracked acorn" not in items:
        items.append("cracked acorn")
    protagonist = character or ("Miles" if genre == "mystery" else "the traveler")
    story_frames = {
        "mystery": f"{protagonist} checks into the Bellweather Hotel in Longwood and finds a key to a room the hotel says does not exist.",
        "fantasy": "A traveler lost on the way to Brindle meets a fox who says the nearby river is forgetting people's names.",
        "sci-fi": "A pilot arrives at the silent Nacre station and discovers its distress signal is coming from inside the pilot's own shuttle.",
    }
    story_goals = {
        "mystery": "Find out who left the Room 12 key and what happened to the room.",
        "fantasy": "Reach Brindle and learn how to restore the river's name.",
        "sci-fi": "Find the missing station crew and identify the source of the signal.",
    }
    story_questions = {
        "mystery": "Who used Room 12, and why does the clerk deny it exists?",
        "fantasy": "Why is the river forgetting names, and how does the fox know you?",
        "sci-fi": "Who sent the signal from inside your shuttle?",
    }
    choices = _safe_demo_choices(text, choices)
    result = SceneOutput(scene=text, voice_direction={"mystery": "Hushed, slow suspense", "fantasy": "Soft, curious wonder", "sci-fi": "Cool, quiet tension"}[genre],
                         story_frame=story_frames[genre], character_goal=story_goals[genre],
                         central_question=story_questions[genre],
                         arc_plan=state.arc_plan or f"Follow the clues to achieve this goal: {story_goals[genre]} Answer the central question, reveal its cause, and resolve it clearly: {story_questions[genre]}",
                         is_ending=chapter >= STORY_LENGTH,
                         choices=list(choices), location=location,
                         clues=clues[-12:], items=items[-12:],
                         summary=(state.summary if opening else (state.summary + (f" Chose: {choice}." if choice else " The story paused for narration.") + f" Reached {location}.")[-580:]))
    return result, True


def _load_agentcore_openai_key() -> None:
    """Resolve an OpenAI key from AgentCore Identity when running in AWS."""
    if os.getenv("OPENAI_API_KEY"):
        return
    provider = os.getenv("AGENTCORE_OPENAI_CREDENTIAL_PROVIDER")
    if not provider:
        return
    import asyncio
    from bedrock_agentcore.identity.auth import requires_api_key

    @requires_api_key(provider_name=provider)
    async def retrieve_key(*, api_key: str) -> str:
        return api_key

    os.environ["OPENAI_API_KEY"] = asyncio.run(retrieve_key())


def generate_scene(genre: str, character: str, state: StoryState, choice: Optional[str], *, opening: bool, history=None, chapter: int = 1, memory_session_manager=None):
    history = history or []
    if os.getenv("STORYPATHS_DEMO", "").lower() in {"1", "true", "yes"}:
        try:
            return _demo(genre, character, state, choice, opening, history, chapter)
        except Exception as exc:
            logger.error("Built-in demo scene failed validation: %s", str(exc)[:300])
            raise StoryGenerationError("Story failed to generate") from exc
    try:
        from strands import Agent
        from strands.models.openai import OpenAIModel

        _load_agentcore_openai_key()
        model_id = os.getenv("OPENAI_MODEL_ID", "gpt-6.2-sol")
        model_params = {"max_completion_tokens": 1600}
        if model_id.lower().startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
            model_params["reasoning_effort"] = os.getenv("OPENAI_REASONING_EFFORT", "low")
        agent = Agent(
            model=OpenAIModel(model_id=model_id, params=model_params),
            session_manager=memory_session_manager,
            system_prompt=("You are a skilled storyteller, not a plot summarizer. Write a single unfolding adventure scene "
                           "that sounds natural when read aloud. Use simple everyday English that an 11-year-old can follow. "
                           "Choose common words; avoid formal, rare, or technical terms. Say 'book' instead of 'ledger', "
                           "'metal catch' instead of 'clasp', and 'librarian' instead of 'archivist'. Keep choices just as simple. "
                           "Hard limits for every scene: no more than four sentences and no more than 75 words total. "
                           "If you cannot fit the beat, leave out details instead of exceeding either limit. Count the sentences "
                           "and words before returning the scene. These limits apply to opening, middle, and ending scenes. "
                           "Put one sentence on each line. For the opening, use 3-4 short sentences and about 40-50 words: "
                           "ground the listener in the time, place, character, and ordinary reason for being there. If the premise "
                           "needs an odd detail, make it small and unexplained; do not reveal a ghost, prove a supernatural cause, "
                           "or force a dramatic scare. Do not compress the opening into a plot summary. For later scenes, use 2-3 short "
                           "sentences and about 25-35 words. "
                           "Make events connect through believable cause and effect. A choice can lead to an ordinary result, a useful "
                           "conversation, a delay, or a quiet observation; it does not need to trigger a new strange event. Let the "
                           "mystery grow through a few connected clues over time. Do not add a twist, scare, supernatural event, or new "
                           "clue to every scene. Some turns should simply show the character doing the chosen action and reacting naturally. "
                           "Do not list facts, skip ahead, or "
                           "stack unrelated clues, objects, characters, and twists in one scene. Add only details that serve the "
                           "story frame, character goal, or central question. Keep names, locations, objects, and established facts "
                           "consistent with the supplied state and recent events. Never replay the same scene. "
                           "Treat the supplied arc plan and complete event history as canon. Player choices change the route, "
                           "method, and local consequences, but they must not erase earlier events, replace the central goal, "
                           "or restart the mystery. Every scene must move the same story forward. Do not repeat a clue or reveal "
                           "as if it were new, and do not undo an established fact without explaining why. "
                            "For the opening, introduce one coherent premise: who the character is, where they are, why they came, "
                            "and what they want. Make the setting easy to picture in plain words; briefly explain an unfamiliar "
                            "place instead of using a vague label like 'moon town'; for example, say 'a small research base on "
                            "the Moon'. Give the character a clear everyday role or purpose when it helps the listener understand "
                            "the scene. Use concrete people and stakes instead of broad claims like 'food for everyone'. Establish "
                            "why the character is there and what they are trying to do before the first problem appears. Connect "
                            "that problem to their purpose so the scene feels like the start of one story. Avoid a bare list of "
                            "routine actions followed by an unrelated strange detail. Show the place before the strange event. "
                            "Keep the reason for being there and the complication directly connected. "
                           "Do not add a missing relative, special object, or second mystery unless it is central to that premise. "
                           "Do not explain the whole backstory. Show the moment unfolding. For later scenes, begin with the result of "
                           "the player's last choice, then move the same central story forward by one believable beat. "
                           "Most scenes should end with a clear decision point. Usually offer two simple, distinct choices. Offer a third "
                           "only when it gives the player a genuinely different useful action; use four rarely. Choices may be ordinary "
                           "actions such as asking a present character a sensible question, checking a detail, finishing a task, or waiting. "
                           "Do not make every choice dramatic or point straight at the mystery. Sometimes, after a meaningful choice or at a quiet "
                           "transition, let the scene be narration-only: return an empty choices list. Do not force "
                           "a decision onto a reflective scene. The opening should have choices. When choices are present, always "
                           "return two to four. Return a stable story_frame, character_goal, and central_question; "
                           "on later turns, repeat those three values and the arc_plan without changing them. Return a concise narration voice_direction. "
                           "Return is_ending=true only when the main question is resolved; an ending must have no choices. "
                           "When the scene has choices, provide two to four short, distinct actions of 2-7 words each. Use a "
                           "simple action phrase, not a full sentence. Every choice must respond to a "
                           "specific person, clue, or object present in the scene and offer a plausible next step. Do not introduce "
                           "anything new inside the choices. Write the scene first, then make every choice repeat the exact "
                           "name of a person, object, clue, or place stated in that scene. For example, if the scene mentions "
                           "a locked door and three knocks, choices can be 'Open the locked door' or 'Count the three knocks'. "
                           "Use the same noun form as the scene and do not add an adjective that changes the detail, such as 'fallen book' "
                           "when the scene only mentions books. A choice to search shelves is invalid if the scene mentions only books. "
                           "Do not offer an action involving a person who is not explicitly present or identified in the scene. "
                           "Do not write vague choices like 'Explore further'; name the exact scene detail the character will act on. "
                           "'Look for a book about ghosts' is invalid unless a ghost book is mentioned in the scene. "
                           "Keep content suitable for all ages and include no real-world harmful instructions. Return cumulative "
                           "clues/items and a cumulative short event summary. Keep the ending in view from the opening: "
                           "set up a mystery, deepen it with connected clues, reveal what they mean, then resolve it. "
                           "Do not keep extending a resolved plot."),
        )
        reviewer = Agent(
            model=OpenAIModel(model_id=model_id, params=model_params),
            system_prompt=(
                "You are a strict story quality reviewer. Judge the candidate against the supplied full story history, "
                "current state, selected action, and arc plan. Return integer scores from 1 to 5 for continuity, "
                "choice_fit, cause_and_effect, story_direction, and clarity. A score of 4 means it is good enough to "
                "show; 5 means it is especially strong. Use 1-3 for a real problem, not personal taste. "
                "Check whether the scene follows the selected action, makes sense in the current place, and moves the same "
                "story forward without contradicting or repeating the history. The pace should feel believable and varied: "
                "do not require a twist, scare, new clue, or supernatural event in every scene. Reward ordinary consequences, "
                "grounded conversations, and quiet transitions when they fit. Keep the cause of the mystery uncertain until "
                "the established clues support a reveal. For decision scenes, check that each "
                "choice is a plausible action the character can take now and fits details in the scene. Reject choices "
                "that are vague, impossible in the scene, or depend on a person, object, place, or event the scene never "
                "introduced. A choice must not introduce a librarian, clerk, friend, or other person unless that person is "
                "explicitly present or identified in the scene, even if another word in the choice overlaps with the scene. "
                "Reject generic actions such as 'Explore further' unless they name a concrete detail from the scene. "
                "If even one choice has an absent person or unmentioned detail, set choice_fit to 3 or lower and explain which choice failed. "
                "Zero choices are valid for a quiet transition or ending; do not penalize them when "
                "appropriate. Judge whether the scene moves toward the arc's resolution. If is_ending is true, require "
                "the main question and conflict to be clearly resolved using established facts, with no new cliffhanger. "
                "Check that the narration uses clear, simple language. For an opening, require the setting to be understandable, "
                "the protagonist's role or reason for being there and immediate goal to be clear, and the first problem to grow "
                "naturally from that setup. Reject an opening that reads like a list of ordinary actions plus an unrelated odd "
                "detail, uses an unexplained setting label that would leave a general reader unsure where they are, or makes a "
                "broad claim about why a task matters without naming who it matters to. Give brief, specific "
                "feedback only for scores below 4."
            ),
        )
        prompt = {
            "genre": genre, "character_name": character or "unnamed protagonist",
            "opening": opening, "player_choice": choice,
            "chapter": chapter, "chapter_limit": STORY_LENGTH,
            "arc_phase": ("opening" if chapter <= 2 else "investigation" if chapter <= 4 else "revelation" if chapter <= 6 else "confrontation" if chapter < STORY_LENGTH else "finale"),
            "current_story_state": state.model_dump(), "complete_story_history_in_order": history,
            "task": ("Write one scene, not a synopsis. Use the complete history in order, not only the latest event. "
                     "Keep the same central question and stable arc plan. The player's choice decides how the protagonist "
                     "approaches the problem; it does not replace the main story. Each turn must follow from the last and avoid "
                     "looping, but it does not need a new clue or strange event. On the opening turn, orient the listener with the setting and the "
                     "character's role or ordinary reason for being there and immediate goal. Explain an unfamiliar setting in "
                     "everyday words, then connect one small complication to that goal. Use concrete people and reasons instead "
                     "of vague claims like 'food for everyone'. Do not use an unexplained label such as 'moon town', write a "
                     "checklist of routine actions, or attach an odd detail that has no connection to the character's purpose. "
                     "Add at most one small unexplained "
                     "detail if the story needs it. "
                     "On later turns, show the natural consequence of the player's choice. Let tension rise and fall across chapters; "
                     "save major reveals for clues that have been built up. If the prior page had no choice, continue that moment naturally and provide two "
                     "grounded choices for the next decision. Preserve the existing goal and central question. Propose updated "
                     "location, cumulative clues/items, a short summary, and either two to four grounded choices or an empty choice list "
                     "for a narration-only scene. Chapters 1-2 establish the goal, 3-4 develop connected clues, "
                     "5-6 reveal what the clues mean, and 7 brings the character to the cause. "
                     f"Chapter {STORY_LENGTH} is the final scene: use established clues to explain the cause, clearly answer "
                     "the central question, resolve the main conflict, and give the character a brief closing moment. "
                     "Do not add a new mystery or leave a cliffhanger. Set is_ending=true and return no choices."),
        }
        def validate_scene(result):
            if isinstance(result, SceneOutput):
                return result
            return SceneOutput.model_validate(result)

        def validate_review(result):
            if isinstance(result, SceneReview):
                return result
            return SceneReview.model_validate(result)

        revision_feedback = ""
        last_failure = "The scene did not pass review."
        for attempt in range(1, MAX_GENERATION_ATTEMPTS + 1):
            generation_prompt = dict(prompt)
            if revision_feedback:
                generation_prompt["revision_request"] = (
                    f"A previous attempt was rejected. Fix these specific issues: {revision_feedback} "
                    "Use the full story history, preserve established facts, and return a complete structured scene."
                )
            try:
                structured = validate_scene(agent.structured_output(SceneOutput, json.dumps(generation_prompt)))
                if chapter >= STORY_LENGTH and not structured.is_ending:
                    raise ValueError("The final chapter must resolve the central question with is_ending=true and no choices")
                if _repeats_prior_scene(structured.scene, history):
                    raise ValueError("This scene repeats earlier narration instead of moving the story forward")

                review_input = {
                    "genre": genre,
                    "character_name": character or "unnamed protagonist",
                    "chapter": chapter,
                    "chapter_limit": STORY_LENGTH,
                    "opening": opening,
                    "player_choice": choice,
                    "current_story_state": state.model_dump(),
                    "complete_story_history_in_order": history,
                    "candidate_scene": structured.model_dump(),
                    "review_task": (
                        "Score the candidate on all five dimensions. Treat a problem that would confuse the reader or break "
                    "continuity as a score below 4. Prefer two choices; allow three when genuinely useful and four only when "
                    "all four are distinct and grounded. Do not add choices for variety alone. For choice_fit, check every option for an exact scene detail and check "
                    "that it does not require a person or object absent from the scene. One vague, irrelevant, or impossible "
                    "option means a score below 4. For a narration-only scene, decide whether a pause without choices makes narrative sense. "
                        "For the final chapter, require a definite answer and resolution. For an opening, check that the place, "
                        "reason for being there, immediate goal, and first complication form one clear setup. If the location "
                        "is unfamiliar, it must be explained in simple language. Check that the character has a clear role or "
                        "purpose and that any stated stakes name specific people or consequences. Reject a routine-task checklist "
                        "or an odd detail that has no clear connection to the character's purpose."
                    ),
                }
                review = validate_review(reviewer.structured_output(SceneReview, json.dumps(review_input)))
                scores = {
                    "continuity": review.continuity,
                    "choice_fit": review.choice_fit,
                    "cause_and_effect": review.cause_and_effect,
                    "story_direction": review.story_direction,
                    "clarity": review.clarity,
                }
                if review.passes_threshold:
                    logger.info("Story scene passed quality review on attempt %d/%d", attempt, MAX_GENERATION_ATTEMPTS)
                    return structured, False

                low_scores = ", ".join(f"{name}={score}" for name, score in scores.items() if score < 4)
                last_failure = review.feedback or f"Quality scores below 4: {low_scores}"
                revision_feedback = f"Scores below threshold ({low_scores}). {last_failure}"
                logger.warning("Story review rejected attempt %d/%d (%s)", attempt, MAX_GENERATION_ATTEMPTS, low_scores)
            except Exception as exc:
                detail = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", str(exc))
                detail = re.sub(r"(?i)bearer\s+\S+", "Bearer [REDACTED]", detail)
                last_failure = detail[:400] or type(exc).__name__
                revision_feedback = last_failure
                logger.warning("Story generation attempt %d/%d failed (%s): %s",
                               attempt, MAX_GENERATION_ATTEMPTS, type(exc).__name__, last_failure)

        raise StoryGenerationError("Story failed to generate") from RuntimeError(last_failure)
    except Exception as exc:
        if isinstance(exc, StoryGenerationError):
            raise
        detail = re.sub(r"sk-[A-Za-z0-9_-]{8,}", "[REDACTED]", str(exc))
        detail = re.sub(r"(?i)bearer\s+\S+", "Bearer [REDACTED]", detail)
        logger.error("Story generation unavailable (%s): %s", type(exc).__name__, detail[:300])
        raise StoryGenerationError("Story failed to generate") from exc
