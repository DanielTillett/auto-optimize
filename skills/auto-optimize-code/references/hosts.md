# Running the skill outside Claude Code

The other files name Claude Code's tools. In another agent, use the tool in
its place; where a name below is not among the tools you were given, use the
one that does the same. Where this file and another differ, this one holds.

| Claude Code | Codex | Antigravity | Gemini CLI |
|---|---|---|---|
| Agent: spawn a subagent | `spawn_agent` | `invoke_subagent` | the subagent's own tool |
| SendMessage: message a subagent | `send_input` | `send_message` | none: spawn the prompt the script prints instead |
| AskUserQuestion | ask in the chat | `ask_question` | `ask_user` |
| a subagent that can spawn its own | not by default | yes | no |

- **The orchestrator needs subagents that can spawn their own.** Where they
  cannot, the main session runs each phase itself: run `autoopt.py loop
  $WORK`, spawn nothing, and follow the `briefs/loop-<n>.md` it wrote. Until
  `loop --done` closes the phase, go by that file rather than
  `stages.py next`, which waits for an orchestrator's report. An iteration's
  report reaching you is then expected: carry on with the loop, and do not run
  `loop --force`. What the file hands back to the main session goes straight to
  the user.
- **In Antigravity, spawn with `TypeName: "self"`**, a copy of the calling
  agent with the same tools. A `research` subagent cannot edit files or spawn
  its own.
- **The `spawn with the Agent tool: …` line** that `autoopt.py` writes to
  stderr is not part of the prompt. Where the shell tool merges stderr into the
  output, as Antigravity's does, take the description and model from that line
  and leave it out of the prompt.
- **Ask before delegating, in Codex.** It spawns subagents when the user asks
  for them, so ask at step 0 whether it may use them for the whole search, and
  record the answer in `spec.md`.
- **With no subagents**, or when the user declines them, carry out each prompt
  yourself, one at a time, in the order the steps give them.
- **Ending a turn.** Where a subagent's report does not wake the session, wait
  for it with the agent's own tool (`wait_agent` in Codex) wherever a file
  says to end the turn.
- **`subagent_model` is `inherit`**: pass `--subagent-model inherit` to
  `init`. The other names are Claude models.
- **`$AO`** is `scripts/` beside `SKILL.md`, written as an absolute path.
- **The search directory** must be writable in the agent's sandbox, for the
  subagents too. Settle that at step 0, when the directory is chosen.
- **`autoopt.py tokens`** reads Claude Code's transcripts only.
