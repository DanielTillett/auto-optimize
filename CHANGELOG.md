# Changelog

## [Unreleased]

What this fork adds to 2.0.0. Its installer chooses another agent's folder with
`--host codex` or `--host gemini`, where 2.0.0 has `--agents`.

### Added

- `autoopt.py recheck WORK` says whether a shipped winner's gain still holds.
  It runs the search's compare and paired timing on the original and on the
  code as it is now, and changes neither the search's records nor the code.

### Fixed

- A kill that comes just as a benchmark starts stops it too.
- When one of the runs `width` makes together fails, the others are stopped.
- The log of a stopped `--background` or `bg` job ends only once all that the
  job started has cleaned up.
- `ship.py post` sees a step of the winner's path that moved after the
  rehearsal also when an earlier step's branch cannot be read.
- A paired confirmation that was over its cap, hung or failed is made again on
  the next run, rather than kept as the iteration's verdict.
- `tradeoffs` and the dashboard ask for a retest of an iteration whose last
  measurement was interrupted, which `promote` already refused.

## [2.0.0]

The skill can be installed for Codex, Antigravity and Gemini CLI, a killed
command stops its benchmark, and many fixes keep a search from reusing results
that are out of date. It is a major version because commands and options were
removed (below).

A search in progress carries over, with two things done again once: an
iteration is promoted only after a full unit-test run under this version, and
the compare runs again (`check --id`) against newly cached A0 outputs. If the
search accepted a harness change under 1.0.0, A0 and the root are measured
again first.

### Removed

- The checker library: `autoopt.py checkers`, `prove --id`, and the
  `--checker` and `--checker-row` options of `finish`. The task's compare made
  it unnecessary. A check later iterations need goes in `tools/`; those already
  registered stay under `tools/checkers/`, run by hand. Thanks @rpinho for the
  fixes to its proofs (#36) and its rebuilds (#40)!
- Staged runs: `init --staged` and `--confirm-runs`, and the runner's
  `--confirm-runs` and `--stage`. An iteration runs `runs_per_iteration` seeds,
  and a search made with two counts runs the deeper one. Thanks @rpinho for the
  fix to resuming an interrupted confirmation (#27)!
- `brief --gpus`. A brief names the recorded `gpu_command`, and `brief` refuses
  a GPU search that has none. On a machine with no allocator, record `env
  CUDA_VISIBLE_DEVICES=<index>`.

### Changed

- The interview asks only what has no safe default and shows every other
  setting as one list to accept or edit.
- `autoopt.py busy` goes on beside other jobs when at least twice the cores the
  search's runs use are idle. It stopped to ask about any process above 110% of
  one core.
- More refusals name the section to read or the fix, and the runner's `keep: …
  not promoted` line gives the whole reason `promote` refused.
- Briefs and the miner's prompt leave out settings only the scripts read.
- `references/step2-baseline.md` is split: the task's checks are in
  `references/step2-checks.md`, and concurrency, busy machines and GPU leases in
  `references/machine.md`.

### Other agents and the installer

- `--agents`, on every `auto-optimize` command, installs into and looks in
  `~/.agents/skills/` or a project's `.agents/skills/`, which Codex,
  Antigravity and Gemini CLI read. `references/hosts.md` covers what differs in
  each agent, and `subagent_model` takes `inherit`, the session's own model
  (#14, #46). Thanks @wfondrie and @DanielTillett!
- `auto-optimize install` and `uninstall` need `--force` for a folder whose
  `.install.json` the installer did not write for that skill. Any file of that
  name let them replace or remove the folder (#56). Thanks @DanielTillett!

### Promotion and shipping

- `promote` refuses an iteration whose branch has moved past the measured
  commit, which could make untimed code the root (#29). Thanks @rpinho!
- `promote` requires a compare, a full unit-test pass and gates that hold under
  the current settings, and shipping checks the compare and the gates as well.
  A pass earned before `config --set` changed them was still accepted (#20,
  #22, #24, #44). Thanks @rpinho!
- `end` refuses a winner that failed or that shipping would refuse, before it
  writes or deletes anything. A search that has already ended may need one
  `autoopt.py check --id <winner>` before it ships (#30, #44). Thanks @rpinho!
- `promote` checks the gates before the tests and the compare, so one re-run
  answers all three after a gate changes, and promoting the current root again
  changes nothing (#44).
- `ship.py apply` changes only the executable bit of a file's permissions. A
  change of mode alone was skipped, and a private script (`0700`) came back
  readable by everyone (#32). Thanks @rpinho!
- The optimization PR includes the paired timing of a winner promoted after
  `end` (#31). Thanks @rpinho!

### Running iterations

- A `kill` of the runner, `autoopt.py`, `check_seeding.py`, `paired.py` or
  `cold.py`, or of the pid that `--background` and `bg` print, stops the
  benchmark it runs, and so does closing its terminal. The benchmark went on
  running, on the GPU too. Under a GPU lease, a `kill -9` of the waiting command
  also stops the run. Ctrl-C does the same in `prove`, `width`, `profile` and
  the paired and first-call timings (#60). Thanks @DanielTillett!
- A command started again under `gpu_command` exits with its own code. An
  allocator that exits 0 hid a failed `final` (#60), and `check_seeding.py`
  reported a WARNING or FAIL as a refusal (#16). Thanks @DanielTillett and
  @rpinho!
- These take the GPU lease, which each could run without: `check --id` (#57),
  runs that `--runs` adds and a first-call check added since (#56), A0's compare
  outputs, and a compare or the unit tests on saved runs. `--runs` below 1 is refused. Thanks @DanielTillett!
- A stored run is reused only when it finished successfully. A benchmark that
  wrote `metrics.json` and then failed could set a false frontier (#19). Thanks
  @rpinho!
- A stored run is measured again when a harness file has changed since. Until
  then its result is off the frontier, and `run_iteration.py`, `brief`, `new`,
  `promote` and `end` refuse to compare with it (#26, #50). Thanks @rpinho and
  @Paradoxicaly!
- A0's compare outputs are cached again when A0's commit or an accepted harness
  file changes (#25, #42). Thanks @rpinho!
- A run fails when its objective or a gate is a boolean, NaN or Infinity, or
  when `gates` or `observers` is not an object; a gate's `threshold` and `tol`
  must be finite. `false` was read as 0, and an infinite tolerance passed every
  value (#10, #38). Thanks @rpinho!
- The first-call check is measured again when its command changes or it failed,
  and stops at `timeout_seconds`; a probe that hung held up the search (#23,
  #35, #44). Thanks @rpinho!
- External validation is recorded against the round its iteration closed, and a
  validator that crashes is no longer recorded with an earlier result (#21,
  #28). Thanks @rpinho!
- `ended.md` carries the winner's external validation, and `stages.py next`
  asks before ending on one that failed, even under `after.stop=auto`. The
  compare's edge cases now name NaN, shifted values, line endings and
  separators inside fields (#11). Thanks @rpinho!
- The worst value reported for a `<` or `>` gate is the one closest to failing.
  It was the one furthest from it; whether the gate passed was right (#15).
  Thanks @rpinho!
- A compare that writes under `checks/` is refused with the reason (#44).
- `status --resume` lists an iteration that was briefed but never started. It
  held the only slot, and the next session was not told of it (#14). Thanks
  @wfondrie!

### Proofs and setup

- `prove` stops when A0 itself fails a gate or the compare, and clears the
  output of the proof before it. A proof could finish on a broken baseline, or
  pass on files an earlier one left (#34, #37, #39, #41). Thanks @rpinho!
- Profile trees are built again, from a clean export, when `checks.build`
  changes (#40). Thanks @rpinho!
- `config --set`, the `keep` block, and `init`'s `--floor` and `--after` refuse
  `nan` and `inf`. A `keep.band_k` of `nan` kept nothing (#56). Thanks
  @DanielTillett!
- The setup prompt lists the code of a plain search. The setup subagent was
  told `(no source files found)`.
- The idea miner follows the user's *Portability* and *Off limits* answers,
  which its own instructions contradicted.
- `spec.md` no longer puts every `config --set` change down to the
  orchestrator.

### Timing

- `paired.py` decides better or worse by which side won more pairs. When most
  pairs tied, a version that won every other pair was called worse (#13).
  Thanks @rpinho!
- Probe timings such as `1.e+02` are read whole, not as their exponent, and a
  non-finite timing is an error (#17, #18). Thanks @rpinho!

## [1.0.0]

The first release: `auto-optimize-code`, a Claude Code skill that searches
for a faster, leaner or smaller implementation of code by running many small
measured experiments and keeping what survives; a Claude Code plugin that
carries it; and `auto-optimize`, a command that installs it. It runs on
Linux with Python 3.9 or later, and the skill's scripts use only the
standard library.

### Installation

- The skill is one self-contained folder, `skills/auto-optimize-code/`, with
  its own `LICENSE` and `VERSION`.
- The repository is a Claude Code plugin and its own marketplace:
  `/plugin marketplace add jmschrei/auto-optimize`, then
  `/plugin install auto-optimize@auto-optimize`.
- `uvx auto-optimize install` installs the skill without a clone: into
  `~/.claude/skills/` (`$CLAUDE_CONFIG_DIR/skills/` when set), a project's
  `.claude/skills/` with `--project`, or any folder with `-d`, copied or, with
  `--symlink`, linked. It replaces only a copy it made itself unless given
  `--force`, and a failed install leaves the previous copy in place.
- `auto-optimize uninstall` removes a copy the installer made; `list` shows
  every copy Claude Code would load (user, project and plugin) and warns when
  the skill is installed twice; `path` prints the installed folder; `doctor`
  checks Linux, `python3`, git, tar and the dashboard's optional modules in
  the `python3` the skill runs.

### The search

- **Interview (step 0).** The number to improve and its direction; what must
  not change and how strictly (bitwise, a tolerance or a correlation); what
  to record without optimizing; runs per iteration; GPUs and the allocator
  command; the iteration subagents' model; the budget; and where the search
  lives. Every answer, and each default taken, goes into `spec.md`, which
  every subagent reads.
- **Repository mode.** A copy of a git repository is searched, optionally
  after step 1 writes a new unit-test suite for it and records the bugs that
  suite finds. The original is never written to during the search.
- **Setup (step 2).** A setup subagent writes the benchmark, checks that the
  seed controls what it should, proves that each gate catches a planted
  fault, measures whether runs at once disturb each other, and runs the
  baseline, A0.
- **Rounds (step 3).** An idea miner reads the profile and writes ideas by
  category. An orchestrator subagent briefs one iteration subagent per idea,
  each in its own git worktree forked from the current root, and the miner
  refills the ideas as they run out.
- **Measurement and the keep rule.** `run_iteration.py` measures each
  iteration over several seeded runs and judges it against its gates. A
  change is kept when its median beats its parent's by more than the noise
  band (`keep.band_k`, `keep.min_gain_pct`), or by a rule written in the
  user's words (`promote=orchestrator`), and a kept change becomes the root
  the next ideas build on. The package's own tests can gate every iteration
  (`tests.command`), and an external validation can run once a round on
  inputs the search never measures. Observers record other measures, such
  as peak memory, the first call or tiny and very large inputs, without
  deciding anything.
- **Budgets.** A number of iterations (`after.budget_iterations`), idea-miner
  stages (`after.budget_stages`) or wall-clock hours (`after.budget_hours`).
- **The end (step 4).** The winner is timed against A0 in alternating,
  separate processes, and `ended.md` gives the medians from A0 to the
  winner, each gate's status and the paired verdict. A search can be
  reopened with `end --reopen`.
- **Shipping (step 5).** The skill asks how to ship the winner and writes
  nothing before the user approves a preview: the winner's files written
  back where they were copied from (`ship.py apply`), a branch in the
  original repository with one commit per kept change (`ship.py branch`), or
  GitHub documents (the optimization PR, the unit-test PR and the bug
  report), drafted from the search's own measurements, rendered together by
  `ship.py rehearse` and posted by `ship.py post` only as the batch the user
  reviewed. A fork is used for a repository the user cannot push to
  (`after.pr_remote`, `after.pr_head_owner`).
- **Finish (step 6).** The winner is copied out with a final report, and the
  disk is reclaimed on the user's word.
- **Resuming.** Everything a search needs is on disk: `NOTES.md` and
  `stages.py` give the six stages and the next move, and a new session
  resumes from there.
- **Reading a search.** Read-only commands answer questions about it:
  `autoopt.py status`; `table`, every iteration filtered, sorted and cut as
  text, TSV or JSON; `show`, one iteration on one screen; `path`, the kept
  changes from A0 to the winner; and `tokens`, what the search's agents
  spent.
- **The machine.** Busy checks read the CPUs' idle share from `/proc/stat`
  (`busy_percent` sets when another process counts as busy), and GPU runs
  start under the configured allocator (`gpu_command`).
- **Records.** `config.json`, `state.json`, `result.json` and `ended.json`
  carry `schema_version` 1, and `config.json` records the skill that made the
  search.

### Dashboard

- A live dashboard in a JupyterLab notebook, `<work>/dashboard.ipynb`: the
  objective by iteration with the frontier, the search tree, every run, the
  GPUs and running processes, and each iteration's code change against its
  parent and its README, opened from the charts and the tree.
- `final/dashboard.html`, a self-contained snapshot written when the search
  ends, which opens in any browser (`autoopt_monitor.py --export`).

### Documentation and examples

- The README walks through a real search on `examples/one-hot/`, a one-hot
  encoder made 1,070 times faster, with screenshots in `docs/walkthrough/`
  and its dashboard online.
- `examples/fasta-stats/` (a command-line tool, output byte-identical),
  `examples/kmer-memory/` (peak memory as the objective, time observed) and
  `examples/smooth-coverage/` (a 1e-9 tolerance gate) are shorter searches,
  each with its prompt, its dashboard at the end and what it found.
- `references/extending.md` lists every setting, environment variable and
  code hook; `references/reading-a-search.md` maps questions about a search
  to the commands that answer them; `references/glossary.md` defines the
  terms.
