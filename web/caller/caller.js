/* Kavalis caller page. States: idle → connecting → speaking ⇄ ready → recording → thinking → … → idle. */
(() => {
  'use strict';

  const MOCK = new URLSearchParams(location.search).get('mock') === '1';
  const MIN_HOLD_MS = 300;
  const MAX_HOLD_MS = 29000; // Saaras real-time STT accepts up to 30 s of audio.
  const MIN_RING_MS = 1600;
  const LINE_GAP_MS = 2500;

  // One-click sample callers: bundled recordings sent through the real /turn endpoint.
  const SCENARIOS = {
    kyc: { clips: 3, gap: LINE_GAP_MS, hint: 'Next sample line in a moment · hold the mic to take over' },
    // The longer gap leaves time to answer from the dashboard before the next line.
    delivery: { clips: 3, gap: 8000, hint: 'Reply from your dashboard now · the next line follows' },
    arrest: { clips: 3, gap: LINE_GAP_MS, hint: 'Next sample line in a moment · hold the mic to take over' },
  };

  const LANGUAGES = {
    as: 'অসমীয়া', bn: 'বাংলা', en: 'English', gu: 'ગુજરાતી', hi: 'हिंदी', kn: 'ಕನ್ನಡ',
    ml: 'മലയാളം', mr: 'मराठी', od: 'ଓଡ଼ିଆ', or: 'ଓଡ଼ିଆ', pa: 'ਪੰਜਾਬੀ', ta: 'தமிழ்',
    te: 'తెలుగు', ur: 'اردو',
  };

  const $ = (id) => document.getElementById(id);
  const phone = document.querySelector('.phone');
  const ui = {
    startScreen: $('startScreen'), startNotice: $('startNotice'),
    callButton: $('callButton'), callLabel: $('callLabel'),
    callScreen: $('callScreen'), timer: $('timer'), status: $('status'),
    chip: $('languageChip'), transcript: $('transcript'),
    hint: $('hint'), mic: $('micButton'), hangup: $('hangupButton'),
    samples: $('samples'),
  };

  const player = new Audio();
  let toneContext = null;
  let call = null; // Everything that belongs to the current call. Null when there is none.

  /* ---------- transport ---------- */

  function request(path, options) {
    return MOCK ? mockFetch(path, options) : fetch(path, options);
  }

  async function api(path, options = {}) {
    const response = await request(path, { method: 'POST', ...options });
    if (!response.ok) {
      const error = new Error(`${path} returned ${response.status}`);
      // A cap says in plain words what the visitor can do. Other bodies may repeat what Sarvam said.
      if (response.status === 429) error.limit = await response.json().then((body) => body.detail, () => '');
      throw error;
    }
    return response.json();
  }

  function endOnServer(callId) {
    // keepalive lets the request finish even if the tab is closing.
    api(`/api/calls/${encodeURIComponent(callId)}/end`, { keepalive: true })
      .catch((error) => console.warn('Could not end the call on the server:', error.message));
  }

  /* ---------- the demo page around us ---------- */

  // /demo/ frames this page and lights a product when the call uses it.
  const embedded = window.parent !== window;

  function tellDemo(event, detail = {}) {
    if (embedded) window.parent.postMessage({ source: 'haanji-caller', event, ...detail }, location.origin);
  }

  // /turn says nothing about Prism or a relayed owner message, so the call itself is read.
  async function reportProducts(current, data) {
    if (!embedded) return;
    let info = null;
    try {
      const token = localStorage.getItem('haanjiOwnerToken');
      const response = await request(`/api/calls/${encodeURIComponent(current.id)}`, {
        method: 'GET',
        headers: token ? { 'X-Owner-Token': token } : {},
      });
      if (response.ok) info = await response.json();
    } catch (error) {
      console.warn('Could not read the call:', error.message);
    }
    if (call !== current) return;

    const relayed = info?.transcript?.filter((line) => line.role === 'owner').length ?? 0;
    if (relayed > current.relayed) {
      current.relayed = relayed;
      tellDemo('owner_relayed'); // The owner's words were the reply, so the chat model was not used.
    } else if (data.caller_text) {
      tellDemo('reply');
    }
    if (data.caller_text && info?.live_risk) tellDemo('live_risk');
  }

  /* ---------- screen ---------- */

  const STATE_TEXT = {
    connecting: ['Ringing…', ''],
    speaking: ['Kavalis is speaking…', 'Hold the mic to reply'],
    clip: ['Sample caller is speaking…', 'Hold the mic to take over'],
    ready: ['Your turn', 'Hold to talk'],
    recording: ['Listening…', 'Release to send'],
    thinking: ['Kavalis is thinking…', 'One moment'],
    closing: ['Ending the call…', ''],
  };

  function setState(state, status, hint) {
    phone.dataset.state = state;
    if (call) call.state = state;
    const [defaultStatus = '', defaultHint = ''] = STATE_TEXT[state] || [];
    ui.status.textContent = status ?? defaultStatus;
    ui.hint.textContent = hint ?? defaultHint;
    ui.mic.disabled = !['speaking', 'clip', 'ready', 'recording'].includes(state);
  }

  function setLanguage(code) {
    if (!code || code === 'unknown') return;
    const prefix = String(code).split('-')[0].toLowerCase();
    ui.chip.textContent = LANGUAGES[prefix] || code;
    ui.chip.lang = LANGUAGES[prefix] ? prefix : '';
    ui.chip.hidden = false;
  }

  function addLine(who, text) {
    const line = document.createElement('li');
    line.className = `line line-${who}`;
    const name = document.createElement('small');
    name.textContent = who === 'agent' ? 'Kavalis' : 'You';
    const body = document.createElement('span');
    body.dir = 'auto';
    body.textContent = text;
    line.append(name, body);
    ui.transcript.append(line);
    ui.transcript.scrollTop = ui.transcript.scrollHeight;
    return line;
  }

  // The subtitles shrink when the status or the hint wraps. Keep the newest line in view.
  new ResizeObserver(() => { ui.transcript.scrollTop = ui.transcript.scrollHeight; }).observe(ui.transcript);

  function addThinkingLine() {
    const line = addLine('agent', '');
    const dots = line.querySelector('span');
    dots.className = 'dots';
    dots.append(...[0, 1, 2].map(() => document.createElement('i')));
    ui.transcript.scrollTop = ui.transcript.scrollHeight;
    return line;
  }

  function formatDuration(ms) {
    const seconds = Math.floor(ms / 1000);
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(Math.floor(seconds / 60))}:${pad(seconds % 60)}`;
  }

  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  /* ---------- sound ---------- */

  // The Indian ringback tone: two short 400 Hz bursts (modulated at 25 Hz), then a long gap.
  function startRingback() {
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    if (!AudioContextClass) return () => {};
    toneContext = toneContext || new AudioContextClass();
    toneContext.resume().catch(() => {});

    const tone = toneContext.createOscillator();
    const wobble = toneContext.createOscillator();
    const depth = toneContext.createGain();
    const level = toneContext.createGain();
    const gate = toneContext.createGain();
    tone.frequency.value = 400;
    wobble.frequency.value = 25;
    depth.gain.value = 0.05;
    level.gain.value = 0.07;
    gate.gain.value = 0;
    wobble.connect(depth).connect(level.gain);
    tone.connect(level).connect(gate).connect(toneContext.destination);

    const now = toneContext.currentTime;
    for (let cycle = 0; cycle < 10; cycle += 1) {
      const start = now + cycle * 3;
      [[0, 0.4], [0.6, 1.0]].forEach(([on, off]) => {
        gate.gain.setValueAtTime(1, start + on);
        gate.gain.setValueAtTime(0, start + off);
      });
    }
    tone.start();
    wobble.start();

    return () => {
      tone.stop();
      wobble.stop();
      gate.disconnect();
    };
  }

  // Mobile browsers allow later playback only for an element first played inside a tap.
  function unlockPlayer() {
    player.src = `data:audio/wav;base64,${makeWav(0.05, () => 0)}`;
    player.play().catch(() => {});
  }

  // The server's word for it, else what the first bytes say. Voices differ in what they return.
  function audioType(base64, declared) {
    if (declared) return declared;
    const head = atob(base64.slice(0, 8));
    const mp3Frame = head.charCodeAt(0) === 0xff && (head.charCodeAt(1) & 0xe0) === 0xe0;
    if (head.startsWith('ID3') || mp3Frame) return 'audio/mpeg';
    return head.startsWith('OggS') ? 'audio/ogg' : 'audio/wav';
  }

  /** Plays base64 audio. Resolves when it ends, fails, or is stopped. */
  function playReply(current, base64, mime, silentMs) {
    if (base64) return playSource(current, `data:${audioType(base64, mime)};base64,${base64}`);
    return pauseFor(current, silentMs);
  }

  /** The time a line with no sound stays up. It stops like playback does. */
  function pauseFor(current, ms = 1500) {
    stopPlayback(current);

    return new Promise((resolve) => {
      const timer = setTimeout(finish, ms);
      function finish() {
        clearTimeout(timer);
        current.finishPlayback = null;
        resolve();
      }
      current.finishPlayback = finish;
    });
  }

  function playSource(current, source) {
    stopPlayback(current);

    return new Promise((resolve) => {
      let fallback = setTimeout(finish, 60000);
      function finish() {
        clearTimeout(fallback);
        player.onended = player.onerror = player.onloadedmetadata = null;
        current.finishPlayback = null;
        resolve();
      }
      current.finishPlayback = finish;
      player.onended = finish;
      player.onerror = finish;
      player.onloadedmetadata = () => {
        if (!Number.isFinite(player.duration)) return;
        clearTimeout(fallback);
        fallback = setTimeout(finish, player.duration * 1000 + 2000);
      };
      player.src = source;
      player.play().catch((error) => {
        console.warn('Could not play the audio:', error.message);
        clearTimeout(fallback);
        fallback = setTimeout(finish, 3000); // Leave time to read the subtitle.
      });
    });
  }

  function stopPlayback(current) {
    player.pause();
    current.finishPlayback?.();
  }

  /* ---------- call flow ---------- */

  async function startCall(scenarioId) {
    if (call) return;
    const current = { startedAt: Date.now(), state: 'connecting', relayed: 0 };
    if (scenarioId) current.sample = { id: scenarioId, next: 1, failures: 0, ...SCENARIOS[scenarioId] };
    call = current;
    delete ui.mic.dataset.pressAt;
    tellDemo('call-start');

    ui.transcript.replaceChildren();
    ui.chip.hidden = true;
    ui.startNotice.textContent = '';
    ui.timer.textContent = '00:00';
    ui.startScreen.hidden = true;
    ui.callScreen.hidden = false;
    setState('connecting');
    ui.hangup.focus({ preventScroll: true });

    unlockPlayer();
    current.stopRingback = startRingback();
    // Ask now, so that no permission prompt interrupts the first hold. A sample needs no mic.
    if (!current.sample) openMic(current);

    try {
      const [data] = await Promise.all([api('/api/calls'), wait(MIN_RING_MS)]);
      if (call !== current) {
        endOnServer(data.call_id); // Hung up while it was still ringing.
        return;
      }
      current.id = data.call_id;
      current.stopRingback();
      current.startedAt = Date.now();
      current.clock = setInterval(() => {
        ui.timer.textContent = formatDuration(Date.now() - current.startedAt);
      }, 500);
      await speak(current, data);
    } catch (error) {
      console.warn('Could not start the call:', error.message);
      if (call === current) endCall(error.limit || 'Could not reach Kavalis. Please try again.');
    }
  }

  /** Shows and plays one agent reply, then hands the turn back or ends the call. */
  async function speak(current, reply) {
    setLanguage(reply.language);
    if (reply.reply_text) addLine('agent', reply.reply_text);

    if (reply.done) setState('closing', 'Kavalis is speaking…');
    else setState('speaking');

    // In mock mode the demo presses the mic at this time, to keep both phones in step.
    if (reply.pressAt) ui.mic.dataset.pressAt = reply.pressAt;
    else delete ui.mic.dataset.pressAt;

    // A mock line is silent, but stands for a spoken one.
    if (reply.reply_audio_b64 || reply.silentMs) tellDemo('playback');
    await playReply(current, reply.reply_audio_b64, reply.reply_audio_mime, reply.silentMs);
    if (call !== current) return;

    if (reply.done) {
      setState('closing');
      await wait(900);
      if (call === current) endCall();
    } else if (current.state === 'speaking') {
      // A caller who started talking over the reply keeps their recording state.
      setState('ready');
      if (reply.ownerLine) await speakOwnerLine(current, reply.ownerLine);
      else await playSample(current);
    }
  }

  /** Mock mode only: the real server sends an owner message as the reply to the next turn. */
  async function speakOwnerLine(current, line) {
    await mockUntil(line.at);
    if (call !== current || current.state !== 'ready') return;
    tellDemo('owner_relayed');
    await speak(current, line);
  }

  /* ---------- sample callers ---------- */

  /** Plays the sample's next line aloud, then sends the same recording as the caller's turn. */
  async function playSample(current) {
    const sample = current.sample;
    if (!sample) return;
    // False once the call ends, the person takes over, or a newer turn has moved on.
    const stillOn = (state) => call === current && current.sample === sample && current.state === state;

    if (sample.next > sample.clips) {
      current.sample = null;
      setState('ready', 'Your turn', 'Sample finished · hang up to get the verdict');
      return;
    }
    setState('ready', 'Your turn', sample.hint);
    await wait(sample.next === 1 ? 600 : sample.gap);
    if (!stillOn('ready')) return;

    let clip;
    try {
      const response = await fetch(`/caller/clips/${sample.id}-${sample.next}.wav`);
      if (!response.ok) throw new Error(`clip returned ${response.status}`);
      clip = await response.blob();
    } catch (error) {
      console.warn('Could not load the sample:', error.message);
      if (stillOn('ready')) setState('ready', 'Connection problem', 'Hang up and try the sample again');
      return;
    }
    if (!stillOn('ready')) return;

    setState('clip');
    const url = URL.createObjectURL(clip);
    await playSource(current, url);
    URL.revokeObjectURL(url);
    if (!stillOn('clip')) return;

    setState('thinking');
    await sendTurn(current, clip);
  }

  function endCall(notice = '') {
    const current = call;
    if (!current) return;
    call = null;

    clearInterval(current.clock);
    current.stopRingback?.();
    stopPlayback(current);
    current.abort?.abort();
    stopRecording(current, { send: false });
    current.stream?.getTracks().forEach((track) => track.stop());
    if (current.id) endOnServer(current.id);
    tellDemo('call-end');

    phone.dataset.state = 'idle';
    ui.callScreen.hidden = true;
    ui.startScreen.hidden = false;
    ui.startNotice.textContent = notice
      || (current.id ? `Call ended · ${formatDuration(Date.now() - current.startedAt)}` : 'Call cancelled');
    ui.callLabel.textContent = 'Call again';
    ui.callButton.focus({ preventScroll: true });
  }

  /* ---------- microphone ---------- */

  function openMic(current) {
    if (current.stream || current.micRequest) return;
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      current.micError = 'This browser cannot record here. Use HTTPS or localhost.';
      return;
    }
    current.micRequest = navigator.mediaDevices
      .getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } })
      .then((stream) => {
        if (call !== current) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        current.stream = stream;
        current.micError = null;
      })
      .catch((error) => {
        console.warn('Microphone unavailable:', error.name);
        current.micError = 'Allow microphone access, then hold to talk';
      })
      .finally(() => { current.micRequest = null; });
  }

  function startHold() {
    const current = call;
    if (!current || !['speaking', 'clip', 'ready'].includes(current.state)) return;
    current.sample = null; // Pressing the mic takes over from a sample caller.

    if (!current.stream && !MOCK) {
      stopPlayback(current);
      if (current.state !== 'ready') setState('ready');
      openMic(current);
      ui.hint.textContent = current.micError || 'Allow the mic, then hold again';
      return;
    }

    stopPlayback(current); // Talking over the agent interrupts it.
    const recording = { startedAt: Date.now(), chunks: [], recorder: null };

    if (current.stream) {
      const mimeType = ['audio/webm;codecs=opus', 'audio/webm']
        .find((type) => MediaRecorder.isTypeSupported(type));
      try {
        recording.recorder = new MediaRecorder(current.stream, mimeType ? { mimeType } : {});
        recording.recorder.ondataavailable = (event) => {
          if (event.data.size) recording.chunks.push(event.data);
        };
        recording.recorder.start();
      } catch (error) {
        console.warn('Could not record:', error.message);
        ui.hint.textContent = 'Could not record. Please try again.';
        return;
      }
    }

    recording.limit = setTimeout(() => stopRecording(current, { send: true }), MAX_HOLD_MS);
    current.recording = recording;
    setState('recording');
  }

  function stopRecording(current, { send }) {
    const recording = current.recording;
    if (!recording) return;
    current.recording = null;
    clearTimeout(recording.limit);

    const tooShort = Date.now() - recording.startedAt < MIN_HOLD_MS;
    const { recorder, chunks } = recording;

    if (!send) {
      if (recorder && recorder.state !== 'inactive') recorder.stop();
      if (call === current) setState('ready');
      return;
    }

    setState('thinking');
    const deliver = () => {
      if (call !== current) return;
      const type = recorder?.mimeType || 'audio/webm';
      // With ?mock=1 and no microphone, an empty placeholder keeps the flow testable.
      const blob = new Blob(chunks, { type });
      if (tooShort || (!blob.size && !MOCK)) {
        setState('ready', 'Your turn', 'Hold the button while you speak');
        return;
      }
      sendTurn(current, blob);
    };

    if (recorder && recorder.state !== 'inactive') {
      recorder.onstop = deliver;
      recorder.stop();
    } else {
      deliver();
    }
  }

  async function sendTurn(current, blob) {
    const form = new FormData();
    const extension = ['mp4', 'wav'].find((type) => blob.type.includes(type)) || 'webm';
    form.append('audio', blob, `turn.${extension}`);

    const thinking = addThinkingLine();
    current.abort = new AbortController();
    tellDemo('upload');
    const sentAt = performance.now();
    try {
      const data = await api(`/api/calls/${encodeURIComponent(current.id)}/turn`, {
        body: form,
        signal: current.abort.signal,
      });
      if (call !== current) return;
      tellDemo('turn', { ms: Math.round(performance.now() - sentAt), simulated: MOCK });
      thinking.remove();
      if (data.caller_text) addLine('caller', data.caller_text);
      if (data.replyAt) { // Mock mode: the reply follows the caller's words, as on the dashboard.
        const pause = addThinkingLine();
        await mockUntil(data.replyAt);
        pause.remove();
        if (call !== current) return;
      }
      // Not awaited: the reply must not wait for the product rail.
      reportProducts(current, data).catch((error) => console.warn('Could not update the product rail:', error.message));
      if (current.sample) {
        current.sample.next += 1;
        current.sample.failures = 0;
      }
      await speak(current, data);
    } catch (error) {
      if (call !== current) return;
      thinking.remove();
      console.warn('Turn failed:', error.message);
      setState('ready', 'Connection problem', 'Hold to say that again');
      if (!current.sample) return;
      // A failed turn is not saved, so the same line is safe to send once more.
      current.sample.failures += 1;
      if (current.sample.failures < 2) await playSample(current);
      else setState('ready', 'Connection problem', 'Hang up and try the sample again');
    }
  }

  /* ---------- input ---------- */

  ui.callButton.addEventListener('click', () => startCall());
  ui.samples.hidden = MOCK; // The mock story ignores the audio it is sent.
  for (const button of ui.samples.querySelectorAll('[data-scenario]')) {
    button.addEventListener('click', () => {
      unlockPlayer();
      startCall(button.dataset.scenario).catch((error) => console.warn('Could not start the sample:', error.message));
    });
  }
  ui.hangup.addEventListener('click', () => endCall());

  const release = (send) => () => {
    if (call) stopRecording(call, { send });
  };

  ui.mic.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    try { ui.mic.setPointerCapture(event.pointerId); } catch { /* The pointer is already gone. */ }
    startHold();
  });
  ui.mic.addEventListener('pointerup', release(true));
  ui.mic.addEventListener('pointercancel', release(false));
  ui.mic.addEventListener('lostpointercapture', release(true));
  ui.mic.addEventListener('contextmenu', (event) => event.preventDefault());

  // Keyboard: hold Space or Enter on the focused mic button.
  const isHoldKey = (event) => event.key === ' ' || event.key === 'Enter';
  ui.mic.addEventListener('keydown', (event) => {
    if (!isHoldKey(event)) return;
    event.preventDefault();
    if (!event.repeat) startHold();
  });
  ui.mic.addEventListener('keyup', (event) => {
    if (!isHoldKey(event)) return;
    event.preventDefault();
    release(true)();
  });
  ui.mic.addEventListener('blur', release(false));

  window.addEventListener('pagehide', () => endCall());

  /* ---------- mock mode (?mock=1) ---------- */

  // One story, shared with the dashboard's mock so /demo/?mock=1 plays in step.
  // Every time is in ms after the page loaded (after the call was placed, when calling again).
  const MOCK_GREETING = { at: 2500, pressAt: 6000, reply_text: 'Haan ji, main assistant bol rahi hoon. Kaun bol raha hai?' };
  const MOCK_TURNS = [
    {
      at: 8000, replyAt: 9500, pressAt: 16000, scam: 0.35, reason: 'unverified courier claim',
      caller_text: 'Hello andi, nenu BlueDart courier nunchi Ramesh. Mee parcel customs lo aagipoyindi.',
      reply_text: 'Namaskaram andi. Parcel evari peru meeda undi? Tracking number cheppandi.',
    },
    {
      at: 18000, replyAt: 20000, scam: 0.92, reason: 'asked for OTP',
      caller_text: 'Release cheyyadaniki mee phone ki OTP vachindi, adi cheppandi sir.',
      reply_text: 'Kshaminchandi, OTP evariki cheppamu. Mee office landline number ivvandi.',
      // The owner's message is spoken without waiting for the caller.
      ownerLine: { at: 27000, pressAt: 33000, reply_text: 'Maaku aasakti ledu, dayachesi malli call cheyakandi.' },
    },
    {
      at: 35000, replyAt: 37000, scam: 0.97, reason: 'threatens or rushes', done: true,
      caller_text: 'Sir, lekapothe parcel police ki velthundi!',
      reply_text: 'Sare andi, mee message owner ki cheptanu. Namaskaram.',
    },
  ];

  let mockCalls = 0;
  let mockZero = 0;
  let mockTurn = 0;

  const mockUntil = (at) => wait(Math.max(300, mockZero + at - performance.now()));

  function mockReply(step) {
    return {
      ...step,
      language: 'te-IN',
      done: Boolean(step.done),
      // Captions only: no sound stands in for the voice. Long enough to read the line.
      silentMs: Math.min(4000, Math.max(1500, step.reply_text.length * 45)),
      pressAt: step.pressAt && mockZero + step.pressAt,
      ownerLine: step.ownerLine && mockReply(step.ownerLine),
    };
  }

  async function mockFetch(path, { method, body, signal } = {}) {
    let data;
    if (path === '/api/calls') {
      mockZero = mockCalls ? performance.now() : 0;
      mockCalls += 1;
      mockTurn = 0;
      await mockUntil(MOCK_GREETING.at);
      data = { call_id: `mock-${mockCalls}`, ...mockReply(MOCK_GREETING) };
    } else if (path.endsWith('/turn')) {
      const audio = body.get('audio');
      console.info(`[mock] received audio: ${audio.type || 'unknown type'}, ${audio.size} bytes`);
      const step = MOCK_TURNS[Math.min(mockTurn, MOCK_TURNS.length - 1)];
      mockTurn += 1;
      await mockUntil(step.at);
      data = mockReply(step);
    } else if (method === 'GET') {
      const step = MOCK_TURNS[Math.min(mockTurn, MOCK_TURNS.length) - 1];
      data = { transcript: [], live_risk: step ? { scam: step.scam, reason: step.reason } : null };
    } else {
      data = { ended: true };
    }
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

    return new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } });
  }

  /** Builds a mono 16-bit wav from a sample function and returns it as base64. */
  function makeWav(seconds, sampleAt, rate = 8000) {
    const samples = Math.floor(seconds * rate);
    const view = new DataView(new ArrayBuffer(44 + samples * 2));
    const text = (offset, value) => {
      for (let i = 0; i < value.length; i += 1) view.setUint8(offset + i, value.charCodeAt(i));
    };
    text(0, 'RIFF');
    view.setUint32(4, 36 + samples * 2, true);
    text(8, 'WAVE');
    text(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // mono
    view.setUint32(24, rate, true);
    view.setUint32(28, rate * 2, true);
    view.setUint16(32, 2, true);
    view.setUint16(34, 16, true);
    text(36, 'data');
    view.setUint32(40, samples * 2, true);
    for (let i = 0; i < samples; i += 1) view.setInt16(44 + i * 2, sampleAt(i / rate) * 32767, true);

    const bytes = new Uint8Array(view.buffer);
    let binary = '';
    for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
    return btoa(binary);
  }
})();
