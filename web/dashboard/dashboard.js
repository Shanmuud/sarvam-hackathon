'use strict';

const POLL_MS = 1500;
const MOCK = new URLSearchParams(location.search).get('mock') === '1';

const LANGUAGES = {
  as: 'Assamese', bn: 'Bengali', en: 'English', gu: 'Gujarati', hi: 'Hindi',
  kn: 'Kannada', ml: 'Malayalam', mr: 'Marathi', od: 'Odia', or: 'Odia',
  pa: 'Punjabi', ta: 'Tamil', te: 'Telugu', ur: 'Urdu',
};

const VERDICTS = { genuine: 'Genuine', spam: 'Spam', scam: 'Scam' };

const SPEAKERS = { agent: 'Haan Ji', caller: 'Caller', owner: 'You' };

const QUICK_REPLIES = [
  'Leave it with the security guard',
  'Call back in 1 hour',
  "Not interested, please don't call again",
];
const MAX_MESSAGE_CHARS = 500;

// Live scam score: the meter turns amber at the first, red (with the banner) at the second.
const RISK_CAUTION = 0.35;
const RISK_ALERT = 0.7;
const RISK_LEVELS = { low: 'Low risk', caution: 'Be careful', high: 'Likely scam' };

/* ---------- small helpers ---------- */

const $ = (id) => document.getElementById(id);

// All call text comes from a caller, so it only ever goes in as textContent.
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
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
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.hidden = true; }, 2600);
}

/* ---------- shared pieces ---------- */

const blocked = new Set();

function paintBlock(button) {
  const on = blocked.has(button.dataset.block);
  button.textContent = on ? 'Blocked ✓' : 'Block';
  button.setAttribute('aria-pressed', String(on));
}

function actionRow(call) {
  const row = el('div', 'actions');

  const back = el('button', 'btn', 'Call back');
  back.type = 'button';
  // The call data carries no phone number, so this cannot dial yet.
  back.addEventListener('click', () => toast('Calling back is not connected yet'));

  const block = el('button', 'btn btn-block');
  block.type = 'button';
  block.dataset.block = call.call_id;
  paintBlock(block);
  block.addEventListener('click', () => {
    const id = block.dataset.block;
    if (blocked.has(id)) blocked.delete(id); else blocked.add(id);
    document.querySelectorAll('[data-block]').forEach(paintBlock);
    toast(blocked.has(id) ? 'Caller blocked' : 'Caller unblocked');
  });

  row.append(back, block);
  return row;
}

function confidenceBar(summary, verdict) {
  const conf = confidenceOf(summary);
  if (!conf) return null;

  const wrap = el('div', 'confidence');
  const head = el('div', 'confidence-head');
  head.append(el('span', '', 'Confidence'), el('strong', '', `${Math.round(conf[verdict] * 100)}% ${VERDICTS[verdict].toLowerCase()}`));

  const bar = el('div', 'bar');
  bar.setAttribute('aria-hidden', 'true');
  const legend = el('div', 'legend');
  for (const key of Object.keys(VERDICTS)) {
    const segment = el('span', `seg seg-${key}`);
    segment.style.width = `${conf[key] * 100}%`;
    bar.append(segment);
    legend.append(el('span', `key key-${key}`, `${VERDICTS[key]} ${Math.round(conf[key] * 100)}%`));
  }

  wrap.append(head, bar, legend);
  return wrap;
}

function summaryBody(call) {
  const body = el('div', 'summary');
  const verdict = verdictOf(call);

  if (!verdict) {
    const pending = el('p', 'pending', 'Haan Ji is writing the summary');
    pending.append(el('span', 'dots'));
    body.append(pending);
    return body;
  }

  for (const { text } of call.pending_owner_messages || []) {
    body.append(el('p', 'undelivered', `Not delivered before the call ended: ${text}`));
  }

  const { two_line: twoLine, who, what } = call.summary;
  if (twoLine) body.append(el('p', 'two-line', twoLine));

  const facts = el('dl', 'facts');
  for (const [label, value] of [['Who', who], ['What', what]]) {
    if (!value) continue;
    facts.append(el('dt', '', label), el('dd', '', value));
  }
  body.append(facts);

  const bar = confidenceBar(call.summary, verdict);
  if (bar) body.append(bar);
  body.append(actionRow(call));
  return body;
}

// Chat bubbles that only append or patch, so scroll position survives each poll.
function createTranscript() {
  const box = el('div', 'transcript');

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
      if (bubble.dataset.role !== role) {
        bubble.dataset.role = role;
        bubble.className = `bubble ${role}`;
        bubble.firstElementChild.textContent = SPEAKERS[role];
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

const signature = (call) => JSON.stringify([call.status, call.summary]);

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
  box.hidden = true;

  function update(risk) {
    box.hidden = !risk;
    if (!risk) return;
    const level = riskLevel(risk.scam);
    const text = `${percent(risk.scam)} · ${RISK_LEVELS[level]}`;
    box.dataset.level = level;
    value.textContent = text;
    fill.style.width = percent(risk.scam);
    reason.textContent = risk.reason || '';
    meter.setAttribute('aria-valuenow', String(Math.round(risk.scam * 100)));
    meter.setAttribute('aria-valuetext', [text, risk.reason].filter(Boolean).join(', '));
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

  const buttons = [submit];
  let sending = false;

  async function send(text) {
    if (sending || !text) return false;
    sending = true;
    buttons.forEach((button) => { button.disabled = true; });
    try {
      // The server answers after any turn in progress, so this can take a few seconds.
      const call = await sendOwnerMessage(callId, text);
      toast('Haan Ji will say it in the caller’s language');
      onSent(call);
      return true;
    } catch (error) {
      console.warn('Could not send the message:', error.message);
      toast(error.status === 409 ? 'The call has already ended'
        : error.status === 429 ? 'Wait until your earlier messages are spoken'
          : 'Could not send. Please try again');
      return false;
    } finally {
      sending = false;
      buttons.forEach((button) => { button.disabled = false; });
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

  box.append(label, chips, form, waiting);

  let seen;
  function update(pending = []) {
    const next = JSON.stringify(pending);
    if (seen === next) return;
    seen = next;
    waiting.replaceChildren(...pending.map(({ text }) => el('p', '', `Waiting to tell the caller: ${text}`)));
    for (const { chip, text } of replies) {
      chip.classList.toggle('queued', pending.some((message) => message.text === text));
    }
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
  const transcript = createTranscript();
  transcript.el.setAttribute('aria-live', 'polite');
  const turn = el('p', 'turn');
  const takeover = createTakeover(call.call_id, (next) => update(next));
  card.append(head, title, wave, meter.el, transcript.el, turn, takeover.el);

  function tick() {
    timer.textContent = formatElapsed(call.started_at);
  }

  function update(next) {
    call = next;
    const language = languageName(call.language);
    title.textContent = `Haan Ji is talking to a caller${language ? ` · ${language}` : ''}`;
    const last = call.transcript?.at(-1);
    turn.textContent = !last ? 'Picking up' : last.role === 'agent' ? 'Caller is speaking' : 'Haan Ji is replying';
    turn.append(el('span', 'dots'));
    meter.update(call.live_risk);
    transcript.update(call.transcript);
    takeover.update(call.pending_owner_messages);
    tick();
  }

  return { el: card, update, tick };
}

function freshCard(call) {
  const card = el('article', 'card summary-card');
  const top = el('div', 'card-top');
  const tag = el('span', 'verdict');
  const meta = el('span', 'meta');
  top.append(tag, meta);

  const slot = el('div');
  const details = el('details', 'details');
  const transcript = createTranscript();
  details.append(el('summary', '', 'Transcript'), transcript.el);
  card.append(top, slot, details);

  let seen;
  function update(next) {
    const verdict = verdictOf(next);
    card.dataset.verdict = verdict || 'pending';
    tag.textContent = verdict ? VERDICTS[verdict] : 'Checking';
    meta.textContent = [languageName(next.language), formatWhen(next.started_at)].filter(Boolean).join(' · ');
    if (seen !== signature(next)) {
      seen = signature(next);
      slot.replaceChildren(summaryBody(next));
    }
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
  const slot = el('div');
  const transcript = createTranscript();
  panel.append(slot, el('h3', 'panel-title', 'Transcript'), transcript.el);
  item.append(toggle, panel);

  toggle.addEventListener('click', () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
  });

  let seen;
  function update(next) {
    const verdict = verdictOf(next);
    item.dataset.verdict = verdict || 'pending';
    tag.textContent = verdict ? VERDICTS[verdict] : 'Checking';
    who.textContent = next.summary?.who || 'Unknown caller';
    line.textContent = next.summary?.what || next.transcript?.at(-1)?.text || '';
    when.textContent = formatWhen(next.started_at);
    language.textContent = languageName(next.language);
    if (seen !== signature(next)) {
      seen = signature(next);
      slot.replaceChildren(summaryBody(next));
    }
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

  syncList($('live'), liveViews, live, liveCard);
  syncList($('fresh'), freshViews, fresh, freshCard);
  syncList($('history'), historyViews, past, historyItem);

  $('idle').hidden = live.length > 0 || fresh.length > 0;
  $('fresh-section').hidden = fresh.length === 0;
  $('history-empty').hidden = past.length > 0;
  setStatus(live.length ? 'live' : 'ready', live.length ? 'On a call' : 'On duty');

  checkForScams(calls);
}

function setStatus(state, label) {
  const node = $('status');
  node.dataset.state = state;
  if (node.textContent !== label) node.textContent = label;
}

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

function raiseAlert(call) {
  alertCallId = call.call_id;
  const live = call.status === 'live';
  const message = live
    ? `On the line now: ${call.live_risk.reason || 'suspicious caller'}. Do not share any codes or money.`
    : call.summary.two_line || call.summary.what || 'Do not share any codes or money.';
  $('alert-title').textContent = live ? 'Likely scam call in progress' : 'Scam call detected';
  $('alert-body').textContent = message;
  $('alert').hidden = false;

  if ('Notification' in window && Notification.permission === 'granted') {
    try {
      new Notification(`Haan Ji: ${$('alert-title').textContent.toLowerCase()}`, { body: message, tag: call.call_id });
    } catch {
      // Some mobile browsers only allow notifications from a service worker.
    }
  }
}

$('alert-close').addEventListener('click', () => { $('alert').hidden = true; });

$('alert-view').addEventListener('click', () => {
  $('alert').hidden = true;
  const view = freshViews.get(alertCallId) || liveViews.get(alertCallId) || historyViews.get(alertCallId);
  view?.el.scrollIntoView({ behavior: 'smooth', block: 'start' });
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

/* ---------- mock data (?mock=1) ---------- */

function createMock() {
  const start = Date.now();
  const ago = (minutes) => new Date(start - minutes * 60000).toISOString();
  const at = (seconds) => new Date(start + seconds * 1000).toISOString();
  const agent = (text) => ({ role: 'agent', text });
  const caller = (text) => ({ role: 'caller', text });

  const script = [
    [1, agent('నమస్కారం, నేను Haan Ji. ఫోన్ యజమాని తరఫున మాట్లాడుతున్నాను. మీరు ఎవరు?')],
    [3.5, caller('హలో, నేను కొరియర్ కంపెనీ నుంచి మాట్లాడుతున్నాను. మీ పేరు మీద ఒక parcel వచ్చింది.')],
    [6.5, agent('సరే. ఏ కొరియర్ కంపెనీ? Tracking number చెప్పగలరా?')],
    [9.5, caller('Tracking number is not needed. Your parcel is stuck, and it will be returned today.')],
    [12.5, agent('I see. What do you need from the owner?')],
    [15, caller('మీ ఫోన్‌కి ఒక OTP వస్తుంది. ఆ ఆరు అంకెలు వెంటనే చెప్పండి.')],
    [18, agent('క్షమించండి, OTP ఎవరికీ చెప్పము. Parcel కోసం ఫోన్‌లో OTP అవసరం లేదు.')],
    [25, caller('Tell me the OTP now, or a police case will be filed in your name!')],
    [28, agent('OTP ఇవ్వడం కుదరదు. ఈ కాల్ గురించి యజమానికి చెప్తాను. ధన్యవాదాలు.')],
  ];
  // [second, scam score, reason], one per caller turn.
  const risks = [
    [3.5, 0.12, 'no warning signs'],
    [9.5, 0.46, 'threatens or rushes'],
    [15, 0.86, 'asked for OTP, PIN or password'],
    [25, 0.97, 'threatens or rushes'],
  ];
  // If no chip has been pressed by now, the demo presses one itself.
  const AUTO_REPLY_AT = 21;
  const ENDS_AT = 40;
  const SUMMARY_AT = 42;

  // The demo has no translator: typed messages are spoken as written.
  const translations = {
    [QUICK_REPLIES[0]]: 'దయచేసి దాన్ని సెక్యూరిటీ గార్డ్ దగ్గర పెట్టండి.',
    [QUICK_REPLIES[1]]: 'ఒక గంట తర్వాత మళ్ళీ కాల్ చేయండి.',
    [QUICK_REPLIES[2]]: 'మాకు ఆసక్తి లేదు, దయచేసి మళ్ళీ కాల్ చేయకండి.',
  };
  const sent = [];

  const history = [
    {
      call_id: 'mock-delivery',
      started_at: ago(38),
      status: 'ended',
      language: 'hi-IN',
      transcript: [
        agent('नमस्ते, मैं Haan Ji हूँ। आप किस बारे में कॉल कर रहे हैं?'),
        caller('आपका grocery order लेकर गेट पर खड़ा हूँ।'),
        agent('ठीक है, कृपया guard के पास छोड़ दीजिए। मैं बता दूँगी।'),
      ],
      summary: {
        who: 'Delivery rider',
        what: 'Waiting at the gate with your grocery order',
        verdict: 'genuine',
        confidence: { genuine: 0.94, spam: 0.04, scam: 0.02 },
        two_line: 'A delivery rider came with your grocery order.\nHaan Ji asked them to leave it with the guard.',
      },
    },
    {
      call_id: 'mock-loan',
      started_at: ago(142),
      status: 'ended',
      language: 'en-IN',
      transcript: [
        agent('Hello, this is Haan Ji. May I know why you are calling?'),
        caller('We have a pre-approved personal loan of five lakh rupees for you.'),
        agent('The owner is not interested. Please remove this number from your list.'),
      ],
      summary: {
        who: 'Loan sales agent',
        what: 'Offering a pre-approved personal loan',
        verdict: 'spam',
        confidence: { genuine: 0.05, spam: 0.89, scam: 0.06 },
        two_line: 'A sales call about a personal loan.\nNothing you need to do.',
      },
    },
    {
      call_id: 'mock-clinic',
      started_at: ago(1310),
      status: 'ended',
      language: 'ta-IN',
      transcript: [
        agent('வணக்கம், நான் Haan Ji. என்ன விஷயமாக அழைக்கிறீர்கள்?'),
        caller('Clinic-ல இருந்து பேசுறோம். நாளைக்கு காலை 10:30 appointment இருக்கு.'),
        agent('சரி, உரிமையாளரிடம் சொல்கிறேன். நன்றி.'),
      ],
      summary: {
        who: 'Clinic reception',
        what: 'Reminder for a 10:30 appointment',
        verdict: 'genuine',
        confidence: { genuine: 0.97, spam: 0.02, scam: 0.01 },
        two_line: 'Your clinic called to confirm an appointment.\nIt is at 10:30 in the morning.',
      },
    },
  ];

  const scamSummary = {
    who: 'Caller posing as a courier company',
    what: 'Demanded your OTP to release a parcel, then threatened a police case',
    verdict: 'scam',
    confidence: { genuine: 0.01, spam: 0.03, scam: 0.96 },
    two_line: 'Fake courier asked for your OTP and threatened you.\nHaan Ji refused. Do not call back or share any code.',
  };

  const elapsedSeconds = () => (Date.now() - start) / 1000;

  function courierCall() {
    const elapsed = elapsedSeconds();
    if (elapsed >= AUTO_REPLY_AT && !sent.length) sent.push({ text: QUICK_REPLIES[2], time: AUTO_REPLY_AT });

    // Like the server: the next agent line after a message is that message, translated.
    const waiting = [...sent];
    const transcript = [];
    for (const [t, message] of script.filter(([t]) => t <= elapsed)) {
      const due = message.role === 'agent' ? waiting.filter((m) => m.time < t) : [];
      if (!due.length) {
        transcript.push({ ...message, ts: at(t) });
        continue;
      }
      waiting.splice(0, due.length);
      for (const m of due) transcript.push({ role: 'owner', text: m.text, ts: at(m.time) });
      transcript.push({ ...agent(due.map((m) => translations[m.text] || m.text).join(' ')), ts: at(t) });
    }

    const risk = risks.findLast(([t]) => t <= elapsed);
    return {
      call_id: 'mock-courier',
      started_at: at(0),
      status: elapsed < ENDS_AT ? 'live' : 'ended',
      language: 'te-IN',
      transcript,
      live_risk: risk ? { genuine: (1 - risk[1]) * 0.8, spam: (1 - risk[1]) * 0.2, scam: risk[1], reason: risk[2] } : null,
      pending_owner_messages: waiting.map(({ text, time }) => ({ text, ts: at(time) })),
      summary: elapsed < SUMMARY_AT ? null : scamSummary,
    };
  }

  return {
    getCalls: async () => [courierCall(), ...history],
    sendOwnerMessage: async (callId, text) => {
      sent.push({ text, time: elapsedSeconds() });
      return courierCall();
    },
  };
}

/* ---------- polling ---------- */

async function fetchCalls() {
  const response = await fetch('/api/calls', { cache: 'no-store', signal: AbortSignal.timeout(5000) });
  if (!response.ok) throw new Error(`GET /api/calls returned ${response.status}`);
  return response.json();
}

async function postOwnerMessage(callId, text) {
  const response = await fetch(`/api/calls/${encodeURIComponent(callId)}/owner_message`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
    signal: AbortSignal.timeout(60000),
  });
  if (!response.ok) {
    throw Object.assign(new Error(`owner_message returned ${response.status}`), { status: response.status });
  }
  return response.json();
}

const { getCalls, sendOwnerMessage } = MOCK
  ? createMock()
  : { getCalls: fetchCalls, sendOwnerMessage: postOwnerMessage };

async function poll() {
  try {
    render(await getCalls());
  } catch (error) {
    console.warn('Could not load calls:', error.message);
    setStatus('offline', 'Reconnecting');
  }
  setTimeout(poll, POLL_MS);
}

$('mock-badge').hidden = !MOCK;
setupNotifications();
setInterval(() => liveViews.forEach((view) => view.tick()), 1000);
void poll();
