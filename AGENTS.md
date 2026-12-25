# Sarvam Year-End Hackathon (solo, Dec 25–30, 2026)

These rules apply to every agent in this repo: Claude, Antigravity, Codex, Cursor.

## How work happens here
- **Build requests run through the `tickets` skill automatically.** When Rishi asks to build, add, fix or change something in the app, follow the ticket procedure in `C:\Users\Rishi Kanth\.claude\skills\tickets\SKILL.md` (Claude Code knows it as the `tickets` skill; other agents such as Antigravity or Codex read that file and follow it): file Linear tickets and start one Sonnet 5.6 worker thread per ticket. He does not need to type `/tickets`.
- **No tickets** for brainstorming, questions, reviews, planning, or a one-line fix. Answer or do those directly.
- If unsure whether a request is a build request, ask in one line.

## Compute limits
One laptop (8 cores, about 12 GB of memory free) and one shared set of usage limits run every agent here.
- **At most 3 ticket workers at once.** With more tickets, start 3 and start the next one when a worker reports back.
- **One heavy job at a time across all agents:** a production build, Docker, a video render or a local model. Prefer the Sarvam API to running a model locally.
- **Never wait with `sleep` or a polling loop.** Run slow commands in the background and end the turn; the finish notification wakes you. Every poll re-reads the whole conversation and uses up the limits.
- **Don't repeat a check that can't have changed.** If the same commit with no local edits already passed the build or tests, quote that result. Always run them again after any edit.
- **Stop what you start,** by process ID: dev servers, browsers, watchers. In Git Bash write `taskkill //F //PID <id>`; with a single slash the command fails and the process keeps running.
- **Start a new thread for each new task,** so old context isn't paid for again on every call.

## Rules
- The Sarvam API key lives in `.env` as `SARVAM_API_KEY`. Read it from the environment. Never print, log or commit it.
- Commit real progress every day: the leaderboard counts commit days and which Sarvam products the code uses.
- The repo is private until Rishi says to make it public (before the Dec 30 deadline).
- Sarvam docs: https://docs.sarvam.ai/api/getting-started/welcome
