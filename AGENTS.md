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

## Fast tool calls
- **Search with `rg`, never `grep -r` or `find`.** Always name a folder, and never the home folder. Text: `rg -il 'words' <folder>`. File or folder names: `rg --files <folder> | rg -i 'name'`. Add `-uu` to include hidden and git-ignored files. On this laptop `grep -ril` over the shared notes folder was still running after 75 seconds; `rg` took 5 to 8.
- **Run independent commands together,** in one turn, not one after another.
- **Put a time limit on anything that uses the network:** `curl -m 20`, `timeout 60 <command>`.
- **Decide instead of asking when the choice is easy to undo.** Say what you assumed and keep working. Ask only about things that cost money, can't be undone or need a secret, and ask everything at once.
- **If your tool needs approvals, request them at the start, in one go.** One that comes up mid-task stops the work until someone sees it.
