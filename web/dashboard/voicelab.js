'use strict';

// Voice Lab: one fixed line in two voices. Shown only where the server can compare them.

const VOICE_SAMPLE = 'hinglish';
// Fixed names: the newer voice is never called anything else.
const VOICE_NAMES = { a: 'A · Bulbul v4 Flash', b: "B · Sarvam's latest TTS model" };

// Asked once, when the page opens. The server makes the audio the first time, which can take a while.
// Inside another page, such as the demo with its own Compare voices panel, there is no lab.
async function loadVoiceLab() {
  if (MOCK || window.parent !== window || document.body.classList.contains('no-voicelab')) return;
  let sample;
  try {
    sample = await api(`/api/demo/tts-compare?sample=${VOICE_SAMPLE}`, { timeout: 60000 });
  } catch (error) {
    // 503: no newer voice is configured. Whatever the reason, there is nothing to compare.
    console.warn('No Voice Lab:', error.message);
    return;
  }

  const player = new Audio();
  const status = $('voicelab-status');
  const buttons = Object.entries(VOICE_NAMES).map(([side, name]) => {
    const button = el('button', 'btn voice');
    button.type = 'button';
    const icon = el('span', '', '▶ ');
    icon.setAttribute('aria-hidden', 'true');
    button.append(icon, name);
    button.setAttribute('aria-pressed', 'false');
    button.addEventListener('click', () => {
      for (const other of buttons) other.setAttribute('aria-pressed', String(other === button));
      status.textContent = '';
      player.src = `data:${sample[side].mime};base64,${sample[side].audio_b64}`;
      player.play().catch((error) => {
        if (error.name === 'AbortError') return; // the other voice was chosen while this one loaded
        console.warn('Could not play the voice sample:', error.message);
        status.textContent = 'This browser could not play the sample.';
      });
    });
    return button;
  });

  $('voicelab-text').textContent = sample.sample_text;
  $('voicelab-voices').replaceChildren(...buttons);
  $('voicelab').hidden = false;
}
