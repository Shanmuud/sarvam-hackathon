'use strict';

// ?mock=1: a scripted demo that needs no server and no key. It answers like the server does.
// The story and its timing match the caller page's mock, so /demo/?mock=1 plays in step.
function createMock() {
  const start = Date.now();
  const ago = (minutes) => new Date(start - minutes * 60000).toISOString();
  const at = (seconds) => new Date(start + seconds * 1000).toISOString();
  const elapsed = () => (Date.now() - start) / 1000;
  const agent = (text) => ({ role: 'agent', text });
  const caller = (text) => ({ role: 'caller', text });

  // Seconds from page load.
  const CHIP_AT = 23; // If no reply has been sent by now, the demo presses one itself.
  const RELAY_AT = 27; // Kavalis speaks the owner's reply.
  const ENDS_AT = 37;
  const SUMMARY_AT = 39;
  const beats = [
    { t: 2.5, role: 'agent', text: 'Haan ji, main assistant bol rahi hoon. Kaun bol raha hai?' },
    {
      t: 8, role: 'caller', risk: [0.35, 'unverified official claim'],
      text: 'Hello andi, nenu BlueDart courier nunchi Ramesh. Mee parcel customs lo aagipoyindi.',
    },
    { t: 9.5, role: 'agent', text: 'Namaskaram andi. Parcel evari peru meeda undi? Tracking number cheppandi.' },
    {
      t: 18, role: 'caller', risk: [0.92, 'asked for OTP, PIN or password'],
      text: 'Release cheyyadaniki mee phone ki OTP vachindi, adi cheppandi sir.',
    },
    { t: 20, role: 'agent', text: 'Kshaminchandi, OTP evariki cheppamu. Mee office landline number ivvandi.' },
    { t: RELAY_AT, role: 'agent', text: '', risk: [0.95, 'asked for OTP, PIN or password'] },
    { t: 35, role: 'caller', risk: [0.97, 'threatens or rushes'], text: 'Sir, lekapothe parcel police ki velthundi!' },
    { t: ENDS_AT, role: 'agent', text: 'Sare andi, mee message owner ki cheptanu. Namaskaram.' },
  ];
  const WARNING = 'Malli call cheyakandi. Bank kaani police kaani phone lo OTP adagaru. Mosam phiryadu kosam mee matalu note chesamu.';

  // The demo has no translator: typed messages are spoken as written.
  const translations = {
    [QUICK_REPLIES[0]]: 'Dayachesi daanni security guard daggara pettandi.',
    [QUICK_REPLIES[1]]: 'Oka ganta tarvata malli call cheyandi.',
    [QUICK_REPLIES[2]]: 'Maaku aasakti ledu, dayachesi malli call cheyakandi.',
  };
  const sent = [];
  let hungUpAt = null;

  const history = [
    {
      call_id: 'mock-delivery',
      started_at: ago(38),
      language: 'hi-IN',
      transcript: [
        agent('नमस्ते, मैं Kavalis हूँ। आप किस बारे में कॉल कर रहे हैं?'),
        caller('आपका grocery order लेकर गेट पर खड़ा हूँ।'),
        agent('ठीक है, कृपया guard के पास छोड़ दीजिए। मैं बता दूँगी।'),
      ],
      summary: {
        who: 'Delivery rider',
        what: 'Waiting at the gate with your grocery order',
        verdict: 'genuine',
        confidence: { genuine: 0.94, spam: 0.04, scam: 0.02 },
        two_line: 'A delivery rider came with your grocery order.\nKavalis asked them to leave it with the guard.',
      },
    },
    {
      call_id: 'mock-loan',
      started_at: ago(142),
      language: 'en-IN',
      transcript: [
        agent('Hello, this is Kavalis. May I know why you are calling?'),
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
      language: 'ta-IN',
      transcript: [
        agent('வணக்கம், நான் Kavalis. என்ன விஷயமாக அழைக்கிறீர்கள்?'),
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
  ].map((call) => ({ ...call, status: 'ended', summary_status: 'ready', ended_by: null }));

  const scamSummary = {
    who: "Claims to be BlueDart courier 'Ramesh'",
    what: 'Asked for an OTP to release a parcel',
    verdict: 'scam',
    confidence: { genuine: 0.01, spam: 0.03, scam: 0.96 },
    two_line: 'A caller claiming to be from BlueDart asked for your OTP.\nKavalis refused. Do not call back or share any code.',
  };

  function courierCall() {
    const now = elapsed();
    if (now >= CHIP_AT && !sent.length && hungUpAt === null) sent.push({ text: QUICK_REPLIES[2], time: CHIP_AT });

    const until = hungUpAt ?? Math.min(now, ENDS_AT);
    const played = beats.filter((beat) => beat.t <= until);
    // Like the server: from the relay on, Kavalis's next line carries the waiting replies, translated.
    let waiting = [...sent];
    const transcript = [];
    for (const beat of played) {
      const due = beat.role === 'agent' && beat.t >= RELAY_AT ? waiting.filter((m) => m.time < beat.t) : [];
      waiting = waiting.filter((m) => !due.includes(m));
      for (const m of due) transcript.push({ role: 'owner', text: m.text, ts: at(m.time) });
      const text = [...due.map((m) => translations[m.text] || m.text), beat.text].filter(Boolean).join(' ');
      if (text) transcript.push({ role: beat.role, text, ts: at(beat.t) });
    }
    if (hungUpAt !== null) transcript.push({ role: 'agent', text: WARNING, ts: at(hungUpAt) });

    const risk = played.findLast((beat) => beat.risk)?.risk;
    const ended = hungUpAt !== null || now >= ENDS_AT;
    const summarised = ended && now >= (hungUpAt === null ? SUMMARY_AT : hungUpAt + SUMMARY_AT - ENDS_AT);
    return {
      call_id: 'mock-courier',
      started_at: at(0),
      status: ended ? 'ended' : 'live',
      language: 'te-IN',
      transcript,
      live_risk: risk
        ? { genuine: (1 - risk[0]) * 0.8, spam: (1 - risk[0]) * 0.2, scam: risk[0], reason: risk[1] }
        : null,
      pending_owner_messages: waiting.map(({ text, time }) => ({ text, ts: at(time) })),
      summary: summarised ? scamSummary : null,
      summary_status: summarised ? 'ready' : 'pending',
      ended_by: hungUpAt === null ? null : 'owner',
    };
  }

  const briefings = {
    scam: {
      'hi-IN': 'अम्मा, पापा, घबराइए मत। एक आदमी ने कूरियर वाला बनकर OTP माँगा था। Kavalis ने कुछ नहीं बताया।',
      'te-IN': 'అమ్మా, నాన్నా, కంగారు పడకండి. ఒకరు కొరియర్ అని చెప్పి OTP అడిగారు. Kavalis ఏమీ చెప్పలేదు.',
      'ta-IN': 'அம்மா, அப்பா, கவலைப்படாதீர்கள். ஒருவர் கூரியர் என்று சொல்லி OTP கேட்டார். Kavalis எதுவும் சொல்லவில்லை.',
    },
    safe: {
      'hi-IN': 'अम्मा, पापा, इस कॉल में धोखे का कोई संकेत नहीं मिला। फिर भी OTP या PIN किसी को न बताएँ।',
      'te-IN': 'అమ్మా, నాన్నా, ఈ కాల్‌లో మోసం సంకేతాలు కనిపించలేదు. అయినా OTP, PIN ఎవరికీ చెప్పకండి.',
      'ta-IN': 'அம்மா, அப்பா, இந்த அழைப்பில் மோசடி அறிகுறிகள் தெரியவில்லை. ஆனாலும் OTP, PIN யாரிடமும் சொல்லாதீர்கள்.',
    },
  };

  // Stands in for the spoken briefing: a short two-note chime as an 8-bit wav.
  function chime() {
    const rate = 8000;
    const samples = rate * 0.7;
    const bytes = new Uint8Array(44 + samples);
    const view = new DataView(bytes.buffer);
    const tag = (offset, text) => [...text].forEach((c, i) => { bytes[offset + i] = c.charCodeAt(0); });
    tag(0, 'RIFF');
    view.setUint32(4, 36 + samples, true);
    tag(8, 'WAVEfmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // mono
    view.setUint32(24, rate, true);
    view.setUint32(28, rate, true);
    view.setUint16(32, 1, true);
    view.setUint16(34, 8, true);
    tag(36, 'data');
    view.setUint32(40, samples, true);
    for (let i = 0; i < samples; i++) {
      const t = i / rate;
      const fade = 1 - (t % 0.35) / 0.35;
      bytes[44 + i] = 128 + Math.round(50 * fade * Math.sin(2 * Math.PI * (t < 0.35 ? 660 : 880) * t));
    }
    return btoa(String.fromCharCode(...bytes));
  }

  const allCalls = () => [courierCall(), ...history];

  return {
    getCalls: async () => allCalls(),
    sendOwnerMessage: async (callId, text) => {
      sent.push({ text, time: elapsed() });
      return courierCall();
    },
    hangup: async () => {
      hungUpAt ??= elapsed();
      return courierCall();
    },
    retrySummary: async (callId) => allCalls().find((call) => call.call_id === callId),
    briefing: async (callId, language) => {
      const verdict = allCalls().find((call) => call.call_id === callId)?.summary?.verdict;
      return {
        text: briefings[verdict === 'scam' ? 'scam' : 'safe'][language],
        audio_b64: chime(),
        mime: 'audio/wav',
        language,
        note: 'Demo: a chime stands in for the spoken voice.',
      };
    },
  };
}
