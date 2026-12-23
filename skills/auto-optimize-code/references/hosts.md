# Host tools

Both supported hosts require subagent delegation so the main session stays free
of code reading, edits, and measurements (see `SKILL.md` and
`references/main-session.md`).

- **Claude Code** dispatches briefs with `Agent`, relays follow-up answers with
  `SendMessage`, and collects structured choices with `AskUserQuestion`.
  `${CLAUDE_SKILL_DIR}/scripts` points to the skill's `scripts/` folder.
- **Gemini (Antigravity / Gemini CLI)** dispatches briefs with
  `invoke_subagent` (or `delegate_task` when running inside T3 Code), relays
  follow-up answers with `send_message`, and collects structured choices with
  `ask_question`. Resolve `AO` to the `scripts/` folder beside this `SKILL.md`
  (or `"$(auto-optimize path --host gemini)/scripts"`).
