'use strict';

// What happened on a call, for the family: what you typed and what the caller heard, and how far
// the call went up the scam ladder.

/* ---------- You typed → They heard ---------- */

// The server writes the owner's messages right before the agent line that says them, translated.
function relayPairs(transcript = []) {
  const pairs = [];
  let typed = [];
  for (const message of transcript) {
    if (message.role === 'owner') {
      if (!message.failed) typed.push(message.text); // a failed one was never heard
      continue;
    }
    if (typed.length && message.role === 'agent') pairs.push({ typed, heard: message.text });
    typed = [];
  }
  return pairs;
}

function createRelay() {
  const box = el('section', 'relay');
  box.setAttribute('aria-label', 'What you typed and what they heard');
  box.hidden = true;
  let seen = '';

  function pairBox({ typed, heard }, language) {
    const pair = el('div', 'pair');
    pair.append(el('p', 'relay-label', 'You typed'));
    for (const text of typed) {
      const line = el('p', 'typed', text);
      line.dir = 'auto';
      pair.append(line);
    }
    const label = el('p', 'relay-label', 'They heard');
    const name = languageName(language);
    if (name) label.append(el('span', 'lang-chip', name));
    const line = el('p', 'heard', heard);
    if (language) line.lang = String(language).split('-')[0];
    pair.append(label, line);
    return pair;
  }

  function update(call) {
    const pairs = relayPairs(call.transcript);
    // The call keeps one language, its latest, so that is what the chips say.
    const next = JSON.stringify([pairs, call.language]);
    if (next === seen) return;
    seen = next;
    box.hidden = !pairs.length;
    box.replaceChildren(el('h3', 'panel-title', 'You typed → They heard'),
      ...pairs.map((pair) => pairBox(pair, call.language)));
  }

  return { el: box, update };
}
