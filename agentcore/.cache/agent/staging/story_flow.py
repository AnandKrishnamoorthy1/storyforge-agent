"""Shared request flow used by Flask locally and AgentCore Runtime in AWS."""
from __future__ import annotations

import uuid
from typing import Any

from story_agent import STORY_LENGTH, StoryGenerationError, StoryState, generate_scene

GENRES = {"mystery", "fantasy", "sci-fi"}


def handle_story_action(payload: dict[str, Any], *, session_id: str | None = None,
                        memory_session_manager: Any = None) -> dict[str, Any]:
    """Run one start/choice/continue action and return the whole current story."""
    if not isinstance(payload, dict):
        raise ValueError("Request must be a JSON object")
    action = payload.get("action")
    if action == "start":
        genre = payload.get("genre")
        if genre not in GENRES:
            raise ValueError("Choose mystery, fantasy, or sci-fi")
        name = str(payload.get("character_name", "")).strip()[:40]
        story_id = str(session_id or payload.get("story_id") or uuid.uuid4())
        state = StoryState(location="The beginning", clues=[], items=[], story_frame="",
                           character_goal="", central_question="", summary="No events yet.")
        history: list[dict] = []
        scene, demo = generate_scene(genre, name, state, None, opening=True, chapter=1,
                                     memory_session_manager=memory_session_manager)
        return {"story": _story(genre, name, story_id, state, scene, history, 1, demo)}

    if action not in {"choice", "continue"}:
        raise ValueError("Action must be start, choice, or continue")
    story = payload.get("story")
    if not isinstance(story, dict):
        raise ValueError("A complete story object is required")
    genre = story.get("genre")
    if genre not in GENRES:
        raise ValueError("Story genre is invalid")
    if story.get("is_ending"):
        raise ValueError("This story has ended. Start a new story to play again.")
    state = StoryState.model_validate(story.get("state"))
    history = story.get("history", [])
    if not isinstance(history, list) or any(not isinstance(event, dict) for event in history):
        raise ValueError("Story history is invalid")
    choices = story.get("choices", [])
    if not isinstance(choices, list):
        raise ValueError("Story choices are invalid")

    choice = None
    kind = "narration"
    if action == "choice":
        choice = payload.get("choice")
        if not isinstance(choice, str) or choice not in choices:
            raise ValueError("Choose one of the options shown")
        kind = "choice"
    elif choices:
        raise ValueError("Choose one of the story options before continuing")

    prior_chapter = int(story.get("chapter", 1))
    if not 1 <= prior_chapter < STORY_LENGTH:
        raise ValueError("The story has reached its final chapter")
    next_history = [*history, {
        "chapter": prior_chapter,
        "location": state.location,
        "scene": str(story.get("scene", "")),
        "choice": choice,
        "kind": kind,
    }]
    chapter = prior_chapter + 1
    scene, demo = generate_scene(
        genre, str(story.get("character_name", ""))[:40], state, choice,
        opening=False, history=next_history, chapter=chapter,
        memory_session_manager=memory_session_manager,
    )
    updated = _story(genre, str(story.get("character_name", ""))[:40],
                     str(session_id or story.get("id") or uuid.uuid4()), state,
                     scene, next_history, chapter, bool(story.get("demo_mode")) or demo)
    return {"story": updated}


def _story(genre: str, name: str, story_id: str, prior_state: StoryState,
           scene: Any, history: list[dict], chapter: int, demo: bool) -> dict:
    return {
        "id": story_id,
        "genre": genre,
        "character_name": name,
        "scene": scene.scene,
        "voice_direction": scene.voice_direction,
        "choices": list(scene.choices),
        "state": scene.apply_to(prior_state),
        "history": history,
        "chapter": chapter,
        "is_ending": scene.is_ending,
        "demo_mode": demo,
    }
