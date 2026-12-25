/* Side-by-side demo: loads the two real pages in frames, sizes them, and in mock mode plays the caller. */
(() => {
  'use strict';

  const PHONE = { width: 390, height: 844 };
  const STACKED_HEIGHT = 760;
  const MIN_SCALE = 0.85; // Any smaller and the text inside the phones is hard to read.
  const READ_MS = 1800; // Time to read a reply before the mock caller answers.
  const HOLD_MS = 1600; // How long the mock caller holds the mic.

  const $ = (id) => document.getElementById(id);
  const callerFrame = $('callerFrame');
  const ownerFrame = $('ownerFrame');
  const mockSwitch = $('mockSwitch');
  const note = $('note');
  const wide = matchMedia('(min-width: 900px) and (min-height: 620px)');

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
      if (phone.dataset.state === 'ready') {
        await wait(READ_MS);
        if (mine !== run) return;
        press('pointerdown');
        holding = true;
        await wait(HOLD_MS);
        if (mine !== run) return;
        holding = false;
        press('pointerup');
      }
      await wait(200);
    }
    if (mine === run) say('Mock call finished. Press Restart to play it again.');
  }

  /* ---------- load ---------- */

  function load() {
    run += 1;
    const mine = run;

    mockSwitch.setAttribute('aria-checked', String(mock));
    $('mockState').textContent = mock ? 'On' : 'Off';
    $('sampleTag').hidden = !mock;
    say(mock
      ? 'Mock mode: each phone plays its own sample call. No backend, no credits.'
      : 'Live mode: press Call on the caller phone. This uses Sarvam credits.');

    callerFrame.onload = () => {
      // Frames start on about:blank, which has no call button to press.
      if (mock && mine === run && callerFrame.contentWindow.location.pathname.startsWith('/caller')) {
        playCaller(mine);
      }
    };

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
  window.addEventListener('resize', fit);

  fit();
  load();
})();
