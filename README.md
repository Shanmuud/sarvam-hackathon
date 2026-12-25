<img src="assets/icon.svg" width="64" height="64" alt="">

# Haan Ji

An AI agent that answers your missed calls, talks to the caller in their language (Hindi, Telugu, English, code-mixed), finds out who they are and what they want, and tags the call **Genuine**, **Spam** or **Scam** with a two-line summary.

While the call is still going, the owner can:

- **Watch the risk.** After every caller turn Sarvam Prism scores the transcript so far. The dashboard shows a meter with a one-line reason, raises the scam alert as soon as the score reaches 70%, and the agent starts asking verification questions once the call looks risky.
- **Step in.** Tap a quick reply or type a message. The agent's next reply is that message, translated into the caller's language with Sarvam Translate and spoken aloud.


Sarvam Year-End Hackathon, track 05.

## Setup

Needs Python 3.10+ and a [Sarvam API key](https://docs.sarvam.ai/api/getting-started/welcome). ffmpeg on `PATH` is optional; it is used only if Saaras rejects an upload.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then set SARVAM_API_KEY
uvicorn server.app:app
```

- Caller page: <http://127.0.0.1:8000/caller>
- Owner dashboard: <http://127.0.0.1:8000/dashboard> (add `?mock=1` for a scripted demo that needs no key)

Run one server process (no `--workers`): call state lives in memory, mirrored to `server/data/calls.json`. Set `HAANJI_DATA_DIR` to move it.

There is no authentication and CORS is open, so keep it on localhost or behind your own access control. Anyone who can reach it can read transcripts and spend your credits.

Tests (Sarvam calls are mocked, no key needed):

```bash
pytest
```

Browser end-to-end test (needs ffmpeg): Chromium plays `tests/e2e/fixtures/caller.wav` as its microphone, makes a whole call on `/caller/`, then checks `/dashboard/`. It checks that the browser's webm recording reached speech-to-text and converts to wav. `./script/test` runs it when Playwright is installed, and plain `pytest` skips it.

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium
E2E=1 pytest tests/e2e -s               # Sarvam faked
E2E_REAL_SARVAM=1 pytest tests/e2e -s   # real Sarvam: uses your key and credits
```

Test coverage: the browser JavaScript in `web/` has no unit tests; only the end-to-end test above exercises it.

In PowerShell, set the variable first: `$env:E2E = "1"; pytest tests/e2e -s`. `python -m tests.e2e.make_fixture` regenerates the fixture with Bulbul.

## Sarvam products

| Product | API | Job in Haan Ji |
|---|---|---|
| Saaras v4 (speech-to-text) | `POST /speech-to-text` | Transcribes each caller turn and detects the language |
| sarvam-105b (chat) | `POST /v1/chat/completions` | Holds the conversation, writes who / what / two-line summary, backup judge |
| Sarvam Prism (Decisions API) | `POST /v2/systemone` | Live scam risk and its reason on every turn; final genuine / spam / scam verdict with probabilities |
| Sarvam Translate (Mayura v1) | `POST /translate` | Puts the owner's message into the caller's language |
| Bulbul v3 (text-to-speech) | `POST /text-to-speech` | Speaks the agent's replies, cached by text and language |
| Bulbul v4 Flash (text-to-speech) | `POST /text-to-speech` | Tone-aware voice and the "before" side of the voice comparison |
| Sarvam's latest TTS model | `POST /text-to-speech` | Speaks the parent briefing, and the "after" side of the comparison |

## Voice

`server/voice.py` picks a tone from a call's live risk and speaks a line with it:

| Tone | When | Sound |
|---|---|---|
| `firm` | scam ≥ 0.7, or an OTP, money, ID or threat warning | slower, lower, louder |
| `brisk` | a sales call | faster |
| `cautious` | scam 0.35 to 0.7 | a little slower |
| `warm` | everything else | relaxed |

The tone is not yet applied to live call turns.

**Listen for Amma/Papa.** `POST /api/calls/{id}/briefing` sums a finished call up in two sentences, translates them into Hindi, Telugu or Tamil with Sarvam Translate, and speaks them with Sarvam's latest TTS model: cheerful for a genuine call, a sigh and then reassurance for a scam. It is cached per call and language, and remade if the voice setup changes.

**Compare voices.** `GET /api/demo/tts-compare?sample=hinglish|hindi|telugu` speaks a fixed line with both models and reports each one's latency. It takes no other text, and results are cached on disk.

The model is chosen by `SARVAM_EXPRESSIVE_TTS_MODEL` (environment or `.env`). Without it, the briefing is spoken by Bulbul v4 Flash with expression tags stripped, the comparison answers `503`, and the bench times Flash only. `script/test_fast` runs `script/leak_guard.py`, which fails if a private value from `.env` is tracked or staged.

`python scripts/bench_tts.py` times both voices on 12 hard telephony lines and writes `BETA_FEEDBACK.md` (gitignored). It spends credits, so it only runs by hand. Request IDs and API warnings are logged to `data/tts_beta_log.jsonl`.

## API contract

| Method and path | Request | Response |
|---|---|---|
| `POST /api/calls` | none | `{call_id, reply_text, reply_audio_b64, language}` (greeting: "Haan ji, kaun bol raha hai?") |
| `POST /api/calls/{id}/turn` | multipart field `audio` (webm/opus or wav, up to 30 s) | `{caller_text, language, reply_text, reply_audio_b64, done}` |
| `POST /api/calls/{id}/owner_message` | JSON `{text}`, up to 500 characters | `call` |
| `POST /api/calls/{id}/end` | none | `call` |
| `GET /api/calls` | none | `[call]`, newest first |
| `GET /api/calls/{id}` | none | `call` |
| `POST /api/calls/{id}/briefing` | JSON `{language: "hi-IN" \| "te-IN" \| "ta-IN"}` | `{text, audio_b64, mime, language}` |
| `GET /api/demo/tts-compare?sample=` | `hinglish`, `hindi` or `telugu` | `{sample_text, a, b}`, with `a` and `b` = `{label, audio_b64, mime, ms}` |

```
call = {
  call_id, started_at, status: "live" | "ended", language,
  transcript: [{role: "agent" | "caller" | "owner", text, ts}],
  live_risk: null | {genuine, spam, scam, reason},
  pending_owner_messages: [{text, ts}],
  summary: null | {who, what, verdict: "genuine" | "spam" | "scam",
                   confidence: {genuine, spam, scam}, two_line},
  briefings?: {<language>: {text, audio, mime, voice}}   // once a briefing has been made
}
```

- `live_risk` is `null` until the first caller turn with words. If Prism fails, the last value stays and the turn carries on.
- `owner_message` queues the message and waits for any turn in progress. The next turn's `reply_text` is the translated message, and the transcript gets an `owner` line (as typed) followed by the `agent` line (as spoken). If translating or speaking it fails, the agent replies as usual and the message stays in `pending_owner_messages` for the next turn. A message still pending when the call ends was never delivered.
- `reply_audio_b64` is a base64 wav. `language` is a BCP-47 code such as `hi-IN`. `started_at` and `ts` are ISO 8601 UTC.
- `done: true` means the agent has said goodbye (at the latest on the 4th caller turn). The call is `ended` right away and the server summarises it after sending the reply. `POST /end` then returns the call with its summary, waiting until it is ready.
- `summary` is `null` while the call is live, briefly after `done` while it is being written, if the caller never said anything, or if Sarvam failed. In the last case, call `/end` again to retry.
- Errors: `404` unknown call, `409` turn or owner message on an ended call or a briefing before there is a summary, `400` unknown comparison sample, `503` comparison without the latest model configured, `400`/`413` empty or oversized audio, `400`/`422` empty or too long owner message, `429` three owner messages already waiting, `502` a Sarvam call failed (the turn was not saved, so it can be retried).
