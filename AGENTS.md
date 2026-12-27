# Sarvam Year-End Hackathon (solo, Dec 25–30, 2026)

Kavalis — AI call shield for Indian families, powered by Sarvam AI.

These rules apply to every agent in this repo: Claude, Antigravity, Codex, Cursor.

## How work happens here
- **Build requests run through the `tickets` skill automatically.** When Rishi asks to build, add, fix or change something in the app, follow the ticket procedure in `C:\Users\Rishi Kanth\.claude\skills\tickets\SKILL.md` (Claude Code knows it as the `tickets` skill; other agents such as Antigravity or Codex read that file and follow it): file Linear tickets and start one Sonnet 5.6 worker thread per ticket. He does not need to type `/tickets`.
- **No tickets** for brainstorming, questions, reviews, planning, or a one-line fix. Answer or do those directly.
- If unsure whether a request is a build request, ask in one line.

## Verification (`prove_it`)
- **`prove_it` is active globally and in this repo** (`.claude/prove_it/config.json`, `script/test_fast`, `script/test`).
- Before opening a PR or declaring a ticket done: run `./script/test` (if present in your worktree) and run `prove_it signal done` so `prove_it` test and reviewer gates verify your work.
- Never bypass, disable, or edit `.claude/prove_it/config.json` or git hooks.

## Rules
- The Sarvam API key lives in `.env` as `SARVAM_API_KEY`. Read it from the environment. Never print, log or commit it.
- Commit real progress every day: the leaderboard counts commit days and which Sarvam products the code uses.
- The repo is public (since 2026-12-24) so the leaderboard can count commit days. Never commit secrets or personal data.
- Sarvam docs: https://docs.sarvam.ai/api/getting-started/welcome
