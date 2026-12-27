'use strict';

const POLL_MS = 1500;
const MOCK = new URLSearchParams(location.search).get('mock') === '1';
const SUMMARY_WAIT_MS = 45000; // After this, "writing the summary" becomes an offer to retry.
const TOKEN_KEY = 'haanjiOwnerToken';
const BLOCKED_KEY = 'haanjiBlocked';

const LANGUAGES = {
  as: 'Assamese', bn: 'Bengali', en: 'English', gu: 'Gujarati', hi: 'Hindi',
  kn: 'Kannada', ml: 'Malayalam', mr: 'Marathi', od: 'Odia', or: 'Odia',
  pa: 'Punjabi', ta: 'Tamil', te: 'Telugu', ur: 'Urdu',
};

// A verdict never calls a caller safe or genuine: it can only say that nothing was found.
const VERDICTS = { genuine: 'No scam signals detected', spam: 'Spam', scam: 'Scam' };
const SHORT_VERDICTS = { ...VERDICTS, genuine: 'No scam signals' };

const SUMMARY_NOTES = {
  pending: 'Kavalis is writing the summary',
  late: 'The summary is taking longer than usual.',
  failed: 'The summary could not be written.',
  empty: 'The caller did not say anything, so there is nothing to summarise.',
};
const ENDED_BY = {
  owner: 'You ended this call. Kavalis warned the caller first.',
  caller: 'The caller hung up.',
};

const SPEAKERS = { agent: 'Kavalis', caller: 'Caller', owner: 'You' };

const QUICK_REPLIES = [
  'Leave it with the security guard',
  'Call back in 1 hour',
  "Not interested, please don't call again",
];
const MAX_MESSAGE_CHARS = 500;
const SEND_ERRORS = {
  409: 'The call has already ended',
  429: 'Wait until your earlier messages are spoken',
};

// Live scam score: the meter turns amber at the first, red (with the banner) at the second.
const RISK_CAUTION = 0.35;
const RISK_ALERT = 0.7;
const RISK_LEVELS = { low: 'No scam signals detected yet', caution: 'Be careful', high: 'Likely scam' };

/* ---------- small helpers ---------- */

const $ = (id) => document.getElementById(id);

// All call text comes from a caller, so it only ever goes in as textContent.
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

const capitalise = (text) => (text ? text.charAt(0).toUpperCase() + text.slice(1) : '');

function readStored(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function writeStored(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // Private mode: the value then lasts for this visit only.
  }
}

function languageName(value) {
  if (!value) return '';
  const code = String(value).toLowerCase().split(/[-_]/)[0];
  return LANGUAGES[code] || String(value);
}

function toDate(value) {
  if (value == null || value === '') return null;
  const n = Number(value);
  const date = Number.isFinite(n) ? new Date(n < 1e12 ? n * 1000 : n) : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
}

function formatWhen(value) {
  const date = toDate(value);
  if (!date) return '';
  const time = date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (date.toDateString() === new Date().toDateString()) return time;
  return `${date.toLocaleDateString([], { day: 'numeric', month: 'short' })}, ${time}`;
}

function formatElapsed(value) {
  const date = toDate(value);
  if (!date) return '';
  const s = Math.max(0, Math.floor((Date.now() - date.getTime()) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function verdictOf(call) {
  const v = String(call.summary?.verdict || '').toLowerCase();
  return VERDICTS[v] ? v : null;
}

// Accepts confidence as 0–1 or 0–100.
function confidenceOf(summary) {
  const raw = summary?.confidence;
  if (!raw) return null;
  const values = Object.keys(VERDICTS).map((k) => Number(raw[k]) || 0);
  const scale = Math.max(...values) > 1 ? 100 : 1;
  return Object.fromEntries(
    Object.keys(VERDICTS).map((k, i) => [k, Math.min(1, Math.max(0, values[i] / scale))]),
  );
}

let toastTimer;
function toast(message) {
  const node = $('toast');
  node.textContent = message;
  node.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    node.classList.remove('show');
    node.textContent = '';
  }, 2600);
}

/* ---------- shared pieces ---------- */

function readBlocked() {
  try {
    return new Set(JSON.parse(readStored(BLOCKED_KEY) || '[]'));
  } catch {
    return new Set();
  }
}

const blocked = readBlocked();

function paintBlock(button) {
  const on = blocked.has(button.dataset.block);
  button.textContent = on ? 'Blocked ✓' : 'Block';
  button.setAttribute('aria-pressed', String(on));
}

function actionRow(call) {
  const row = el('div', 'actions');

  // Offered only when the call carries a number to dial.
  const number = String(call.caller_number || '').replace(/[^\d+]/g, '');
  if (number) {
    const back = el('a', 'btn', 'Call back');
    back.href = `tel:${number}`;
    row.append(back);
  }

  const block = el('button', 'btn btn-block');
  block.type = 'button';
  block.dataset.block = call.call_id;
  paintBlock(block);
  block.addEventListener('click', () => {
    const id = block.dataset.block;
    if (blocked.has(id)) blocked.delete(id); else blocked.add(id);
    writeStored(BLOCKED_KEY, JSON.stringify([...blocked]));
    document.querySelectorAll('[data-block]').forEach(paintBlock);
    // The mark is all Block does: there is no number to refuse, and nothing to mute.
    toast(blocked.has(id) ? 'Marked as blocked on this device only. It does not stop their calls.' : 'Block mark removed');
  });

  row.append(block);
  return row;
}

function confidenceBar(summary, verdict) {
  const conf = confidenceOf(summary);
  if (!conf) return null;

  const wrap = el('div', 'confidence');
  const head = el('div', 'confidence-head');
  head.append(el('span', '', 'Confidence'), el('strong', '', `${Math.round(conf[verdict] * 100)}% ${SHORT_VERDICTS[verdict].toLowerCase()}`));

  const bar = el('div', 'bar');
  bar.setAttribute('aria-hidden', 'true');
  const legend = el('div', 'legend');
  for (const key of Object.keys(VERDICTS)) {
    const segment = el('span', `seg seg-${key}`);
    segment.style.width = `${conf[key] * 100}%`;
    bar.append(segment);
    legend.append(el('span', `key key-${key}`, `${SHORT_VERDICTS[key]} ${Math.round(conf[key] * 100)}%`));
  }

  wrap.append(head, bar, legend);
  return wrap;
}

// When each unfinished summary was first seen, and which have waited too long.
const pendingSince = new Map();
const overdue = new Set();
const FORGOTTEN = 'The server no longer has this call.';
const retrying = new Set();
const retryErrors = new Map(); // shown under Retry until dismissed, or a retry works

// ready, pending, late, failed or empty. A server without summary_status only gives the summary.
function summaryState(call) {
  if (verdictOf(call)) return 'ready';
  if (retrying.has(call.call_id)) return 'pending'; // even while a poll still says "failed"
  const status = call.summary_status;
  if (status === 'empty' || status === 'failed') return status;
  if (status === 'ready') return 'failed';
  if (!status && !call.transcript?.some((message) => message.role === 'caller')) return 'empty';
  if (!pendingSince.has(call.call_id)) pendingSince.set(call.call_id, Date.now());
  return overdue.has(call.call_id) ? 'late' : 'pending';
}

function checkOverdue() {
  let changed = false;
  for (const [id, since] of pendingSince) {
    if (overdue.has(id) || Date.now() - since < SUMMARY_WAIT_MS) continue;
    overdue.add(id);
    changed = true;
  }
  if (changed) paint();
}

async function retrySummary(call) {
  const id = call.call_id;
  if (retrying.has(id)) return;
  retrying.add(id);
  retryErrors.delete(id);
  paint();
  try {
    const next = await source.retrySummary(id);
    pendingSince.delete(id);
    overdue.delete(id);
    upsert(next);
  } catch (error) {
    console.warn('Could not retry the summary:', error.message);
    if (!hideIfMissing(error, 'retry')) {
      retryErrors.set(id, forgotten(error) ? FORGOTTEN : 'Could not retry. Please try again.');
    }
  } finally {
    retrying.delete(id);
    paint();
  }
}

function verdictLabel(call) {
  const state = summaryState(call);
  if (state === 'ready') return VERDICTS[verdictOf(call)];
  return state === 'pending' ? 'Checking' : 'No verdict';
}

function retryFailure(id) {
  const box = el('div', 'retry-failure');
  box.setAttribute('role', 'alert');
  const dismiss = el('button', 'btn', 'Dismiss');
  dismiss.type = 'button';
  dismiss.addEventListener('click', () => {
    const slot = dismiss.closest('.summary-slot');
    retryErrors.delete(id);
    paint();
    slot?.focus();
  });
  box.append(el('p', '', retryErrors.get(id)), dismiss);
  return box;
}

function summaryBody(call) {
  const body = el('div', 'summary');
  const state = summaryState(call);

  if (state === 'ready') {
    const { two_line: twoLine, who, what } = call.summary;
    if (twoLine) body.append(el('p', 'two-line', twoLine));

    const facts = el('dl', 'facts');
    for (const [label, value] of [['Who', who], ['What', what]]) {
      if (!value) continue;
      facts.append(el('dt', '', label), el('dd', '', value));
    }
    body.append(facts);

    const bar = confidenceBar(call.summary, verdictOf(call));
    if (bar) body.append(bar);
  } else {
    const note = el('p', 'pending', SUMMARY_NOTES[state]); // announceSummaries() reads it out
    if (state === 'pending') note.append(el('span', 'dots'));
    body.append(note);
  }

  if (state === 'failed' || state === 'late') {
    const retry = el('button', 'btn retry', 'Retry summary');
    retry.type = 'button';
    retry.addEventListener('click', () => {
      // The button is redrawn away, so the keyboard stays on the card's summary.
      const slot = retry.closest('.summary-slot');
      void retrySummary(call);
      slot?.focus();
    });
    body.append(retry);
    if (retryErrors.has(call.call_id)) body.append(retryFailure(call.call_id));
  }

  if (ENDED_BY[call.ended_by]) body.append(el('p', 'ended-by', ENDED_BY[call.ended_by]));
  for (const { text } of call.pending_owner_messages || []) {
    body.append(el('p', 'undelivered', `Not delivered before the call ended: ${text}`));
  }

  return body;
}

// Chat bubbles that only append or patch, so scroll position survives each poll.
function createTranscript() {
  const box = el('div', 'transcript');
  box.tabIndex = 0;
  box.setAttribute('role', 'group');
  box.setAttribute('aria-label', 'Transcript');

  function update(messages = []) {
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 60;
    let changed = false;

    messages.forEach((message, i) => {
      const role = SPEAKERS[message.role] ? message.role : 'caller';
      let bubble = box.children[i];
      if (!bubble) {
        bubble = el('div');
        bubble.append(el('span', 'speaker'), el('p'));
        box.append(bubble);
        changed = true;
      }
      // The server marks an owner reply it could not speak, and gives up on it.
      const speaker = message.failed ? `${SPEAKERS[role]} · not delivered` : SPEAKERS[role];
      if (bubble.dataset.role !== role || bubble.firstElementChild.textContent !== speaker) {
        bubble.dataset.role = role;
        bubble.className = `bubble ${role}`;
        bubble.firstElementChild.textContent = speaker;
      }
      const text = bubble.lastElementChild;
      if (text.textContent !== message.text) {
        text.textContent = message.text;
        changed = true;
      }
    });

    while (box.children.length > messages.length) box.lastElementChild.remove();
    if (changed && atBottom) box.scrollTop = box.scrollHeight;
  }

  return { el: box, update };
}

// The state of each finished call's summary, to read out what changes. Null until the first list.
let summaryStates = null;

function announceSummaries(ended) {
  const first = summaryStates === null;
  summaryStates ??= new Map();
  for (const call of ended) {
    const state = summaryState(call);
    const before = summaryStates.get(call.call_id);
    if (before === state) continue;
    summaryStates.set(call.call_id, state);
    if (first) continue;
    // Whoever heard that it was being written, or was not, also hears that it arrived.
    const arrived = state === 'ready' && ['pending', 'late', 'failed'].includes(before);
    const note = arrived ? 'The summary is ready.' : SUMMARY_NOTES[state];
    if (note) $('announce').textContent = note;
  }
}

const signature = (call) => JSON.stringify(
  [call.status, call.summary, summaryState(call), call.ended_by, call.pending_owner_messages,
    call.caller_number, retryErrors.get(call.call_id)],
);

/* ---------- live risk and takeover ---------- */

function riskLevel(scam) {
  if (scam >= RISK_ALERT) return 'high';
  return scam >= RISK_CAUTION ? 'caution' : 'low';
}

const percent = (value) => `${Math.round(Math.min(1, Math.max(0, Number(value) || 0)) * 100)}%`;

function createRiskMeter() {
  const box = el('div', 'risk');
  const head = el('div', 'risk-head');
  const value = el('strong');
  head.append(el('span', '', 'Live scam risk'), value);

  const meter = el('div', 'meter');
  meter.setAttribute('role', 'meter');
  meter.setAttribute('aria-label', 'Live scam risk');
  meter.setAttribute('aria-valuemin', '0');
  meter.setAttribute('aria-valuemax', '100');
  const fill = el('span', 'meter-fill');
  meter.append(fill);

  const reason = el('p', 'risk-reason');
  box.append(head, meter, reason);

  function update(risk) {
    meter.hidden = !risk;
    if (!risk) {
      box.dataset.level = 'low';
      value.textContent = RISK_LEVELS.low;
      reason.textContent = '';
      return;
    }
    const level = riskLevel(risk.scam);
    const text = `${percent(risk.scam)} · ${RISK_LEVELS[level]}`;
    box.dataset.level = level;
    value.textContent = text;
    fill.style.width = percent(risk.scam);
    reason.textContent = capitalise(risk.reason);
    meter.setAttribute('aria-valuenow', String(Math.round(risk.scam * 100)));
    meter.setAttribute('aria-valuetext', [text, reason.textContent].filter(Boolean).join(', '));
  }

  return { el: box, update };
}

// Built once per live card, so typed text survives the polling.
function createTakeover(callId, onSent) {
  const box = el('div', 'takeover');
  const waiting = el('div', 'waiting');
  waiting.setAttribute('role', 'status');
  const chips = el('div', 'quick-replies');
  const form = el('form', 'say');

  const label = el('label', 'takeover-title', 'Tell the caller');
  const input = el('input');
  input.id = `say-${callId}`;
  label.htmlFor = input.id;
  input.type = 'text';
  input.maxLength = MAX_MESSAGE_CHARS;
  input.placeholder = 'Type a message';
  input.autocomplete = 'off';
  const submit = el('button', 'btn-send', 'Send');
  submit.type = 'submit';
  form.append(input, submit);

  const failure = el('p', 'send-error');
  failure.setAttribute('role', 'alert');
  failure.hidden = true;
  const closing = el('p', 'closing'); // rendered while empty, so its words are announced
  closing.setAttribute('role', 'status');

  const buttons = [submit];
  let sending = false;

  let queued = [];

  // The server says nothing more once a hang up is asked for, so nothing more is offered.
  // aria-disabled and readOnly rather than disabled, so keyboard focus stays where it was.
  function paint() {
    const ending = hangupRequested.has(callId);
    const note = ending ? 'Ending the call, so nothing more can be said.' : '';
    if (closing.textContent !== note) closing.textContent = note;
    box.classList.toggle('ending', ending);
    input.readOnly = ending;
    buttons.forEach((button) => button.setAttribute('aria-disabled', String(sending || ending)));
    for (const { chip, text } of replies) {
      chip.classList.toggle('queued', !ending && queued.some((message) => message.text === text));
    }
    const lead = ending ? 'Not said, the call is ending' : 'Waiting to tell the caller';
    const lines = queued.map(({ text }) => `${lead}: ${text}`);
    if (lines.join('\n') !== [...waiting.children].map((line) => line.textContent).join('\n')) {
      waiting.replaceChildren(...lines.map((line) => el('p', '', line)));
    }
  }

  function setSending(on) {
    sending = on;
    paint();
  }

  async function send(text) {
    if (sending || !text || hangupRequested.has(callId)) return false;
    setSending(true);
    failure.hidden = true;
    try {
      // The server answers after any turn in progress, so this can take a few seconds.
      const call = await source.sendOwnerMessage(callId, text);
      toast(hangupRequested.has(callId)
        ? 'The call is ending, so Kavalis may not say it' : 'Kavalis will say it in the caller’s language');
      onSent(call);
      return true;
    } catch (error) {
      console.warn('Could not send the message:', error.message);
      failure.textContent = SEND_ERRORS[error.status] || 'Could not send. Please try again';
      failure.hidden = false;
      return false;
    } finally {
      setSending(false);
    }
  }

  const replies = QUICK_REPLIES.map((text) => {
    const chip = el('button', 'quick-reply', text);
    chip.type = 'button';
    chip.addEventListener('click', () => send(text));
    buttons.push(chip);
    chips.append(chip);
    return { chip, text };
  });

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (await send(text) && input.value.trim() === text) input.value = '';
  });

  box.append(label, chips, form, closing, failure, waiting);
  box.dataset.takeover = callId;
  box.paint = paint;

  function update(pending = []) {
    queued = pending;
    paint();
  }

  return { el: box, update };
}

/* ---------- hang up ---------- */

// The banner and the live card each have a button, so dismissing the banner does not lose it.
// Both show the same state for a call: asked for or not, and the last error.
const hangupRequested = new Set();
const hangupErrors = new Map();

// The banner is a live region, so these write only on a change. A screen reader would
// read the whole warning again otherwise.
function paintHangup(button) {
  const asked = hangupRequested.has(button.dataset.hangup);
  const label = asked ? 'Ending the call…' : 'Warn & hang up';
  if (button.textContent !== label) button.textContent = label;
  if (button.getAttribute('aria-disabled') !== String(asked)) button.setAttribute('aria-disabled', String(asked));
}

function paintHangupError(node) {
  const message = hangupErrors.get(node.dataset.hangupError) || '';
  if (node.textContent !== message) node.textContent = message;
  if (node.hidden !== !message) node.hidden = !message;
}

function paintHangups() {
  document.querySelectorAll('[data-hangup]').forEach(paintHangup);
  document.querySelectorAll('[data-hangup-error]').forEach(paintHangupError);
  document.querySelectorAll('[data-takeover]').forEach((box) => box.paint());
}

async function warnAndHangUp(id) {
  if (!id || hangupRequested.has(id)) return;
  hangupRequested.add(id);
  hangupErrors.delete(id);
  paintHangups();
  try {
    upsert(await source.hangup(id));
  } catch (error) {
    console.warn('Could not hang up:', error.message);
    hangupRequested.delete(id);
    if (!hideIfMissing(error, 'hangup')) {
      hangupErrors.set(id, forgotten(error) ? FORGOTTEN : error.status === 409
        ? 'The call has already ended.' : 'Could not hang up. Please try again.');
      // A dismissed banner comes back, so nobody thinks the call was ended. Not once it has.
      const goingOn = error.status !== 409 && !forgotten(error) && calls.get(id)?.status === 'live';
      if (goingOn && alertLive && alertCallId === id && $('alert').hidden) openAlert();
    }
    paintHangups();
  }
}

function createHangup(callId) {
  const box = el('div', 'live-hangup hangup-control');
  const button = el('button', 'btn btn-hangup');
  button.type = 'button';
  button.dataset.hangup = callId;
  const note = el('p', 'hangup-note', 'Kavalis will warn the caller and end the call');
  note.id = `hangup-note-${callId}`;
  button.setAttribute('aria-describedby', note.id);
  const failure = el('p', 'hangup-failure');
  failure.setAttribute('role', 'alert');
  failure.dataset.hangupError = callId;
  box.append(button, note, failure);
  box.hidden = true;
  button.addEventListener('click', () => warnAndHangUp(callId));

  // Once offered it stays until the call ends, even if the score dips.
  let offered = false;
  function update(risk) {
    offered ||= risk?.scam >= RISK_ALERT || hangupRequested.has(callId);
    box.hidden = !offered;
    paintHangup(button);
    paintHangupError(failure);
  }

  return { el: box, update };
}

/* ---------- the three kinds of card ---------- */

function liveCard(call) {
  const card = el('article', 'card live-card');

  const head = el('div', 'live-head');
  const badge = el('span', 'live-badge', 'Live');
  const timer = el('span', 'timer');
  head.append(badge, timer);

  const title = el('h2', 'live-title');
  const wave = el('div', 'wave');
  wave.setAttribute('aria-hidden', 'true');
  for (let i = 0; i < 24; i++) {
    const stick = el('i');
    stick.style.animationDelay = `${(i % 7) * -0.17}s`;
    wave.append(stick);
  }

  const meter = createRiskMeter();
  const hangup = createHangup(call.call_id);
  const transcript = createTranscript();
  transcript.el.setAttribute('aria-live', 'polite');
  const turn = el('p', 'turn');
  const takeover = createTakeover(call.call_id, upsert);
  const relay = createRelay();
  const ladder = createLadder();
  card.append(head, title, wave, meter.el, hangup.el, ladder.el, transcript.el, turn, takeover.el, relay.el);
  card.tabIndex = -1; // takes focus from the banner when there is no hang up button

  function tick() {
    timer.textContent = formatElapsed(call.started_at);
  }

  function update(next) {
    call = next;
    const language = languageName(call.language);
    title.textContent = `Kavalis is talking to a caller${language ? ` · ${language}` : ''}`;
    const last = call.transcript?.at(-1);
    turn.textContent = !last ? 'Picking up' : last.role === 'agent' ? 'Caller is speaking' : 'Kavalis is replying';
    turn.append(el('span', 'dots'));
    meter.update(call.live_risk);
    hangup.update(call.live_risk);
    transcript.update(call.transcript);
    takeover.update(call.pending_owner_messages);
    relay.update(call);
    ladder.update(call);
    tick();
  }

  return { el: card, update, tick };
}

// The slot is redrawn when the call changes. It can take focus when its Retry button goes.
function summarySlot() {
  const slot = el('div', 'summary-slot');
  slot.tabIndex = -1;
  return slot;
}

function freshCard(call) {
  const card = el('article', 'card summary-card');
  card.tabIndex = -1; // takes the keyboard when its warning is closed
  const top = el('div', 'card-top');
  const tag = el('span', 'verdict');
  const meta = el('span', 'meta');
  top.append(tag, meta);

  const slot = summarySlot();
  const aftercare = createAftercare(call.call_id);
  const actions = el('div'); // after "Suniye", which is the first thing to do
  const ladder = createLadder();
  const relay = createRelay();
  const details = el('details', 'details');
  const transcript = createTranscript();
  details.append(el('summary', '', 'Transcript'), transcript.el);
  card.append(top, slot, aftercare.el, actions, ladder.el, relay.el, details);

  let seen;
  function update(next) {
    card.dataset.verdict = verdictOf(next) || 'pending';
    tag.textContent = verdictLabel(next);
    // Each part stays whole; on a narrow screen the line breaks between them.
    const parts = [languageName(next.language), formatWhen(next.started_at)].filter(Boolean);
    meta.replaceChildren(...parts.flatMap((part, i) => [...(i ? [' · '] : []), el('span', 'meta-part', part)]));
    if (seen !== signature(next)) {
      seen = signature(next);
      slot.replaceChildren(summaryBody(next));
      actions.replaceChildren(actionRow(next));
    }
    aftercare.update(next, summaryState(next));
    ladder.update(next);
    relay.update(next);
    transcript.update(next.transcript);
  }

  return { el: card, update };
}

function historyItem(call) {
  const item = el('article', 'card history-item');
  const toggle = el('button', 'row');
  toggle.type = 'button';
  toggle.setAttribute('aria-expanded', 'false');

  const tag = el('span', 'verdict small');
  const text = el('span', 'row-text');
  const who = el('span', 'row-who');
  const line = el('span', 'row-line');
  text.append(who, line);
  const side = el('span', 'row-side');
  const when = el('span', 'row-when');
  const language = el('span', 'row-lang');
  side.append(when, language);
  toggle.append(tag, text, side);

  const panel = el('div', 'panel');
  panel.hidden = true;
  const slot = summarySlot();
  const aftercare = createAftercare(call.call_id);
  const actions = el('div');
  const ladder = createLadder();
  const relay = createRelay();
  const transcript = createTranscript();
  panel.append(slot, aftercare.el, actions, ladder.el, relay.el,
    el('h3', 'panel-title', 'Transcript'), transcript.el);
  item.append(toggle, panel);

  toggle.addEventListener('click', () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
  });

  let seen;
  function update(next) {
    item.dataset.verdict = verdictOf(next) || 'pending';
    tag.textContent = verdictLabel(next);
    who.textContent = next.summary?.who || 'Unknown caller';
    line.textContent = next.summary?.what || next.transcript?.at(-1)?.text || '';
    when.textContent = formatWhen(next.started_at);
    language.textContent = languageName(next.language);
    if (seen !== signature(next)) {
      seen = signature(next);
      slot.replaceChildren(summaryBody(next));
      actions.replaceChildren(actionRow(next));
    }
    aftercare.update(next, summaryState(next));
    ladder.update(next);
    relay.update(next);
    transcript.update(next.transcript);
  }

  return { el: item, update };
}

/* ---------- list rendering ---------- */

// Reuses cards by call_id and moves a node only when it is out of place.
function syncList(container, views, calls, create) {
  const ids = new Set(calls.map((c) => c.call_id));
  for (const [id, view] of views) {
    if (!ids.has(id)) {
      view.el.remove();
      views.delete(id);
    }
  }
  calls.forEach((call, i) => {
    let view = views.get(call.call_id);
    if (!view) {
      view = create(call);
      views.set(call.call_id, view);
    }
    if (container.children[i] !== view.el) container.insertBefore(view.el, container.children[i] || null);
    view.update(call);
  });
}

const liveViews = new Map();
const freshViews = new Map();
const historyViews = new Map();

// Calls already finished when the page opened. Anything else that ends is "just handled".
let alreadyEnded = null;

function render(calls) {
  alreadyEnded ??= new Set(calls.filter((c) => c.status !== 'live').map((c) => c.call_id));

  const live = calls.filter((c) => c.status === 'live');
  const ended = calls.filter((c) => c.status !== 'live');
  const fresh = ended.filter((c) => !alreadyEnded.has(c.call_id));
  const past = ended.filter((c) => alreadyEnded.has(c.call_id));

  // The server remembers a hang up that was asked for, also across a reload.
  for (const call of live) if (call.hangup_requested) hangupRequested.add(call.call_id);
  // A live card that ends is replaced, so the keyboard follows the call to its new place.
  const held = [...liveViews].find(([, view]) => view.el.contains(document.activeElement))?.[0];
  syncList($('live'), liveViews, live, liveCard);
  syncList($('fresh'), freshViews, fresh, freshCard);
  syncList($('history'), historyViews, past, historyItem);

  announceSummaries(ended);
  $('idle').hidden = live.length > 0 || fresh.length > 0;
  $('fresh-section').hidden = fresh.length === 0;
  $('history-empty').hidden = past.length > 0;
  setStatus(live.length ? 'live' : 'ready', live.length ? 'On a call' : 'On duty');

  if (held && !liveViews.has(held)) focusCall(held); // only now is the new card shown
  updateAlert(calls);
  checkForScams(calls);
  paintHangups();
}

function setStatus(state, label) {
  const node = $('status');
  node.dataset.state = state;
  if (node.textContent !== label) node.textContent = label;
}

/* ---------- safety footer ---------- */

// With very large text on a small screen the pinned line would hide the page, so it scrolls with it.
function fitSafetyLine() {
  const footer = document.querySelector('.safety');
  footer.classList.toggle('in-flow', footer.offsetHeight > window.innerHeight / 4);
}

new ResizeObserver(fitSafetyLine).observe(document.querySelector('.safety'));
window.addEventListener('resize', fitSafetyLine);

/* ---------- scam alerts ---------- */

let knownScams = null;
let alertCallId = null;

// A live call alerts on its risk score, a finished one on its verdict.
function isScam(call) {
  return call.status === 'live' ? call.live_risk?.scam >= RISK_ALERT : verdictOf(call) === 'scam';
}

function checkForScams(calls) {
  // The first load records finished scams, so they do not alert again. A live one still does.
  knownScams ??= new Set(calls.filter((c) => c.status !== 'live' && isScam(c)).map((c) => c.call_id));
  for (const call of calls) {
    if (!isScam(call) || knownScams.has(call.call_id)) continue;
    knownScams.add(call.call_id);
    raiseAlert(call);
  }
}

let alertLive = false;
const dismissed = new Set();
const heldBack = []; // scams that finished while a live warning was up

// The box keeps its scroll position while hidden, so each opening starts at the title again.
function openAlert() {
  $('alert').hidden = false;
  document.querySelector('.alert-inner').scrollTop = 0;
}

function raiseAlert(call) {
  // A finished call never replaces a live warning, which holds the hang up button. It waits.
  if (call.status !== 'live' && alertLive && !$('alert').hidden) {
    heldBack.push(call);
    return;
  }
  // A finished warning still on screen is about to be covered, not lost.
  if (!alertLive && !$('alert').hidden && calls.has(alertCallId)) heldBack.push(calls.get(alertCallId));
  // Read first: the keyboard must not stay on hang up once it means another call, or is gone.
  const onOtherHangUp = document.activeElement === $('hangup') && call.call_id !== alertCallId;
  alertCallId = call.call_id;
  alertLive = call.status === 'live';
  const reason = capitalise((call.live_risk?.reason || 'suspicious caller').trim().replace(/[.!]+$/, ''));
  const message = alertLive
    ? `On the line now. ${reason}. Do not share any codes or money.`
    : call.summary.two_line || call.summary.what || 'Do not share any codes or money.';
  $('alert-title').textContent = alertLive ? 'Likely scam call in progress' : 'Scam call detected';
  $('alert-body').textContent = message;
  $('hangup').hidden = !alertLive;
  $('hangup-note').hidden = !alertLive;
  $('hangup').dataset.hangup = call.call_id;
  $('hangup-error').dataset.hangupError = call.call_id;
  paintHangups();
  openAlert();
  if (onOtherHangUp) $('alert-view').focus({ preventScroll: true });

  if ('Notification' in window && Notification.permission === 'granted') {
    try {
      new Notification(`Kavalis: ${$('alert-title').textContent.toLowerCase()}`, { body: message, tag: call.call_id });
    } catch {
      // Some mobile browsers only allow notifications from a service worker.
    }
  }
}

// A "call in progress" warning goes away with the call.
function updateAlert(list) {
  if (!alertLive || $('alert').hidden) return;
  if (list.some((call) => call.call_id === alertCallId && call.status === 'live')) return;
  const id = alertCallId;
  const held = $('alert').contains(document.activeElement);
  $('alert').hidden = true;
  nextAlert();
  if (held && $('alert').hidden) focusCall(id);
}

// Where the keyboard goes when the banner it was on closes: the card, or the history row.
function focusCall(id) {
  const card = (freshViews.get(id) || liveViews.get(id) || historyViews.get(id))?.el;
  // Without scrolling: View does its own, and a dismissal should not move the page.
  (card?.querySelector('.row') || card)?.focus({ preventScroll: true });
}

// When a warning closes: a live scam it covered comes first, then one that finished meanwhile.
function nextAlert() {
  // A live call covered while its score has dipped may climb again, so it can alert again.
  for (const call of calls.values()) {
    if (call.status === 'live' && !isScam(call) && !dismissed.has(call.call_id)) knownScams.delete(call.call_id);
  }
  const covered = [...calls.values()].find(
    (call) => call.status === 'live' && isScam(call) && !dismissed.has(call.call_id),
  );
  const next = covered || heldBack.shift();
  if (next) raiseAlert(next);
}

// How much of the top the banner covers, so scrolling and focus stop below it.
function measureAlert() {
  document.documentElement.style.setProperty('--alert-height', `${$('alert').offsetHeight}px`);
}
new ResizeObserver(measureAlert).observe($('alert'));

$('alert-close').addEventListener('click', () => {
  const id = alertCallId;
  const card = alertLive ? liveViews.get(id)?.el : null;
  dismissed.add(id);
  $('alert').hidden = true;
  nextAlert();
  // With no other warning, the keyboard moves on to the call: on a live card, its hang up button.
  if (!$('alert').hidden) return;
  if (!card) {
    focusCall(id);
    return;
  }
  const button = card.querySelector('[data-hangup]');
  button.focus();
  if (document.activeElement !== button) card.focus();
});
$('hangup').addEventListener('click', () => warnAndHangUp(alertCallId));

$('alert-view').addEventListener('click', () => {
  // A live warning stays up, because it holds the hang up button.
  const id = alertCallId;
  if (!alertLive) {
    $('alert').hidden = true;
    nextAlert();
  }
  measureAlert();
  const view = freshViews.get(id) || liveViews.get(id) || historyViews.get(id);
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches;
  view?.el.scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'start' });
  if ($('alert').hidden) focusCall(id);
});

function setupNotifications() {
  if (!('Notification' in window)) return;
  const button = $('notify');
  button.hidden = Notification.permission !== 'default';
  button.addEventListener('click', async () => {
    const permission = await Notification.requestPermission();
    button.hidden = permission !== 'default';
    toast(permission === 'granted' ? 'Scam alerts are on' : 'Scam alerts are off');
  });
}

/* ---------- server ---------- */

let ownerToken = readStored(TOKEN_KEY);
let linkToken = null; // From a link, not saved: tried only if the saved token is refused.
let events = null;

function useToken(token) {
  ownerToken = token;
  writeStored(TOKEN_KEY, token);
}

// ?token= leaves the address bar at once. It cannot push out a saved token that still works.
function seedToken() {
  const url = new URL(location.href);
  const token = url.searchParams.get('token');
  if (!token) return;
  url.searchParams.delete('token');
  history.replaceState(history.state, '', url);
  if (ownerToken) linkToken = token;
  else useToken(token);
}

seedToken();

async function api(path, options) {
  const sent = ownerToken;
  try {
    return await request(path, sent, options);
  } catch (error) {
    if (error.status !== 401) throw error;
    if (linkToken && sent === ownerToken) {
      useToken(linkToken);
      linkToken = null;
      if (events) watchEvents(); // the open stream still carries the refused token
    }
    if (sent === ownerToken) throw error;
    return request(path, ownerToken, options);
  }
}

async function request(path, token, { method = 'GET', body, timeout = 5000 } = {}) {
  const headers = {};
  if (token) headers['X-Owner-Token'] = token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: 'no-store',
    signal: AbortSignal.timeout(timeout),
  });
  if (!response.ok) {
    const { detail } = await response.json().catch(() => ({}));
    throw Object.assign(new Error(`${method} ${path} returned ${response.status}`), { status: response.status, detail });
  }
  return response.json();
}

function post(callId, action, body, timeout) {
  return api(`/api/calls/${encodeURIComponent(callId)}/${action}`, { method: 'POST', body, timeout });
}

const source = MOCK ? createMock() : {
  getCalls: () => api('/api/calls'),
  sendOwnerMessage: (callId, text) => post(callId, 'owner_message', { text }, 60000),
  hangup: (callId) => post(callId, 'hangup', {}, 60000),
  retrySummary: (callId) => post(callId, 'summary/retry', undefined, 90000),
  briefing: (callId, language) => post(callId, 'briefing', { language }, 120000),
};

/* ---------- which endpoints exist ---------- */

const FEATURE_PATHS = {
  events: /^\/api\/events$/,
  hangup: /\/hangup$/,
  retry: /\/summary\/retry$/,
  briefing: /\/briefing$/,
  voicelab: /^\/api\/demo\/tts-compare$/,
};

// A missing feature puts a class on <body> that hides its controls.
const markMissing = (feature) => document.body.classList.add(`no-${feature}`);

// The server's answer for a call it no longer has, for example after its data is reset.
const forgotten = (error) => error.status === 404 && error.detail === 'No such call';

// An older server answers 404, or 405 when the page files catch the path.
function hideIfMissing(error, feature) {
  const missing = (error.status === 404 && !forgotten(error)) || error.status === 405;
  if (missing) markMissing(feature);
  return missing;
}

// The server's own route list, so nothing missing is ever requested.
async function detectFeatures() {
  let paths;
  try {
    paths = Object.keys((await api('/openapi.json')).paths);
  } catch (error) {
    // Unknown: offer everything, and hide a control when its endpoint answers 404.
    console.warn('Could not list the server endpoints:', error.message);
    return;
  }
  for (const [feature, pattern] of Object.entries(FEATURE_PATHS)) {
    if (!paths.some((path) => pattern.test(path))) markMissing(feature);
  }
}

/* ---------- live data: events, with polling behind them ---------- */

const calls = new Map();
let loaded = false;
let loading = false;
let streaming = false;
let stale = true; // A full list is needed: at the start, after a failure and when events (re)connect.
let arrivals = null; // Calls that changed while a full list was on its way. They are newer than it.

function paint() {
  render([...calls.values()].sort((a, b) => (toDate(b.started_at) ?? 0) - (toDate(a.started_at) ?? 0)));
}

function upsert(call) {
  if (!call?.call_id) return;
  arrivals?.set(call.call_id, call);
  calls.set(call.call_id, call);
  if (loaded) paint();
}

async function refresh() {
  if (loading) return;
  loading = true;
  stale = false;
  arrivals = new Map();
  try {
    const list = await source.getCalls();
    calls.clear();
    for (const call of list) calls.set(call.call_id, call);
    for (const [id, call] of arrivals) calls.set(id, call);
    loaded = true;
    $('locked').hidden = true;
    $('history-section').hidden = false;
    paint();
  } catch (error) {
    stale = true;
    console.warn('Could not load calls:', error.message);
    const locked = error.status === 401 || error.status === 403;
    $('locked').hidden = !locked;
    $('history-section').hidden = locked;
    setStatus('offline', locked ? 'Needs owner link' : 'Reconnecting');
  } finally {
    arrivals = null;
    loading = false;
  }
}

function watchEvents() {
  if (document.body.classList.contains('no-events') || !('EventSource' in window)) return;
  events?.close();
  streaming = false;
  $('stream').hidden = true;
  const query = ownerToken ? `?token=${encodeURIComponent(ownerToken)}` : '';
  events = new EventSource(`/api/events${query}`);

  events.addEventListener('open', () => {
    streaming = true;
    stale = true;
    $('stream').hidden = false;
    void refresh();
  });
  // The browser retries a dropped stream itself. Polling covers the gap, or all of it.
  events.addEventListener('error', () => {
    streaming = false;
    $('stream').hidden = true;
  });
  events.addEventListener('call', (event) => {
    try {
      upsert(JSON.parse(event.data));
    } catch (error) {
      console.warn('Ignored a bad call event:', error.message);
    }
  });
}

async function poll() {
  if (!streaming || stale) await refresh();
  setTimeout(poll, POLL_MS);
}

async function start() {
  $('mock-badge').hidden = !MOCK;
  setupNotifications();
  setInterval(() => {
    liveViews.forEach((view) => view.tick());
    checkOverdue();
  }, 1000);
  if (!MOCK) {
    await detectFeatures();
    watchEvents();
    void loadVoiceLab(); // not awaited: the calls must not wait for it
  }
  await poll();
}

void start();
