/* Haan Ji caller page. States: idle → connecting → speaking ⇄ ready → recording → thinking → … → idle. */
(() => {
  'use strict';

  const MOCK = new URLSearchParams(location.search).get('mock') === '1';
  const MIN_HOLD_MS = 300;
  const MAX_HOLD_MS = 29000; // Saaras real-time STT accepts up to 30 s of audio.
  const MIN_RING_MS = 1600;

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
    if (!response.ok) throw new Error(`${path} returned ${response.status}`);
    return response.json();
  }

  function endOnServer(callId) {
    // keepalive lets the request finish even if the tab is closing.
    api(`/api/calls/${encodeURIComponent(callId)}/end`, { keepalive: true })
      .catch((error) => console.warn('Could not end the call on the server:', error.message));
  }

  /* ---------- screen ---------- */

  const STATE_TEXT = {
    connecting: ['Ringing…', ''],
    speaking: ['Haan Ji is speaking…', 'Hold the mic to reply'],
    ready: ['Your turn', 'Hold to talk'],
    recording: ['Listening…', 'Release to send'],
    thinking: ['Haan Ji is thinking…', 'One moment'],
    closing: ['Ending the call…', ''],
  };

  function setState(state, status, hint) {
    phone.dataset.state = state;
    if (call) call.state = state;
    const [defaultStatus = '', defaultHint = ''] = STATE_TEXT[state] || [];
    ui.status.textContent = status ?? defaultStatus;
    ui.hint.textContent = hint ?? defaultHint;
    ui.mic.disabled = !['speaking', 'ready', 'recording'].includes(state);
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
    name.textContent = who === 'agent' ? 'Haan Ji' : 'You';
    const body = document.createElement('span');
    body.dir = 'auto';
    body.textContent = text;
    line.append(name, body);
    ui.transcript.append(line);
    ui.transcript.scrollTop = ui.transcript.scrollHeight;
    return line;
  }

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

  /** Plays a base64 wav. Resolves when it ends, fails, or is stopped. */
  function playReply(current, base64) {
    stopPlayback(current);
    if (!base64) return wait(1500);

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
      player.src = `data:audio/wav;base64,${base64}`;
      player.play().catch((error) => {
        console.warn('Could not play the reply:', error.message);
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

  async function startCall() {
    if (call) return;
    const current = { startedAt: Date.now(), state: 'connecting' };
    call = current;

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
    openMic(current); // Ask now, so that no permission prompt interrupts the first hold.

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
      if (call === current) endCall('Could not reach Haan Ji. Please try again.');
    }
  }

  /** Shows and plays one agent reply, then hands the turn back or ends the call. */
  async function speak(current, reply) {
    setLanguage(reply.language);
    if (reply.reply_text) addLine('agent', reply.reply_text);

    if (reply.done) setState('closing', 'Haan Ji is speaking…');
    else setState('speaking');

    await playReply(current, reply.reply_audio_b64);
    if (call !== current) return;

    if (reply.done) {
      setState('closing');
      await wait(900);
      if (call === current) endCall();
    } else if (current.state === 'speaking') {
      // A caller who started talking over the reply keeps their recording state.
      setState('ready');
    }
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
    if (!current || !['speaking', 'ready'].includes(current.state)) return;

    if (!current.stream && !MOCK) {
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
    form.append('audio', blob, blob.type.includes('mp4') ? 'turn.mp4' : 'turn.webm');

    const thinking = addThinkingLine();
    current.abort = new AbortController();
    try {
      const data = await api(`/api/calls/${encodeURIComponent(current.id)}/turn`, {
        body: form,
        signal: current.abort.signal,
      });
      if (call !== current) return;
      thinking.remove();
      if (data.caller_text) addLine('caller', data.caller_text);
      await speak(current, data);
    } catch (error) {
      if (call !== current) return;
      thinking.remove();
      console.warn('Turn failed:', error.message);
      setState('ready', 'Connection problem', 'Hold to say that again');
    }
  }

  /* ---------- input ---------- */

  ui.callButton.addEventListener('click', startCall);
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

  const MOCK_GREETING = {
    reply_text: 'नमस्ते! मैं हाँ जी, AI असिस्टेंट। अभी फ़ोन नहीं उठ पाया। बताइए, क्या काम था?',
    language: 'hi-IN',
  };

  const MOCK_TURNS = [
    {
      caller_text: 'హలో, నేను బ్యాంక్ నుంచి మాట్లాడుతున్నాను. మీ KYC ఈరోజే ఆగిపోతుంది.',
      reply_text: 'సరే అండి. మీరు ఏ బ్యాంక్, ఏ బ్రాంచ్ నుంచి మాట్లాడుతున్నారో చెప్పగలరా?',
      language: 'te-IN',
      done: false,
    },
    {
      caller_text: 'टाइम नहीं है। अभी फ़ोन पर जो OTP आया है, वो जल्दी बताइए।',
      reply_text: 'OTP नहीं बताया जाएगा। बैंक फ़ोन पर कभी OTP नहीं माँगता। यह कॉल संदिग्ध दर्ज कर ली गई है। नमस्ते।',
      language: 'hi-IN',
      done: true,
    },
  ];

  let mockTurn = 0;

  async function mockFetch(path, { body, signal } = {}) {
    await wait(path.endsWith('/end') ? 100 : 1100);
    if (signal?.aborted) throw new DOMException('Aborted', 'AbortError');

    let data;
    if (path === '/api/calls') {
      mockTurn = 0;
      data = { call_id: `mock-${Date.now()}`, ...MOCK_GREETING };
    } else if (path.endsWith('/turn')) {
      const audio = body.get('audio');
      console.info(`[mock] received audio: ${audio.type || 'unknown type'}, ${audio.size} bytes`);
      data = { ...MOCK_TURNS[Math.min(mockTurn, MOCK_TURNS.length - 1)] };
      mockTurn += 1;
    } else {
      data = { ended: true };
    }
    if (data.reply_text) data.reply_audio_b64 = mockVoice(data.reply_text);

    return new Response(JSON.stringify(data), { headers: { 'Content-Type': 'application/json' } });
  }

  // A soft murmur, one blip per few characters, standing in for the agent's voice.
  function mockVoice(text) {
    const seconds = Math.min(4, Math.max(1.5, text.length * 0.045));
    return makeWav(seconds, (t) => {
      const syllable = Math.floor(t * 6);
      const pitch = 170 + ((syllable * 37) % 5) * 22;
      const envelope = Math.sin(Math.PI * ((t * 6) % 1)) ** 2;
      return 0.07 * envelope * (Math.sin(2 * Math.PI * pitch * t) + 0.4 * Math.sin(4 * Math.PI * pitch * t));
    });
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
