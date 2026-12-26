# Host tools

- Claude Code can dispatch a brief with Agent and relay answers with
  SendMessage when those tools are exposed. Use AskUserQuestion for choices.
- Codex can dispatch directly with `spawn_agent` and use `wait_agent` or
  worker messaging when the client exposes those tools. Use
  structured user input where available.
- Gemini (Antigravity / Gemini CLI) can dispatch a brief with `invoke_subagent`
  (or `delegate_task` in T3 Code) and relay answers with `send_message` when
  those tools are exposed. Use `ask_question` for structured choices. In
  Antigravity, spawn with `TypeName: "self"` (a `research` subagent cannot edit
  files or spawn its own). Where the shell tool merges stderr into stdout, take
  the description and model from the `spawn with the Agent tool: …` line and
  leave that line out of the prompt.
- With any host, dispatch only when allowed by the host and user. Otherwise
  perform setup, idea mining, each iteration, and document drafting directly
  from their generated briefs. For a required answer, ask in chat if needed,
  record it with the existing command, then use the continuation prompt if
  messaging is unavailable. Silence never grants approval.
- Worker model `inherit` uses the host default. Apply an explicit model
  where supported. Ask before substituting a different model, including when
  in-session execution would use a different model.
- Wait for delegated work using the host's bounded wait mechanism. If it
  lacks one, check the existing stage records and runner logs at bounded
  intervals. Confirm that the worker stopped before replacing it and leave a live
  runner to finish. Choose a writable search directory in the normal
  sandbox or obtain the host's ordinary, scoped approval for that directory.

## T3 Code cross-provider orchestration

When running inside T3 Code with multiple model families available (Claude,
Codex, Gemini/Antigravity):

- Call `orchestrator_capabilities` once per thread before delegating to
  another provider.
- Ask for explicit user consent before sending source code to another
  provider, especially for private or confidential repositories. If a
  requested provider or model is unavailable, say so and ask rather than
  silently substituting another.
- Keep **one measured iteration at a time**. Do not run concurrent coding
  workers against the same machine while a benchmark is measuring: compiling,
  testing, or probing outside `run_iteration.py` still contends for cores,
  caches, and memory bandwidth.
- Pass generated worker briefs unedited to `delegate_task` (`mode: "async"`)
  with **`isolation: "shared"`**. Never use T3 `isolation: "worktree"` for
  iteration workers — `autoopt.py new --brief` creates and manages its own
  `autoopt/<id>` worktree from `repo.git`. Confirm the delegate can write to
  `$WORK`.
- Use cross-family parallelism for **read-only** work: parallel idea-mining
  scouts (see `references/idea-miner.md`, *Cross-family mining scouts*) and
  independent pre-ship review (see `references/step5-ship.md`, *Independent
  cross-family review*).
