# Changelog

## [Unreleased]

Corrections to how a search reuses earlier results, contributed by @rpinho. A
search in progress carries over, with two things done again once: an iteration
is promoted only after a full unit-test run under this version, and the compare
runs again (`check --id`) against newly cached A0 outputs.

### Removed

- The checker library: `autoopt.py checkers`, `prove --id`, and the
  `--checker` and `--checker-row` options of `finish`. Each iteration spent
  time registering and proving a checker that the task's compare made
  unnecessary. A check later iterations need goes in `tools/`, and the ones a
  search already registered stay under `tools/checkers/`, run by hand. Thanks
  @rpinho for the fixes to its proofs (#36) and its rebuilds (#40)!
- Staged runs: `init --staged` and `--confirm-runs`, and the runner's
  `--confirm-runs` and `--stage`. An iteration runs `runs_per_iteration` seeds.
  A search made with two counts runs the deeper one, `confirm_runs`, which its
  baseline ran. Thanks @rpinho for the fix to resuming an interrupted
  confirmation (#27)! The screening depth from #44 goes with them.

- `brief --gpus`. A brief names the recorded `gpu_command`, without which
  setup already refused to finish a GPU search, and `brief` refuses a GPU
  search that has none. On a machine with no allocator, record `env
  CUDA_VISIBLE_DEVICES=<index>`.

### Changed

- The interview asks only what has no safe default (the objective, the run it
  is measured on, the gates, the thread count, the GPU command, new unit tests
  and the budget) and shows every other setting as one list to accept or edit.
- More refusals name the section to read or the fix, and
  `references/symptoms.md` no longer lists those.
- The runner's `keep: … not promoted` line gives the whole reason `promote`
  refused, on one line. It gave the last line of it, which for a failed
  preflight was one item of the list.
- `references/step2-baseline.md` is split: the task's checks are in
  `references/step2-checks.md`, and concurrency, busy machines and GPU leases in
  `references/machine.md`.
- Briefs and the miner's prompt leave out changes to `checks.*`, `after.*` and
  `loop_handback`, which only the scripts read. They filled the rules section
  of every brief.
- `autoopt.py busy` goes on beside other jobs when at least twice the cores the
  search's runs use are idle. It stopped to ask about any process above 110% of
  one core, on a machine with 256 of them.

### Other agents

- `--agents`, on every `auto-optimize` command, installs into and looks in
  `~/.agents/skills/` or a project's `.agents/skills/`, which Codex,
  Antigravity and Gemini CLI read. `references/hosts.md` names each agent's
  tools and says how the main session runs the rounds where a subagent cannot
  spawn its own, and `subagent_model` takes `inherit`, the session's own model.
  Nothing changes in Claude Code (#14, #46). Thanks @wfondrie and
  @DanielTillett!
- `auto-optimize install` and `uninstall` need `--force` for a folder whose
  `.install.json` the installer did not write for that skill. Any file of that
  name let them replace or remove the folder (#56). Thanks @DanielTillett!

### Promotion and shipping

- `promote` refuses an iteration whose branch has moved past the commit that
  was measured. Code committed after the measurement could become the root
  without ever being timed (#29). Thanks @rpinho!
- `promote` requires a compare that passed for this commit on the current
  inputs, a full unit-test pass under the current test settings, and stored
  runs that meet the current numeric gates; shipping checks the gates as well.
  A pass earned before `config --set` changed the compare, the tests or a
  threshold was still accepted (#20, #22, #24). Thanks @rpinho!
- `end --id` refuses an iteration that failed. It was recorded as the winner
  and the other checkouts pruned before shipping refused it (#30). Thanks
  @rpinho!
- `ship.py apply` writes the executable bit where the change moved it and
  leaves every other permission alone. A change of mode alone was reported as
  applied already, and a changed script that was private (`0700`) came back
  readable by everyone (`0755`) (#32). Thanks @rpinho!
- The optimization PR's tables take the paired timing from `final.json` when
  it is the shipped winner's, so a winner promoted after `end` has its timing
  in the PR instead of none (#31). Thanks @rpinho!
- `end` refuses a winner that shipping would refuse, before it writes or
  deletes anything, and shipping also requires a compare that passed on the
  current inputs. A search that has already ended may need one
  `autoopt.py check --id <winner>` before it ships (#44).
- `promote` checks the gates before the tests and the compare, so one plain
  re-run answers all three after a gate changes, and promoting the current root
  again changes nothing whatever the settings (#44).

### Running iterations

- A `kill` of the runner, of `check`, `end`, `final`, `promote`, `profile`,
  `prove`, `validate`, `width` or `check_seeding.py`, or of the pid that
  `--background` and `bg` print, stops the benchmark it runs, also while the
  command waits for its GPU lease. The benchmark has a session of its own, and
  went on running, on the GPU too. A log in the background still ends
  `exit <code>`. Ctrl-C now stops the benchmark in `prove`, `width`, `profile`
  and the paired and first-call timings. When one of the runs `width` makes
  together fails, the others are stopped too.
- A command started again under `gpu_command` exits with its own code. It took
  the allocator's, so one that exits 0 hid a failed `final`.
- A stored run is reused only when it finished successfully. A benchmark that
  wrote `metrics.json` and then failed was counted as a good run on the next
  attempt, and could set a false frontier (#19). Thanks @rpinho!
- A run fails when its objective or a gate is a boolean, NaN or Infinity, or
  when `gates` or `observers` is not an object; a gate's `threshold` and `tol`
  must be finite. `false` was read as 0, and an infinite tolerance passed every
  value. The dashboard's JSON writes a non-finite number as null (#10, #38).
  Thanks @rpinho!
- A0's compare outputs are cached again when A0's commit or an accepted
  harness file changes, and iterations are compared against the new ones
  (#25, #42). Thanks @rpinho!
- The first-call check is measured again when its command changes, and stops
  at `timeout_seconds`; a probe that hung held up the search (#23, #35).
  Thanks @rpinho!
- External validation is recorded against the round its iteration closed, also
  when another iteration is promoted meanwhile, and a validator that crashes
  is no longer recorded with an earlier run's result (#21, #28). Thanks
  @rpinho!
- `ended.md` carries the winner's external validation, and `stages.py next`
  asks before ending on one that failed, even under `after.stop=auto`. A search
  could end without mentioning it. The compare's edge cases now name NaN,
  shifted values, line endings and separators inside fields (#11). Thanks
  @rpinho!
- The worst value reported for a `<` or `>` gate is the one closest to failing.
  It was the one furthest from it; whether the gate passed was right (#15).
  Thanks @rpinho!
- A first-call check that failed is measured again on the next run, so raising
  `timeout_seconds` takes effect (#44).
- `check --id` takes the GPU lease: it runs the iteration's code, and ran it
  without one (#57). Thanks @DanielTillett!
- Caching A0's compare outputs takes the GPU lease, in the runner and in
  `check --reference`, and so do a compare or the unit tests on saved runs.
  Each ran without one.
- A compare that writes under `checks/` is refused with the reason. Each write
  made every stored compare out of date (#44).
- `status --resume` lists an iteration that was briefed but never started, with
  the command that prints its prompt. A session that stopped between the two
  left a brief that held the only slot, and the next session was not told of
  it (#14). Thanks @wfondrie!
- A stored run is measured again when a harness file has changed since. After
  `harness --accept` a resumed iteration kept the score of the old input. A
  result from before the change is off the frontier, and `run_iteration.py`,
  `brief`, `new`, `promote` and `end` refuse to compare with it, until it is
  measured again. A search in progress carries over, unless it accepted a
  harness change under an earlier version: then A0 and the root are measured
  again first (#26, #50). Thanks @rpinho and @Paradoxicaly!
- A run that `--runs` adds past `runs_per_iteration` takes the GPU lease. With
  the configured runs already saved, it ran without one, as did a first-call
  check added since. `--runs` below 1 is refused (#56). Thanks
  @DanielTillett!

### Proofs and setup

- The setup prompt lists the code of a plain search. `init --copy` leaves the
  files uncommitted until A0 runs, and only committed files were listed, so the
  setup subagent was told `(no source files found)`.
- The idea miner follows the user's *Portability* and *Off limits* answers. It
  was told to drop ideas specific to one OS even when the user allowed them,
  and to allow compiler hints even when the user ruled them out.
- A setting changed with `config --set` is recorded in `spec.md` without naming
  who changed it. Every change was put down to the orchestrator, including the
  setup subagent's and the main session's.
- `config --set` and the `keep` block refuse `nan` and `inf`. A
  `keep.min_gain_pct` of `nan` was taken and set no minimum, and a
  `keep.band_k` of `nan` kept nothing (#56). Thanks @DanielTillett!
- `init` refuses `nan` and `inf` for `--floor` and in `--after`.
- `prove` stops when A0 itself fails a gate or the compare, and clears the
  output of the proof before it. A proof could finish on a broken baseline, or
  pass on files an earlier one left (#34, #37, #39, #41). Thanks @rpinho!
- Profile trees are built again when `checks.build` changes, from
  a clean export (#40). Thanks @rpinho!
- `check_seeding.py` started again under `gpu_command` exits with its own
  verdict and keeps its log whole. A WARNING or FAIL came back as exit 3, a
  refusal (#16). Thanks @rpinho!

### Timing

- `paired.py` decides better or worse by which side won more pairs. When most
  pairs tied, the median difference was 0 and a version that won every other
  pair was called worse (#13). Thanks @rpinho!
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
