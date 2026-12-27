<img src="assets/icon.svg" width="64" height="64" alt="">

# Kavalis

**Kavalis — AI call shield for Indian families, powered by Sarvam AI.**

An AI agent that answers your missed calls, talks to the caller in their language (Hindi, Telugu, English, code-mixed), finds out who they are and what they want, and tags the call **Genuine**, **Spam** or **Scam** with a two-line summary.

While the call is still going, the owner can:

- **Watch the risk.** After every caller turn Sarvam Prism scores the transcript so far. The dashboard shows a meter with a one-line reason, raises the scam alert as soon as the score reaches 70%, and the agent starts asking verification questions once the call looks risky.
- **Step in.** Tap a quick reply or type a message. The agent's next reply is that message, translated into the caller's language with Sarvam Translate and spoken aloud.


Sarvam Year-End Hackathon, track 05.

## Setup

Needs Python 3.10+ and a [Sarvam API key](https://docs.sarvam.ai/api/getting-started/welcome). ffmpeg on `PATH` is needed for the voice-note shield to read anything but wav; calls use it only if Saaras rejects an upload.

```bash
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # then set SARVAM_API_KEY
uvicorn server.app:app --timeout-graceful-shutdown 2
```

- Caller page: <http://127.0.0.1:8000/caller>
- Owner dashboard: <http://127.0.0.1:8000/dashboard> (add `?mock=1` for a scripted demo that needs no key)

`--timeout-graceful-shutdown` lets the server stop while a dashboard is still listening to `/api/events`. Run one server process (no `--workers`): call state lives in memory, mirrored to one JSON file per visitor in `server/data/sessions/`. Set `KAVALIS_DATA_DIR` (or `HAANJI_DATA_DIR`) to move it.

### Who sees which calls

The server gives each browser an opaque `kavalis_session` cookie (random, `HttpOnly`, `SameSite=Lax`, `Secure` over HTTPS). A call belongs to the session that started it: listing, events, owner actions and voice routes show that session's calls only, and any other call id answers `404`. The caller and dashboard pages in one browser share the cookie. A second device is a different visitor, so it does not see the first one's calls. Sessions with no call newer than 24 hours are pruned at startup, and again on saving once more than 500 calls are stored.

### Security settings

Set these as environment variables. Each `HAANJI_*` name also has a `KAVALIS_*` alias (`KAVALIS_OWNER_TOKEN`, …), which is read first. With none set the app is in demo mode: anyone who can reach it can make calls on your Sarvam key, up to the caps below, and see their own.

| Variable | Default | Effect |
|---|---|---|
| `HAANJI_OWNER_TOKEN` | unset (open) | Every `/api/*` route needs the header `X-Owner-Token`, except the ones a caller uses: `POST /api/calls`, `POST /api/calls/{id}/turn`, `POST /api/calls/{id}/end`, `POST /api/shield/voice-note`, `/api/demo/*`, and Twilio's `/api/telephony/*` (which check Twilio's signature instead). `/api/events` also accepts `?token=`. If `KAVALIS_PHONE_TOKEN` is unset, it also turns on [real phone calls](#real-phone-calls). |
| `HAANJI_ALLOWED_ORIGINS` | unset (same origin only) | Comma-separated origins allowed to call the API from a browser (CORS). Their requests carry no session cookie, so they cannot continue a call they start. |
| `HAANJI_MAX_CALLS_PER_IP_HOUR` | `10` | New calls one visitor (session and address) may start per hour, then `429`. |
| `KAVALIS_MAX_CALLS_PER_NETWORK_HOUR` | the daily cap (off) | New calls per hour from one address, whatever the cookie, then `429`. Without it, a client that throws its cookie away is held only by the daily cap. |
| `HAANJI_MAX_CALLS_PER_DAY` | `150` | New calls in any 24 hours, from everyone, then `429`. |
| `KAVALIS_TRUST_PROXY` | unset | `1` takes the visitor's address from `X-Forwarded-For` (the right-most entry that is not a private or Cloudflare address) and believes `X-Forwarded-Proto`. Set it only behind a proxy. |

With a token set, open `/dashboard/?token=<token>` once in each browser: the dashboard keeps it and sends it from then on. Without it the dashboard stays locked.

Behind a reverse proxy, set `KAVALIS_TRUST_PROXY=1` and run uvicorn with `--no-proxy-headers`, so the caps see the real caller.

## Real phone calls

Kavalis can answer a real Twilio number. Twilio posts to three webhooks, and each caller turn goes through the same speech-to-text, Prism, chat and voice pipeline as a web call. Silence asks the caller to repeat, a call gets 4 caller turns (12 counting silent ones), and phone calls count against the daily cap.

### Settings

| Variable | Needed | What it does |
|---|---|---|
| `TWILIO_AUTH_TOKEN` | yes | Every webhook must carry Twilio's `X-Twilio-Signature` made with it, else `403`. Also downloads recordings. Read from the environment, else `.env`. |
| `TWILIO_ACCOUNT_SID` | yes | With the token, the login for downloading recordings. Read from the environment, else `.env`. |
| `KAVALIS_PHONE_TOKEN` | yes (or the owner token) | Turns the phone line on and is the only way to see phone calls; without it, or the owner token, telephony answers `503`. Unlike the owner token it locks nothing, so a public demo stays open while its phone calls stay private. Environment only. |
| `KAVALIS_PUBLIC_BASE_URL` | behind a tunnel | The address Twilio calls, such as `https://calls.example.com`. It is what the signature is checked against and what audio links start with. Without it, a proxy named by `KAVALIS_TRUST_PROXY=1` is believed, else the request's own address. |
| `KAVALIS_TELEPHONY_INSECURE` | never in public | `1` accepts **unsigned** requests when `TWILIO_AUTH_TOKEN` is unset, for local testing with `curl`. Anyone who finds the address can then spend your Sarvam credits. |

### Twilio console

1. Phone Numbers, Manage, Active numbers, then your number. Under Voice configuration set **A call comes in** to Webhook, `https://<host>/api/telephony/twilio/incoming`, `HTTP POST`.
2. Set **Call status changes** to `https://<host>/api/telephony/twilio/status`, `HTTP POST`. Without it a call stays `live` if the caller hangs up while Kavalis is speaking.
3. On a trial account, add the phone you will ring from under Verified Caller IDs: trial accounts only deal with verified numbers. The caller first hears Twilio's trial message (press a key if it asks), then Kavalis. Calling a number in another country is charged by your own carrier as an international call.

### Test from your own machine

```powershell
cloudflared tunnel --url http://localhost:8000        # in its own terminal; prints an https address

# .env already holds SARVAM_API_KEY; add TWILIO_ACCOUNT_SID and TWILIO_AUTH_TOKEN to it
$env:KAVALIS_PHONE_TOKEN = python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:KAVALIS_PUBLIC_BASE_URL = "https://<printed-name>.trycloudflare.com"
uvicorn server.app:app --timeout-graceful-shutdown 2
```

Put the printed address into both console fields (it changes each time `cloudflared` starts), then ring the number.

### Who sees phone calls

Callers are real people, so their words are personal data. Phone calls are filed apart from every browser's calls and appear on `/api/calls`, `/api/events` and the owner actions only when the request carries the phone token (as `X-Owner-Token`, or `?token=` on `/api/events`; the dashboard sends what it was opened with). Only the last 4 digits of the caller's number are kept. Like other calls they are dropped a day after the latest one. Twilio keeps its own recordings; delete them in its console.

To watch the call, open the dashboard with the token once (same PowerShell), or read the calls with `curl`:

```powershell
Start-Process "http://127.0.0.1:8000/dashboard/?token=$env:KAVALIS_PHONE_TOKEN"
curl.exe -H "X-Owner-Token: $env:KAVALIS_PHONE_TOKEN" http://127.0.0.1:8000/api/calls
```

On a public deployment, use `KAVALIS_PHONE_TOKEN` and leave `KAVALIS_OWNER_TOKEN` unset: the owner token would lock `/dashboard` and the demo's dashboard for every visitor. Open `/dashboard/?token=<phone token>` once on your own phone to see the phone calls.

## Install as a phone app

Open the site over HTTPS on a phone, then use **Add to Home screen** (Android Chrome) or Share, **Add to Home Screen** (iPhone Safari). It opens full screen on the dashboard. The service worker stores one offline page and nothing else: no transcripts, no audio. `python scripts/make_icons.py` redraws the PNG icons from `assets/icon.svg`.

## Deploy

The `Dockerfile` (Python 3.12 with ffmpeg, non-root, one uvicorn process on `$PORT`) runs on any host that terminates HTTPS. Browsers need HTTPS for the microphone.

```bash
docker build -t kavalis .
docker run --rm -p 8000:8000 -e SARVAM_API_KEY kavalis   # passes the key on from your shell
```

On [Render](https://render.com): New, Blueprint, pick this repository. `render.yaml` describes a Docker web service and asks for `SARVAM_API_KEY` and `SARVAM_EXPRESSIVE_TTS_MODEL` (and, optionally, the caps) in the dashboard. It sets `KAVALIS_TRUST_PROXY=1`, and `GET /healthz` is its health check. After the first deploy, check from two different networks that each gets its own hourly cap.

Calls and cached audio live on the container's disk. On a plan without a persistent disk, a restart or redeploy forgets them, and the daily count starts again.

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

## The family's dashboard

`/dashboard/` is what a worried son or daughter sees.

- **Suniye first.** On a finished call the first action is *Suniye*: one tap plays the parent briefing in the call's language, or the last one chosen. While it is made the button waits; if it fails it offers to try again.
- **1930 or Chakshu.** A scam call offers two ways to report. Money already sent: call [1930](tel:1930), then file on [cybercrime.gov.in](https://cybercrime.gov.in/). Nothing lost: report the number on [Chakshu](https://sancharsaathi.gov.in/sfc/), on the Department of Telecom's Sanchar Saathi portal.
- **You typed → They heard.** Each message you sent, beside the translated line the caller heard. The language chip is the call's latest language. A message that could not be delivered is not listed.
- **Scam stages.** Contact → Pretext → Pressure → Ask (OTP, money or app) → Hang-up, lit from Prism's warning sign; a live scam score of 0.35 or more also lights Pretext. A finished call with no scam signals has no ladder. The server keeps only the latest score, so the page remembers the earlier stages, and a reload shows only what the last score says.
  - The ladder also reads `live_risk.signals` (from `agent.assess(extra=...)`): a question with the id `pretext`, `pressure` or `ask` answered `yes` lights that stage. The server does not ask these yet.
- **Voice Lab.** One fixed line in two voices, Bulbul v4 Flash and Sarvam's latest TTS model. It is hidden when `GET /api/demo/tts-compare` answers `503` or fails. Opening the dashboard asks for it, which makes both clips the first time (they are cached after that).
- **Block** is a mark on that device only. It does not stop calls.

## Sarvam products

| Product | API | Job in Kavalis |
|---|---|---|
| Saaras v4 (speech-to-text) | `POST /speech-to-text` | Transcribes each caller turn and detects the language, with scam words passed as `keyterms` |
| sarvam-105b-conversations (chat) | `POST /v1/chat/completions` | Holds the conversation |
| sarvam-105b (chat) | `POST /v1/chat/completions` | Writes who / what / two-line summary, backup judge |
| Sarvam Prism (Decisions API) | `POST /v2/systemone` | Live scam risk and its reason on every turn; final genuine / spam / scam verdict with probabilities |
| Sarvam Translate (Mayura v1) | `POST /translate` | Puts the owner's message into the caller's language |
| Bulbul v3 (text-to-speech) | `POST /text-to-speech` | Speaks the agent's lines in a female voice (`ishita`), the default for calls |
| Bulbul v4 Flash (text-to-speech) | `POST /text-to-speech` | Speaks calls when `KAVALIS_LIVE_VOICE` is set, and the "before" side of the voice comparison |
| Sarvam's latest TTS model | `POST /text-to-speech` | Speaks the parent briefing and the "after" side of the comparison, and a call's scripted lines with `KAVALIS_LIVE_VOICE=expressive` |

## Voice

`KAVALIS_LIVE_VOICE` (environment) picks the voice of a call:

| Value | Scripted lines (greeting, hang-up warning, goodbye, repeat, shield advice) | Live replies and relayed messages |
|---|---|---|
| unset or anything else | Bulbul v3 | Bulbul v3 |
| `flash` | Bulbul v4 Flash | Bulbul v4 Flash |
| `expressive` | Sarvam's latest TTS model, Flash if it fails or is too slow | Bulbul v4 Flash |

With `flash` or `expressive` each language has one woman's voice, whatever the tone: `kavitha_te_conversation` for Telugu and `ritu_hi_customer_warm` for Hindi, Tamil, English and the other languages. Sarvam's docs [list the voices Ritu and Kavitha as female](https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/how-to/change-the-speaker-voice) (as Bulbul v3 speakers) and [map both names to these v4 personas](https://docs.sarvam.ai/api/api-guides-tutorials/text-to-speech/best-practices). Clips are cached by everything sent (model, speaker, language, text, pace, pitch, loudness), so changing the setting never replays another voice's clip.

`server/voice.py` also has tones, chosen from a call's live risk. On Flash they change only pace, pitch and loudness:

| Tone | When | Sound |
|---|---|---|
| `firm` | scam ≥ 0.7, or an OTP, money, ID or threat warning | slower, lower, louder |
| `brisk` | a sales call | faster |
| `cautious` | scam 0.35 to 0.7 | a little slower |
| `warm` | everything else | relaxed |

The tone is not yet applied to live call turns.

Every line of a live call goes through `voice.say`. For Hindi audio it spells the product name कवालिस, because Bulbul reads the Latin spelling as something else; the transcript still shows "Kavalis".

**Listen for Amma/Papa.** `POST /api/calls/{id}/briefing` sums a finished call up in two sentences, translates them into Hindi, Telugu or Tamil with Sarvam Translate, and speaks them with Sarvam's latest TTS model: cheerful for a genuine call, a sigh and then reassurance for a scam. It is cached per call and language, and remade if the voice setup changes.

**Compare voices.** `GET /api/demo/tts-compare?sample=hinglish|hindi|telugu` speaks a fixed line with both models and reports each one's latency. It takes no other text, and results are cached on disk.

The model is chosen by `SARVAM_EXPRESSIVE_TTS_MODEL` (environment or `.env`). Without it, the briefing is spoken by Bulbul v4 Flash with expression tags stripped, the comparison answers `503`, and the bench times Flash only. `script/test_fast` runs `script/leak_guard.py`, which fails if a private value from `.env` is tracked or staged.

`python scripts/bench_tts.py` times both voices on 12 hard telephony lines and writes `BETA_FEEDBACK.md` and both voices' clips under `data/bench/` (both gitignored). It spends credits, so it only runs by hand. Request IDs and API warnings are logged to `data/tts_beta_log.jsonl`.

## Voice-note scam shield

Scams also arrive as forwarded WhatsApp voice notes. At <http://127.0.0.1:8000/shield/> a parent, or their child, uploads one, and Kavalis says whether it looks like a scam and what to do, in writing and aloud.

`POST /api/shield/voice-note` takes multipart `audio` (ogg/opus, m4a, mp3, wav or webm) and an optional `language`, the language of the advice (default: the note's own). It answers `{transcript, language, verdict, risk: {genuine, spam, scam, reason}, reason, advice, audio_b64, mime}`.

| `verdict` | Prism scam score | Advice |
|---|---|---|
| `scam` | 0.7 or more | Don't send money or codes; call the family member on their usual number |
| `suspicious` | 0.35 to 0.7 | Don't send anything yet; call back on a number you already know |
| `no_signals` | under 0.35 | No scam signals found. If money is involved, still check by calling them back |

- Saaras v4 transcribes the note, then Sarvam Prism answers the same risk questions as for a live call. The advice is a fixed line (English, Hindi or Telugu; other languages through Sarvam Translate), never text written from the note.
- A note over 30 seconds is refused (`413`), never cut. ffmpeg on `PATH` measures and converts it: without ffmpeg only wav is accepted and other formats get `503`.
- Errors: `400` empty or unreadable file or unknown language, `413` too long or over 10 MB, `422` no words heard, `429` too many checks, `502` Sarvam failed.
- The note and its transcript are not stored or logged by Kavalis. The audio goes to Sarvam for transcription.
- Checks are capped by `HAANJI_MAX_CALLS_PER_IP_HOUR` and `HAANJI_MAX_CALLS_PER_DAY`, counted apart from calls and reset by a restart. A refused note does not count.
- With `HAANJI_OWNER_TOKEN` set, the endpoint needs the token like other `/api/*` routes, and the page does not send it yet.
- A verdict is a warning sign check, not proof: a calm, well-made scam can score low, and it cannot tell a cloned voice from a real one.

## API contract

| Method and path | Request | Response |
|---|---|---|
| `POST /api/calls` | none | `{call_id, reply_text, reply_audio_b64, reply_audio_mime, language}` (greeting: "Haan ji, main assistant bol rahi hoon. Kaun bol raha hai?") |
| `POST /api/calls/{id}/turn` | multipart field `audio` (webm/opus or wav, up to 30 s) | `{caller_text, language, reply_text, reply_audio_b64, reply_audio_mime, done}` |
| `POST /api/calls/{id}/owner_message` | JSON `{text}`, up to 500 characters | `call` |
| `POST /api/calls/{id}/end` | none | `call`; with an owner token set, a request without it gets only `{call_id, status}` |
| `POST /api/calls/{id}/hangup` | `{}` | `call` (owner). The caller's next turn is answered with a warning in their language and `done: true` |
| `POST /api/calls/{id}/summary/retry` | none | `call`, with the summary written again if it had failed |
| `GET /api/events` | none (`?token=` when an owner token is set) | Server-Sent Events: `event: call` with `data: <call>` on every change, and a comment every 15 s of quiet |
| `GET /api/calls` | none | `[call]`, newest first |
| `GET /api/calls/{id}` | none | `call` |
| `POST /api/calls/{id}/briefing` | JSON `{language: "hi-IN" \| "te-IN" \| "ta-IN"}` | `{text, audio_b64, mime, language}` |
| `GET /api/demo/tts-compare?sample=` | `hinglish`, `hindi` or `telugu` | `{sample_text, a, b}`, with `a` and `b` = `{label, audio_b64, mime, ms}` |
| `POST /api/telephony/twilio/incoming`, `/turn?call_id=`, `/status` | Twilio's signed form posts | TwiML |
| `GET /api/telephony/audio/{token}` | none | a reply's audio, for 10 minutes |

```
call = {
  call_id, started_at, status: "live" | "ended", language,
  transcript: [{role: "agent" | "caller" | "owner", text, ts}],
  live_risk: null | {genuine, spam, scam, reason},
  pending_owner_messages: [{text, ts}],
  summary: null | {who, what, verdict: "genuine" | "spam" | "scam",
                   confidence: {genuine, spam, scam}, two_line},
  summary_status: "pending" | "ready" | "empty" | "failed",
  ended_by: "owner" | "caller" | null,   // null while live, and when the agent said goodbye
  hangup_requested: bool,
  briefings?: {<language>: {text, audio, mime, voice}}   // once a briefing has been made
  source?: "phone", caller_last4?: string, call_sid?: string   // phone calls only
}
```

- The caller's words are in the transcript as soon as speech-to-text finishes, and `live_risk` as soon as Prism does, both before the reply is ready. If the turn then fails, the line is removed again.
- `live_risk` is `null` until the first caller turn with words. If Prism fails, the last value stays and the turn carries on.
- Prism runs alongside the reply, so its score makes the agent careful from the next turn. For the current turn, a local keyword check (OTP, PIN, AnyDesk, `*401#`, "kisi ko mat batana", …) does that.
- `owner_message` queues the message and returns at once, also during a turn. The next turn's `reply_text` is the message in the caller's language (translated unless it is visibly in it already), and the transcript gets an `owner` line (as typed) followed by the `agent` line (as spoken). If translating or speaking it fails, the agent replies as usual and the message is retried on the next turn, at most twice. After that it leaves the queue and appears in the transcript as an `owner` line with `failed: true`; it was never spoken. A message still pending when the call ends was never delivered either.
- `reply_audio_b64` is base64 audio and `reply_audio_mime` is its type (`audio/wav`). Every spoken line is made by `voice.say` in `server/voice.py`. `language` is a BCP-47 code such as `hi-IN`. `started_at` and `ts` are ISO 8601 UTC.
- `live_risk.reason` names the most serious sign Prism sees: OTP/PIN, money, identity details, threats, an unproven official claim, a sales pitch, a doorstep delivery OTP (uncertain: the agent asks which shop and what item, and the scam score is held at 0.45 unless anything else is wrong), secrecy or isolation, a remote-access app, a call-forwarding code, a "safe custody" account, entering a PIN to receive money, or a contraband parcel.
- A call gets at most 12 turns, counting silent and failed ones: the last is answered with a goodbye and ends it. `/end` tries a failed summary at most three times in all; `/summary/retry` always tries.
- `done: true` means the agent has said goodbye (at the latest on the 4th caller turn). The call is `ended` right away and the server summarises it after sending the reply. `POST /end` then waits until the summary is ready.
- `summary` is `null` unless `summary_status` is `ready`. `pending`: the call is live or the summary is being written. `empty`: the caller never said anything. `failed`: writing it went wrong or was interrupted by a restart; use `/summary/retry` (or `/end` again).
- `GET` responses under `/api/calls` carry `Cache-Control: no-store`.
- Call routes answer only the session that started the call (see "Who sees which calls"). `GET /healthz` returns `{"status": "ok"}`.
- Errors: `404` unknown call or another session's, `409` turn, owner message or hang-up on an ended call (and summary retry on a live one), `409` a briefing before there is a summary, `400` unknown comparison sample, `503` comparison without the latest model configured, `400`/`413` empty or oversized audio, `400`/`422` empty or too long owner message, `429` three owner messages already waiting, `502` `Sarvam request failed (HTTP n)`: the turn was not saved, so it can be retried, and what Sarvam answered is only in the server log.
- The caller's words reach the models inside `<caller_utterance>` tags, marked as untrusted data. A model reply that is not the JSON asked for is never spoken: a set line is used instead.
