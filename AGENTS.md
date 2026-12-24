# Sarvam Year-End Hackathon (solo, Dec 25–30, 2026)

These rules apply to every agent in this repo: Claude, Antigravity, Codex, Cursor.

## How work happens here
- **Build requests run through the `tickets` skill automatically.** When Rishi asks to build, add, fix or change something in the app, follow the ticket procedure in `C:\Users\Rishi Kanth\.claude\skills\tickets\SKILL.md` (Claude Code knows it as the `tickets` skill; other agents such as Antigravity or Codex read that file and follow it): file Linear tickets and start one Sonnet 5.6 worker thread per ticket. He does not need to type `/tickets`.
- **No tickets** for brainstorming, questions, reviews, planning, or a one-line fix. Answer or do those directly.
- If unsure whether a request is a build request, ask in one line.

## Rules
- The Sarvam API key lives in `.env` as `SARVAM_API_KEY`. Read it from the environment. Never print, log or commit it.
- Commit real progress every day: the leaderboard counts commit days and which Sarvam products the code uses.
- The repo is private until Rishi says to make it public (before the Dec 30 deadline).
- Sarvam docs: https://docs.sarvam.ai/api/getting-started/welcome
