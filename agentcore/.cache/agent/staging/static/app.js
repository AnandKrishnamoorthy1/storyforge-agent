const welcome = document.querySelector('#welcome');
const play = document.querySelector('#play');
const form = document.querySelector('#start-form');
const errorToast = document.querySelector('#error-toast');
let currentStory = null;
let busy = false;

function showError(message) {
  errorToast.textContent = message;
  errorToast.classList.remove('hidden');
  setTimeout(() => errorToast.classList.add('hidden'), 4200);
}

async function post(url, body) {
  const response = await fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || 'Something went wrong. Please try again.');
  return data;
}

function paintStory(story) {
  currentStory = story;
  welcome.classList.add('hidden'); play.classList.remove('hidden');
  document.querySelector('#genre-pill').textContent = story.genre;
  document.querySelector('#chapter-label').textContent = `CHAPTER ${String(story.chapter || story.history.length + 1).padStart(2, '0')}`;
  document.querySelector('#location-label').textContent = story.state.location;
  document.querySelector('#voice-direction').textContent = story.voice_direction || 'Warm, clear narration';
  // Preserve model line breaks and normalize any sentences the model returned on one line.
  const sceneText = document.querySelector('#scene-text');
  sceneText.style.whiteSpace = 'pre-line';
  sceneText.textContent = story.scene
    .replace(/([.!?][\u2019\u201d"']?)\s+/g, '$1\n')
    .replace(/\n+/g, '\n').trim();
  document.querySelector('#demo-banner').classList.toggle('hidden', !story.demo_mode);
  const choices = document.querySelector('#choices');
  choices.replaceChildren();
  const prompt = document.querySelector('#choice-prompt');
  const count = document.querySelector('#choice-count');
  if (story.is_ending) {
    prompt.textContent = 'THE END';
    count.classList.add('hidden');
    const button = document.createElement('button');
    button.className = 'primary-button'; button.type = 'button';
    button.textContent = 'Start a new story';
    button.addEventListener('click', startNewStory);
    choices.append(button);
  } else if (story.choices.length === 0) {
    prompt.textContent = 'A QUIET MOMENT';
    count.classList.add('hidden');
    const button = document.createElement('button');
    button.className = 'primary-button continue-button'; button.type = 'button';
    button.textContent = 'Continue story →';
    button.addEventListener('click', continueStory);
    choices.append(button);
  } else {
    prompt.textContent = 'WHAT WILL YOU DO?';
    count.textContent = 'CHOOSE ONE'; count.classList.remove('hidden');
    story.choices.forEach((choice, index) => {
      const button = document.createElement('button');
      button.className = 'choice-button'; button.type = 'button';
      const number = document.createElement('span'); number.className = 'choice-number'; number.textContent = index + 1;
      const label = document.createElement('span'); label.textContent = choice;
      const arrow = document.createElement('span'); arrow.className = 'choice-arrow'; arrow.textContent = '→';
      button.append(number, label, arrow);
      button.addEventListener('click', () => advance(choice));
      choices.append(button);
    });
  }
  document.querySelector('.story-foot').textContent = story.is_ending
    ? 'The mystery is solved. Your next story is waiting.'
    : 'Your story grows with every choice.';
  const statePanel = document.querySelector('#state-panel');
  const {clues, items, summary, story_frame, character_goal, central_question} = story.state;
  statePanel.classList.remove('hidden');
  document.querySelector('#state-heading').textContent = story.history.length ? 'YOUR JOURNEY SO FAR' : 'THE STORY AT A GLANCE';
  const stateContent = document.querySelector('#state-content');
  stateContent.replaceChildren();
  const rows = [['Story', story_frame], ['Your goal', character_goal], ['The question', central_question]];
  if (story.history.length) rows.push(['Story so far', summary]);
  rows.push(['Clues', clues.length ? clues.join(' · ') : 'None yet']);
  rows.push(['Items', items.length ? items.join(' · ') : 'None yet']);
  for (const [label, value] of rows) {
    if (!value) continue;
    const row = document.createElement('div'); row.className = 'state-row';
    const strong = document.createElement('strong'); strong.textContent = `${label}: `;
    row.append(strong, document.createTextNode(value)); stateContent.append(row);
  }
}

form.addEventListener('submit', async event => {
  event.preventDefault();
  const genre = new FormData(form).get('genre');
  const character_name = document.querySelector('#character-name').value.trim();
  const button = form.querySelector('button[type="submit"]'); button.disabled = true; button.textContent = 'Opening your story…';
  try { paintStory(await post('/api/start', {genre, character_name})); }
  catch (error) { showError(error.message); }
  finally { button.disabled = false; button.innerHTML = 'Begin your story <span>→</span>'; }
});

async function advance(choice) {
  if (busy || !currentStory) return;
  busy = true;
  document.querySelectorAll('.choice-button').forEach(button => button.disabled = true);
  const selected = [...document.querySelectorAll('.choice-button')].find(button => button.textContent.includes(choice));
  if (selected) selected.innerHTML = '<span class="choice-number">✦</span><span>The story continues…</span>';
  try { paintStory(await post('/api/choice', {story: currentStory, choice})); }
  catch (error) { paintStory(currentStory); showError(error.message); }
  finally { busy = false; }
}

async function continueStory() {
  if (busy || !currentStory) return;
  busy = true;
  const button = document.querySelector('.continue-button');
  if (button) { button.disabled = true; button.textContent = 'Continuing…'; }
  try { paintStory(await post('/api/continue', {story: currentStory})); }
  catch (error) { paintStory(currentStory); showError(error.message); }
  finally { busy = false; }
}

function startNewStory() {
  currentStory = null; play.classList.add('hidden'); welcome.classList.remove('hidden');
  window.scrollTo({top: 0, behavior: 'smooth'});
}

document.querySelector('#new-story').addEventListener('click', startNewStory);
