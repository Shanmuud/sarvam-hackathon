/* Side-by-side demo: loads the two real pages in frames, sizes them, lights the Sarvam products the
   call uses, compares voices, and in mock mode plays the caller. */
(() => {
  'use strict';

  const PHONE = { width: 390, height: 844 };
  const STACKED_HEIGHT = 760;
  const MIN_SCALE = 0.85; // Any smaller and the text inside the phones is hard to read.
  const HOLD_MS = 1600; // How long the mock caller holds the mic.

  const $ = (id) => document.getElementById(id);
  const callerFrame = $('callerFrame');
  const ownerFrame = $('ownerFrame');
  const mockSwitch = $('mockSwitch');
  const note = $('note');
  const wide = matchMedia('(min-width: 900px) and (min-height: 620px)');
  const column = matchMedia('(min-width: 1200px) and (min-height: 620px)'); // The rail has its own column.
  const roomy = matchMedia('(min-width: 1200px) and (min-height: 768px)'); // Room to open the voices unasked.

  let mock = new URLSearchParams(location.search).get('mock') === '1';
  let run = 0; // Goes up on every restart or takeover, which stops the older mock caller.

  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const say = (text) => { note.textContent = text; };

  /* ---------- size ---------- */

  // Each frame has a phone's width. In a short window it gets a shorter viewport, not smaller text.
  function fit() {
    for (const device of document.querySelectorAll('.device')) {
      const slot = device.parentElement;
      const bezel = device.clientLeft; // The border width set in demo.css.
      let width = PHONE.width;
      let height = PHONE.height;
      let scale = 1;
      if (wide.matches) {
        const room = slot.clientHeight - 2 * bezel;
        scale = Math.min((slot.clientWidth - 2 * bezel) / width, Math.max(MIN_SCALE, room / height));
        height = Math.min(height, Math.floor(room / scale));
      } else {
        width = Math.min(width, slot.clientWidth - 2 * bezel);
        height = STACKED_HEIGHT;
      }
      device.style.setProperty('--w', width);
      device.style.setProperty('--h', height);
      device.style.setProperty('--scale', scale);
      device.style.left = wide.matches
        ? `${Math.max(0, (slot.clientWidth - width * scale - 2 * bezel) / 2)}px`
        : '';
    }
  }

  /* ---------- product rail ---------- */

  // What the caller page reports, and the product that event proves was used. Replies are Bulbul, v3 or
  // v4 Flash by KAVALIS_LIVE_VOICE. The latest model is credited only when audio it made plays: see below.
  const PRODUCT_FOR = {
    upload: 'saaras', reply: 'llm', playback: 'bulbul', live_risk: 'prism', owner_relayed: 'translate',
  };

  function setPill(pill, lit) {
    pill.dataset.lit = String(lit);
    pill.querySelector('.used').textContent = lit ? '✓ used' : '';
  }

  // Said by a screen reader. The rail itself changes too quietly to be announced.
  const announce = (text) => { $('announce').textContent = text; };

  function lightPill(product) {
    const pill = document.querySelector(`[data-product="${product}"]`);
    if (pill.dataset.lit === 'true') return;
    setPill(pill, true);
    const used = [...document.querySelectorAll('[data-lit="true"] strong')].map((name) => name.textContent);
    announce(`Used in this call: ${used.join(', ')}`);
  }

  function resetRail() {
    for (const pill of document.querySelectorAll('[data-product]')) setPill(pill, false);
    $('latency').textContent = 'Last turn: –';
    announce('');
  }

  window.addEventListener('message', (event) => {
    if (event.origin !== location.origin || event.source !== callerFrame.contentWindow) return;
    const { source, event: name, ms, simulated } = event.data || {};
    if (source !== 'haanji-caller') return;

    if (name === 'call-start') resetRail();
    else if (name === 'turn') {
      $('latency').textContent = `Last turn: ${Number(ms).toLocaleString('en-IN')} ms${simulated ? ' (simulated)' : ''}`;
      announce($('latency').textContent);
    } else if (PRODUCT_FOR[name]) {
      lightPill(PRODUCT_FOR[name]);
    }
  });

  /* ---------- compare voices ---------- */

  const compare = $('compare');
  const sides = { a: $('playA'), b: $('playB') };
  const VOICES = { a: 'Bulbul v4 Flash', b: "Sarvam's latest TTS model" }; // Until a sample has timings.
  const samples = {}; // Fetched once each: the server may have to make the audio.
  const voice = new Audio();
  let chosen = 'hinglish';

  function revealCompare() {
    if (!compare.hidden) return;
    compare.open = roomy.matches;
    compare.hidden = false;
  }

  // The panel appears once the server has answered, and stays away when there is nothing to compare.
  async function showSample(id) {
    chosen = id;
    for (const chip of compare.querySelectorAll('[data-sample]')) {
      chip.setAttribute('aria-pressed', String(chip.dataset.sample === id));
    }
    voice.pause();
    $('sampleText').textContent = '';
    for (const [key, button] of Object.entries(sides)) {
      button.disabled = true;
      button.textContent = `▶ ${VOICES[key]}`;
    }
    $('compareStatus').textContent = 'Making both voices…';

    try {
      if (!samples[id]) {
        const response = await fetch(`/api/demo/tts-compare?sample=${id}`);
        // 404: no such endpoint. 503: the server has no latest model to compare against.
        if (response.status === 404 || response.status === 503) {
          compare.hidden = true;
          return;
        }
        if (!response.ok) throw new Error(`tts-compare returned ${response.status}`);
        samples[id] = await response.json();
      }
    } catch (error) {
      console.warn('Could not load the voice sample:', error.message);
      if (chosen === id && !mock) {
        $('compareStatus').textContent = 'Could not load this sample. Choose it again to retry.';
        revealCompare();
      }
      return;
    }
    if (chosen !== id || mock) return;

    const data = samples[id];
    $('sampleText').textContent = data.sample_text;
    for (const [key, button] of Object.entries(sides)) {
      button.textContent = `▶ ${data[key].label} · ${data[key].ms} ms`;
      button.disabled = false;
    }
    $('compareStatus').textContent = '';
    revealCompare();
  }

  for (const chip of compare.querySelectorAll('[data-sample]')) {
    chip.addEventListener('click', () => showSample(chip.dataset.sample));
  }
  for (const [key, button] of Object.entries(sides)) {
    button.addEventListener('click', () => {
      const clip = samples[chosen][key];
      voice.src = `data:${clip.mime};base64,${clip.audio_b64}`;
      voice.play().then(() => {
        if (key === 'b') lightPill('tts');
      }).catch((error) => {
        if (error.name === 'AbortError') return; // The other voice was chosen while this one loaded.
        console.warn('Could not play the voice sample:', error.message);
        $('compareStatus').textContent = 'This browser could not play the sample.';
      });
    });
  }

  // Between the two layouts that stack or give the rail a column, the voices float over the phones.
  const floating = () => wide.matches && !column.matches;
  const dismiss = () => { if (floating()) compare.open = false; };

  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Escape' || !compare.open || !floating()) return;
    if (compare.contains(document.activeElement)) compare.querySelector('summary').focus();
    dismiss();
  });
  document.addEventListener('pointerdown', (event) => {
    if (!compare.contains(event.target)) dismiss();
  });
  // A press inside a phone never reaches this document, but it does take the window's focus.
  window.addEventListener('blur', dismiss);
  for (const query of [column, roomy]) {
    query.addEventListener('change', () => { compare.open = roomy.matches; });
  }

  // The parent briefing plays on the owner's dashboard, in its .briefing box. It is the latest model
  // only where the server has one, which a loaded comparison shows.
  function creditBriefing(event) {
    if (mock || !Object.keys(samples).length) return;
    if (event.target.closest('.briefing')) lightPill('tts');
  }

  /* ---------- the mock caller ---------- */

  // Presses the caller page's own buttons, so the recording shows the real UI.
  async function playCaller(mine) {
    const view = callerFrame.contentWindow;
    const page = view.document;
    const phone = page.querySelector('.phone');
    const callButton = page.getElementById('callButton');
    const mic = page.getElementById('micButton');
    if (!phone || !callButton || !mic) return;

    const press = (type) => mic.dispatchEvent(
      new view.PointerEvent(type, { bubbles: true, button: 0, pointerId: 1 }),
    );
    let holding = false;

    // The caller page focuses its own buttons, which would pull the keyboard off the demo's controls.
    const focusers = [callButton, page.getElementById('hangupButton')].filter(Boolean);
    for (const button of focusers) button.focus = () => {};

    const takeOver = (event) => {
      if (!event.isTrusted) return;
      for (const button of focusers) delete button.focus;
      if (mine !== run) return;
      run += 1;
      // A press on the mic ends its own recording. Anything else must release the mock's hold.
      const onMic = mic.contains(event.target)
        && (event.type === 'pointerdown' ? event.button === 0 : event.key === ' ' || event.key === 'Enter');
      if (holding && !onMic) press('pointercancel');
      say('You are the caller now. Press Restart to replay the mock call.');
    };
    page.addEventListener('pointerdown', takeOver, true);
    page.addEventListener('keydown', takeOver, true);

    // Mock turns need no audio. A request that never settles means no permission prompt
    // in the middle of a recording, and nothing in the console.
    if (view.navigator.mediaDevices) {
      view.navigator.mediaDevices.getUserMedia = () => new Promise(() => {});
    }

    await wait(600);
    if (mine !== run) return;
    callButton.click();

    while (mine === run && phone.dataset.state !== 'idle') {
      // The caller page says when its script next speaks, so both phones keep the same time.
      if (phone.dataset.state === 'ready' && view.performance.now() >= Number(mic.dataset.pressAt)) {
        press('pointerdown');
        holding = true;
        await wait(HOLD_MS);
        if (mine !== run) return;
        holding = false;
        press('pointerup');
      }
      await wait(100);
    }
    if (mine === run) say('Mock call finished. Press Restart to play it again.');
  }

  /* ---------- load ---------- */

  function load() {
    run += 1;
    const mine = run;

    mockSwitch.setAttribute('aria-checked', String(mock));
    $('mockState').textContent = mock ? 'On' : 'Off';
    say(mock
      ? 'Mock mode: both phones play the same scripted call. No backend, no credits.'
      : 'Live mode: press Call or a sample caller on the caller phone. This uses Sarvam credits.');
    resetRail();
    voice.pause();
    if (mock) compare.hidden = true;
    else showSample(chosen).catch((error) => console.warn('Could not show the voice sample:', error.message));

    callerFrame.onload = () => {
      // Frames start on about:blank, which has no call button to press.
      if (mock && mine === run && callerFrame.contentWindow.location.pathname.startsWith('/caller')) {
        playCaller(mine);
      }
    };

    // Media events do not bubble, so this listens on the way down.
    ownerFrame.onload = () => ownerFrame.contentDocument.addEventListener('playing', creditBriefing, true);

    for (const frame of [callerFrame, ownerFrame]) {
      // replace() keeps frame reloads out of the browser's Back history.
      frame.contentWindow.location.replace(`${frame.dataset.src}${mock ? '?mock=1' : ''}`);
    }
  }

  mockSwitch.addEventListener('click', () => {
    mock = !mock;
    const url = new URL(location.href);
    if (mock) url.searchParams.set('mock', '1');
    else url.searchParams.delete('mock');
    history.replaceState(null, '', url);
    load();
  });
  $('restart').addEventListener('click', load);
  // Also when the rail under the phones grows or shrinks, not only when the window does.
  const resized = new ResizeObserver(fit);
  for (const slot of document.querySelectorAll('.slot')) resized.observe(slot);

  fit();
  load();
})();
