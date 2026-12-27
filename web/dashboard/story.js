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

/* ---------- the scam-stage ladder ---------- */

// Prism's warning sign arrives as live_risk.reason, in the words of FLAGS in server/agent.py.
// Each one lights one stage, with what was asked. null: not a step of a scam.
const FLAG_STAGES = {
  'asked for OTP, PIN or password': ['ask', 'OTP or PIN'],
  'delivery OTP: check the shop and item': ['ask', 'delivery OTP'],
  'asked for money': ['ask', 'money'],
  'asked for bank or ID details': ['ask', 'bank or ID details'],
  'threatens or rushes': ['pressure'],
  'unverified official claim': ['pretext'],
  'sales pitch': null,
  'told to keep it secret': ['pressure'],
  'asked to install a remote-access app': ['ask', 'app'],
  'asked to dial a call-forwarding code': ['ask', 'call forwarding'],
  "asked to move money to a 'safe' account": ['ask', 'money'],
  'asked to enter a PIN to receive money': ['ask', 'money'],
  'claims a parcel holds contraband': ['pretext'],
  'no warning signs': null,
};
const DELIVERY_REASON = 'delivery OTP: check the shop and item';
const STAGES = {
  contact: 'Contact', pretext: 'Pretext', pressure: 'Pressure', ask: 'Ask (OTP / money / app)', hangup: 'Hang-up',
};
const SCAM_STAGES = ['pretext', 'pressure', 'ask'];
const HUNG_UP = { owner: 'you ended it', caller: 'caller hung up' };

// The server keeps only the latest score, so what a call has reached is remembered here.
const reached = new Map(); // call_id → stage → what was seen of it

function stagesOf(call) {
  const stages = reached.get(call.call_id) || new Map();
  reached.set(call.call_id, stages);
  const light = (stage, detail) => {
    const details = stages.get(stage) || new Set();
    if (detail) details.add(detail);
    stages.set(stage, details);
  };

  light('contact');
  const risk = call.live_risk;
  const sign = risk && Object.hasOwn(FLAG_STAGES, risk.reason) ? FLAG_STAGES[risk.reason] : null;
  if (sign) light(...sign);
  // A call that scores as risky has a story behind it. A doorstep OTP alone does not count.
  if (risk?.scam >= RISK_CAUTION && risk.reason !== DELIVERY_REASON) light('pretext');
  // Extra Prism yes/no answers, where the server asks them.
  for (const stage of SCAM_STAGES) if (risk?.signals?.[stage]?.choice === 'yes') light(stage);
  if (call.status !== 'live') light('hangup', HUNG_UP[call.ended_by]);
  return stages;
}

function createLadder() {
  const box = el('section', 'ladder');
  box.setAttribute('aria-label', 'Scam stages');
  const list = el('ol');
  box.append(el('h3', 'panel-title', 'Scam stages'), list);

  const rows = Object.entries(STAGES).map(([key, name]) => {
    const row = el('li');
    row.dataset.stage = key;
    const mark = el('span', 'rung');
    mark.setAttribute('aria-hidden', 'true');
    const detail = el('span', 'stage-detail');
    const state = el('span', 'visually-hidden');
    row.append(mark, el('span', 'stage', name), detail, state);
    list.append(row);
    return { key, row, mark, detail, state };
  });

  let seen = '';
  function update(call) {
    const stages = stagesOf(call);
    // A finished call that found no scam signals needs no ladder.
    const verdict = verdictOf(call);
    box.hidden = call.status !== 'live'
      && (verdict === 'genuine' || (verdict !== 'scam' && !SCAM_STAGES.some((stage) => stages.has(stage))));
    const next = JSON.stringify([...stages].map(([stage, details]) => [stage, [...details]]));
    if (next === seen) return;
    seen = next;
    for (const { key, row, mark, detail, state } of rows) {
      const lit = stages.has(key);
      row.dataset.lit = String(lit);
      mark.textContent = lit ? '●' : '○';
      detail.textContent = lit ? [...stages.get(key)].join(', ') : '';
      state.textContent = lit ? 'seen' : 'not seen';
    }
  }

  return { el: box, update };
}
