'use strict';

// What the family can do with a finished call: hear it in their language, and report a scam.
// Each card builds these once, so a redraw of the summary never stops the audio.

const BRIEFING_LANGUAGES = { 'hi-IN': 'हिन्दी', 'te-IN': 'తెలుగు', 'ta-IN': 'தமிழ்' };
const BRIEFING_LANGUAGE_KEY = 'haanjiBriefingLanguage';
// Official pages: the national cyber crime portal, and Chakshu on Sanchar Saathi (Department of Telecom).
const CYBERCRIME_SITE = 'https://cybercrime.gov.in/';
const CHAKSHU_SITE = 'https://sancharsaathi.gov.in/sfc/';
const KEY_LINES = 5;

/* ---------- "Listen for Amma / Papa" ---------- */

function createBriefing(callId) {
  const box = el('div', 'briefing');

  const picker = el('fieldset', 'langs');
  picker.append(el('legend', '', 'Speak in'));
  const radios = Object.entries(BRIEFING_LANGUAGES).map(([code, name]) => {
    const label = el('label', 'lang');
    const radio = el('input');
    radio.type = 'radio';
    radio.name = `language-${callId}`;
    radio.value = code;
    const text = el('span', '', name);
    text.lang = code.slice(0, 2);
    label.append(radio, text);
    picker.append(label);
    radio.addEventListener('change', () => writeStored(BRIEFING_LANGUAGE_KEY, code));
    return radio;
  });

  const listen = el('button', 'listen');
  listen.type = 'button';
  const icon = el('span', 'listen-icon', '▶');
  icon.setAttribute('aria-hidden', 'true');
  const words = el('span', 'listen-words');
  const hindi = el('span', '', 'Suniye');
  hindi.lang = 'hi-Latn';
  const telugu = el('span', '', 'వినండి');
  telugu.lang = 'te';
  const both = el('strong');
  both.append(hindi, ' / ', telugu);
  const what = el('span', '', 'Listen for Amma / Papa');
  words.append(both, what);
  listen.append(icon, words);

  const status = el('p', 'briefing-status');
  status.setAttribute('role', 'status');
  const spoken = el('p', 'briefing-text');
  spoken.hidden = true;
  const audio = el('audio');
  audio.controls = true;
  audio.hidden = true;
  audio.setAttribute('aria-label', 'Spoken briefing');
  // The button comes first: one tap is enough, and the language is already chosen.
  box.append(listen, status, picker, spoken, audio);

  let busy = false;
  listen.addEventListener('click', async () => {
    if (busy) return;
    busy = true;
    listen.setAttribute('aria-disabled', 'true');
    what.textContent = 'Listen for Amma / Papa';
    status.textContent = 'Getting it ready…';
    try {
      const language = radios.find((radio) => radio.checked).value;
      const briefing = await source.briefing(callId, language);
      spoken.textContent = briefing.text;
      spoken.lang = String(briefing.language || language).slice(0, 2);
      spoken.hidden = false;
      audio.src = `data:${briefing.mime};base64,${briefing.audio_b64}`;
      audio.hidden = false;
      status.textContent = briefing.note || '';
      // A browser may refuse to start sound this long after the tap.
      audio.play().catch(() => { status.textContent = 'Press play to listen.'; });
    } catch (error) {
      console.warn('Could not get the briefing:', error.message);
      if (hideIfMissing(error, 'briefing')) return;
      if (forgotten(error)) status.textContent = FORGOTTEN;
      else {
        status.textContent = error.status === 409
          ? 'The summary is not ready yet. Try again in a moment.'
          : 'Could not get the briefing. Please try again.';
        what.textContent = 'Try again';
      }
    } finally {
      busy = false;
      listen.removeAttribute('aria-disabled');
    }
  });

  // Starts on the last choice, else the caller's language if it is one of the three.
  function suggest(callLanguage) {
    if (radios.some((radio) => radio.checked)) return;
    const preferred = [readStored(BRIEFING_LANGUAGE_KEY), callLanguage].find((code) => BRIEFING_LANGUAGES[code]);
    radios.find((radio) => radio.value === (preferred || 'hi-IN')).checked = true;
  }

  return { el: box, suggest };
}

/* ---------- 1930 / Chakshu evidence ---------- */

// The verdict decides. Without one, a high live score still counts.
function isScamEvidence(call) {
  if (call.status === 'live') return false;
  const verdict = verdictOf(call);
  return verdict ? verdict === 'scam' : call.live_risk?.scam >= RISK_ALERT;
}

function reportText(call) {
  const started = toDate(call.started_at);
  const time = started ? started.toLocaleString('en-IN', {
    day: 'numeric', month: 'short', year: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short',
  }) : 'Not recorded';
  const confidence = confidenceOf(call.summary);
  let verdict = `Likely scam (live risk ${percent(call.live_risk?.scam)}, no final verdict)`;
  if (verdictOf(call)) verdict = confidence ? `Scam (${percent(confidence.scam)} confidence)` : 'Scam';
  const lines = (call.transcript || []).filter((message) => message.role === 'caller').slice(-KEY_LINES);

  return [
    'Scam call report',
    `Time: ${time}`,
    'Category: Suspected fraud call',
    "Caller's number: (copy it from your phone's call log)",
    `Claimed identity: ${call.summary?.who || 'Not recorded'}`,
    `What was asked for: ${call.summary?.what || capitalise(call.live_risk?.reason) || 'Not recorded'}`,
    `Verdict: ${verdict}`,
    'What the caller said:',
    ...lines.map((message) => `- "${message.text}"`),
  ].join('\n');
}

function externalLink(className, text, href) {
  const link = el('a', className, text);
  link.href = href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

// One way to report, and one line on when it is the right one.
function createChoice(main, when, ...others) {
  const choice = el('div', 'choice');
  choice.append(main, el('p', '', when), ...others);
  return choice;
}

function createEvidence() {
  const box = el('section', 'evidence');
  box.setAttribute('aria-label', 'Report this scam');
  box.hidden = true;

  const report = el('pre', 'evidence-text');
  report.tabIndex = 0;
  report.setAttribute('role', 'group');
  report.setAttribute('aria-label', 'Scam call report');

  const copy = el('button', 'btn', 'Copy');
  copy.type = 'button';
  const call = el('a', 'btn btn-call', 'Money already sent? Call 1930 now');
  call.href = 'tel:1930';
  const money = createChoice(call, 'Use this if money has left an account. Every minute counts.',
    externalLink('btn', 'Then file it on cybercrime.gov.in', CYBERCRIME_SITE));
  const nothing = createChoice(
    externalLink('btn', 'Nothing lost? Report the number on Chakshu', CHAKSHU_SITE),
    'Use this for a suspicious call where no money was lost.',
  );

  const status = el('p', 'evidence-status');
  status.setAttribute('role', 'status');
  box.append(el('h3', 'panel-title', 'Report this scam'), money, nothing,
    el('h4', 'evidence-head', 'Details for your report'), report, copy, status);

  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(report.textContent);
      status.textContent = 'Copied. Paste it into your report.';
    } catch {
      // No clipboard, for example over plain http: select the text for the phone's own Copy.
      window.getSelection().selectAllChildren(report);
      status.textContent = 'The report is selected. Use your phone’s Copy.';
    }
  });

  function update(next) {
    box.hidden = !isScamEvidence(next);
    if (box.hidden) return;
    const text = reportText(next);
    if (report.textContent !== text) report.textContent = text;
  }

  return { el: box, update };
}

function createAftercare(callId) {
  const box = el('div', 'aftercare');
  const briefing = createBriefing(callId);
  const evidence = createEvidence();
  box.append(briefing.el, evidence.el);

  function update(call, summary) {
    box.hidden = call.status === 'live';
    // Nothing was said, so there is nothing to speak.
    briefing.el.hidden = summary === 'empty';
    briefing.suggest(call.language);
    evidence.update(call);
  }

  return { el: box, update };
}
