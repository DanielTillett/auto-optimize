# Step 2 — the setup subagent: the benchmark and the baseline

You are the setup subagent. You do step 2; the idea miner starts when you are
done, because it prices ideas against the profile you write after the baseline,
and the orchestrator briefs the first iteration once it has reported.
Your prompt lists A0's code and the harness, file by file, and the usage line
of each subcommand this file has you run: read a `--help` only for a flag its
line does not explain.
Your prompt (`autoopt.py setup`) gives `AO`, `WORK`, the mode, the command
`init` recorded and the rules from `spec.md`, which bind you as much as this
file does. A term you do not know is in `references/glossary.md`; read it for
that only.

**Scratch goes in a new directory under `setup/`**, `mktemp -d
$WORK/autooptimize/setup/scratch.XXXX`, never in a folder of a fixed name
elsewhere, such as a scratchpad: another search or test may already hold one
of that name, and its files get overwritten.

**Keep notes as you go** in `$WORK/autooptimize/setup/notes.md`: each item
below as it is done, and each proof's numbers. A subagent that continues
after you, once you stop on a question or die, starts from them. Append each
note in the same call as the work it records (`<command> && cat >> $N
<<'EOF' … EOF`), or beside the next command, never in a call of its own: a
call re-reads your whole context.

**Use `wait` for anything over four minutes** (`SKILL.md`).
`run_iteration.py`, `width` and `prove` take `--background`, which detaches
them and prints the log to wait on (`width` under a `gpu_command` goes through
`bg` instead: `references/machine.md`, *GPU leases*); anything else:

```bash
(<command>; echo "exit $?") > $WORK/autooptimize/setup/<name>.log 2>&1 &
python3 $AO/autoopt.py wait $WORK/autooptimize/setup/<name>.log
```

`check_seeding.py` on A0, `prove` and `width` write their own logs in
`setup/` (`seeding.log`, `prove-gates.log`, `prove-compare.log`,
`width.log`), each ending `exit <code>`: your notes cite them, and need no
redirection of your own.

## In this order

1. Write the benchmark (*What the script must do*), and put what one run
   does on `spec.md`'s *Benchmark* line, which every brief quotes so no
   iteration reads the harness for it: the entry point, the call into the
   code under test with its arguments, the inputs and their sizes, and what
   is timed and what is not (`autoopt.py spec $WORK --set Benchmark
   '<text>'`).
2. When a gate compares against the baseline's output, wire up its reference
   (*A gate that compares against the baseline's output*).
3. When parsing the inputs takes longer than the timed work, parse them once
   (*Parse the inputs once*).
4. Check the seeding with `check_seeding.py` (*Seeding*), then, for a speed
   search, time the code's documented speed options against its defaults
   (*Documented speed options*).
5. Prove each gate on three kinds of change, and compute any tolerance from
   data (*Prove the gate*, *Compute a numeric tolerance against real data*).
   Write the values on `spec.md`'s *Gate proof* line (`autoopt.py spec`).
6. For a speed or memory search, write the task's checks and prove them
   (`references/step2-checks.md`, *Write the checks*).
7. For a CPU benchmark, measure how many concurrent runs the benchmark
   tolerates and write the verdict on *Width measured* (`autoopt.py width
   --write`; `references/machine.md`, *Measure what concurrency does to the
   objective*); for a GPU benchmark, write "one run per GPU".
8. Check that the machine is quiet with `autoopt.py busy`
   (`references/machine.md`, *Check the machine is quiet*).
9. Run the baseline on its own GPUs (`references/machine.md`, *GPU leases*)
   and check its report (*Running the baseline*).
10. Seed the knowledge ledger and write A0's README (*After the baseline*).
11. Close step 2 and report (*Closing step 2*).

`run_iteration.py` refuses the baseline until items 1, 5 and 7 (*Benchmark*,
*Gate proof*, *Width measured*) are on `spec.md`.

## Decisions that are the user's

You cannot ask the user. When step 2 reaches one of these, run `python3
$AO/autoopt.py setup $WORK --ask "<the question and the options>" --recommend
"<the answer you recommend>"` and write it in your notes. Under
`after.setup_questions=recommended` (the user's word at step 0) it prints
`taken without asking`: go on with that answer; `setup --done` lists it for
the user. Otherwise it waits: **first do every step that does not depend on
the answer**, `--ask` what else those steps reach (each joins the one stop),
then put all of them in your report and stop once:

- a numeric tolerance: both error distributions, and where the threshold
  would sit (*Compute a numeric tolerance against real data*);
- a width narrower than the runs at once in the plan (`gpus_per_agent`;
  `references/machine.md`, *Measure what concurrency does to the objective*);
- a busy machine before the baseline (`references/machine.md`, *Check the
  machine is quiet*);
- a documented option that beats the defaults by more than 10% (*Documented
  speed options*).

Any other choice this skill gives the user before the baseline goes the same
way: unit tests that fail on unmodified code, a baseline that sits on its own
gate, a seed spread as large as the hoped-for gain, a plan whose cost runs to
a week. The answer is recorded in `spec.md` and comes back as a message, or as
the prompt of a subagent that continues from your notes.

## What the script must do

1. Take `--seed` and `--out`, and use the seed for every source of
   randomness it has.
2. Run from inside its own iteration directory, writing only into `--out`.
3. Write `<out>/metrics.json` meeting the contract in `references/layout.md`,
   *metrics.json — the contract every benchmark meets*:
   `objective`, every configured gate and every observer.
4. Exit non-zero if it could not produce a number. A bad objective is data; a
   crash is a failure, and the runner has to tell them apart.

It goes in the baseline worktree, where `init --copy` may already have put
it; in repository mode, in `harness/` (`references/repo-mode.md`, *Setting it
up*). It may be
several files; the whole directory is what gets forked.

**Relative paths to data break it quietly.** The script runs with its
iteration directory as the working directory, so `../data/input.h5` resolves
somewhere different in every iteration. Use absolute paths for anything
outside the iteration.

**So does writing outside `--out`.** A script that writes `./cache.bin`
or appends to a shared log collides with the iterations running beside it,
and the collision shows up as a failure in an unrelated iteration.

**So does a seed that changes nothing** (*Seeding*, below).

## Timing, when the objective or a gate is speed

- Warm up before timing, on the benchmark's full input. The first call
  compiles kernels and allocates; a small warmup leaves the timed call as the
  first large one (`references/measuring.md`, *A cached compile can outlive
  the edit*).
- `torch.cuda.synchronize()` before reading the clock at each end, or the
  timing measures the launch of the work rather than the work.
- Say which device and which batch shape in the README.
- Choosing between variants, profiling the root and reading generated code:
  `references/measuring.md`.

### One run is a warmup and one timed call

**The run does not take a median; the runner does.** A run warms up, times
the thing once, and writes that number as `objective`; the iteration's
`runs_per_iteration` runs give it its median. A `for _ in range(N)` around
the timed call is a second median over the same machine noise, and its cost
multiplies:

| Inner calls | 5 runs | 10 runs |
|---|---|---|
| 1 | 10 calls | 20 |
| 5 | 30 calls | 60 |
| 200 | 1005 calls | 2010 |

The warmup is one of those calls, which is why the first row is not 5 and 10.

**The exception is a call too short to time alone.** Under about 10 ms, clock
resolution and one scheduling hiccup are a large share of the measurement, and
an inner repeat is part of making it. Then:

- Say the repeat count in the metric's name or the README, so nobody reads a
  per-call number as a per-batch one.
- Keep `inner x runs_per_iteration` in mind: 200 inner calls of a 10 ms
  forward pass is 2 s, and 200 calls of anything that takes a second is not.
- Put the within-run spread in an observer, so a machine that got busy
  mid-run is visible rather than averaged away.

A latency **gate** on one short call beside an objective timed over the
whole input is the usual case for an inner loop, as in the skeleton
at the end.

## A gate that compares against the baseline's output

The snippet compares arrays. For a dict, a list or a string, store the
reference as canonical JSON, count the entries that differ, and use the
order rule the user chose at step 0.

The reference is written once, during the baseline, to `autooptimize/reference/`,
outside every iteration: a forked copy would let each iteration compare
against itself. **Only A0 writes it**, and any other iteration that finds it
missing fails. Otherwise a lost reference, or an iteration run before the
baseline, writes its own output as the reference and passes against itself.

```python
parser.add_argument('--iteration', required=True)     # {iteration} in the command
...
# One file per seed: run i is compared with the baseline's run i, since a
# seed that changes the input or the initialization changes the output.
reference = os.path.join(os.environ['AUTOOPT_REF'],
	'baseline_predictions.seed-{}.npy'.format(args.seed))

if os.path.basename(os.path.normpath(args.iteration)) == '0':
	numpy.save(reference, predictions)
elif not os.path.exists(reference):
	sys.exit('no reference for seed {} at {}: run the baseline on this '
		'seed'.format(args.seed, reference))

expected = numpy.load(reference)
metrics['gates']['max_abs_diff_vs_base'] = float(
	numpy.abs(predictions - expected).max())
```

Pass the directory in through the command as an absolute path, for the same
reason the data paths are absolute:

```bash
python3 $AO/autoopt.py init $WORK … \
	--command "AUTOOPT_REF=$WORK/autooptimize/reference python3 bench.py --iteration {iteration} --seed {seed} --out {out}"
```

`init` ran at step 0: when the benchmark needs the reference path or another
flag the recorded command lacks, set it with `autoopt.py config $WORK --set
command="…" --reason "…"`, which is accepted until A0 has run.
A `$WORK` holding a space needs single quotes of its own inside the double
quotes (`AUTOOPT_REF='…/autooptimize/reference'`). `{iteration}` is the
iteration's absolute directory in both modes. Placeholder rules:
`references/layout.md`, *config.json*.

A raised `runs_per_iteration` hits the missing-reference exit: seeds past
A0's runs have no reference until A0 runs them. `run_iteration.py` on
`iterations/0`, without `--rerun`, runs only the seeds it lacks.

## Parse the inputs once

Every run, and every process a paired or cold-compile check starts, pays the
benchmark's setup. A paired check starts dozens of processes, so a parse
slower than the timed work dominates its cost. Parse once into
`autooptimize/reference/`, in a binary form that loads in milliseconds, and
have the benchmark and every probe load that:

```python
# once, before the baseline: AUTOOPT_REF=$WORK/autooptimize/reference python3 parse_once.py
import os, numpy
arrays = parse_input_file('inputs.txt')                   # the slow parser
numpy.savez(os.path.join(os.environ['AUTOOPT_REF'], 'inputs.npz'), *arrays)

# in bench.py and in every probe
with numpy.load(os.path.join(os.environ['AUTOOPT_REF'], 'inputs.npz')) as data:
	arrays = [data['arr_{}'.format(i)] for i in range(len(data.files))]
```

Check the loaded arrays are byte-identical to what the parser returns
(`tobytes()` on each, and the dtype and memory layout), since a layout change
can change which compiled code runs. The runner and `autoopt.py final` pass
a registered check no environment, so a check that loads them carries
`AUTOOPT_REF=$WORK/autooptimize/reference` at the front of its command
(`references/step2-checks.md`, *Write the checks*); a probe run by hand with `paired.py` takes `--env
AUTOOPT_REF=…`.

## Seeding

Two properties have to hold:

1. **Within an iteration, the runs differ.** That is what the median averages
   and what the noise band measures.
2. **Across iterations, the seeds are the same.** The runner guarantees it: run
   *i* uses `seed_base + i`, so every iteration runs seeds 0 to 4 at the
   default count, and a difference between two iterations is the idea
   rather than the draw.

Take every seed from `--seed`, and **give the input its own stream, separate
from any randomness the code under test draws**:

```python
seed = args.seed

random.seed(seed)
numpy.random.seed(seed)
input_rng = numpy.random.default_rng(seed)               # the input: sizes, order, sampling
code_rng = numpy.random.default_rng(seed + 1_000_000)    # handed to the code under test
```

The separate stream keeps property 2 through a change to the code. Drawn from
one stream, an implementation that takes one more value (a random pivot, a
sampled subset) shifts every later draw, and the run does not see the input
the baseline saw at that seed: the seeds match and the input does not, which
looks like a real effect.

Worker processes or threads that draw random numbers each need a seed derived
from `seed`, or they draw from entropy. Anything with a `random_state=`
argument takes `seed`, never a literal.

Do **not** reach for `torch.use_deterministic_algorithms(True)`. It changes
which kernels run, so a latency measures something other than the code in
production, and a gate on numeric output becomes a gate on the deterministic
kernels.

### Check it before spending the baseline

```bash
python3 $AO/check_seeding.py $WORK/autooptimize/iterations/0
```

It reads the benchmark for unseeded randomness and seeding calls handed a
literal, then runs it twice on one seed and twice more on others, and reports
the **same-seed spread** and the **between-seed spread**. It runs A0's own
code, so a gate against the baseline's output has its reference written
early; the baseline rewrites it.

| Exit | Verdict | Do |
|---|---|---|
| 0 | OK: the same seed reproduces, or its spread is small next to the between-seed spread (also every `--scan-only`) | go on |
| 1 | WARNING: repeating a seed moves the objective by half or more of what changing it does | something unseedable runs: GPU nondeterminism, `SystemRandom`, a worker seeded from entropy. Fix it, or record it in `spec.md`; it widens the noise band |
| 2 | FAIL: different seeds gave identical answers | the seed never reaches the randomness, so the runs are one number repeated. Fix it before anything runs |
| 3 | refused or could not run: bad arguments, no GPU lease, a run failed | read the message |

Both spreads come from a handful of runs; re-run with `--repeats 5 --others 5`
before believing a borderline answer. `--scan-only` reads the source and runs
nothing.

**On a deterministic benchmark the verdict is about machine noise.** A timing
harness with a fixed input has a seed that varies nothing, so both spreads are
noise and which is larger is chance. That is harmless, since the noise band
comes from the runs' own spread, but say so in the README. Better, make the
seed do real work: having it choose the subset or the order turns the runs
into independent repeats and makes a bitwise gate cover several inputs.

## Documented speed options

For a speed search, before the gates are proven. The benchmark times the call
at its defaults, and a documented option may already give most of what the search
will find (a parallel flag, `n_jobs`, a cache, a batch size, a faster
variant). List the options of the entry point the benchmark calls from its
docstrings, README and `--help` (`grep -n -i 'parallel\|n_jobs\|thread\|cache\|fast\|batch'`).
Time each one on A0 with the harness's own call sequence, one option at a
time, the thread count fixed, three runs in separate processes, and compare
its outputs with the defaults' under the gate's rule. Write one table in
`setup/notes.md`: option, seconds, ratio to the defaults, outputs equal to
the defaults' (yes or no).

- **No option moves the objective by more than 10%** (the noise band is not
  measured yet): write that sentence in the notes and go on.
- **One does:** add a `[harness]` ledger entry for it (option, ratio, outputs
  equal or not) so the miner and the iterations do not rediscover it, then
  `setup --ask`: "option X takes N s against M s at the defaults, outputs equal
  (or not); keep the objective at the defaults, or time with X on?" A search at
  the defaults whose best idea reproduces the option reports a gain users can
  already have; with X on, it starts from what users get with it. `setup
  --answer` records the answer in `spec.md`.

## Prove the gate

Before the baseline, write a change of each kind and check that every gate
calls it right.

| Kind | Should |
|---|---|
| unchanged code | pass, at exactly zero |
| a change the user considers acceptable: under a tolerance, a pure reordering of floating-point work; under a bitwise gate, a change that reorders work without changing any result bit, such as swapping two independent statements | pass |
| a genuinely lossy change | **fail** |

The third case passes by accident when the patch matches nothing, such as a
`str.replace` against lines that are not there, with a `print` claiming
success. **Assert that each edit landed**, then run.

`prove` runs the search's `command` as the runner fills it, against a
scratch reference: A0's code writes it (its `--iteration` ends in `0`), and
each copy compares against it. `AUTOOPT_REF` points at the scratch directory,
in the environment and in the command, so the real `reference/` is never
touched:

```bash
python3 $AO/autoopt.py prove $WORK --make same,reorder,lossy   # copies of A0's code under $WORK/setup/gateproof/
# edit each copy but same
python3 $AO/autoopt.py prove $WORK                             # every gate on A0 and on each copy
python3 $AO/autoopt.py spec $WORK --set 'Gate proof' '<the three values per gate>'
```

It runs `same` first and stops there when the unchanged copy does not pass:
the base differs from itself run to run (unseeded sampling, ids drawn from
the clock, thread order), and no fault copy is run until the gate ignores or
fixes what varies. It names a copy in which no file changed (`NO FILE
CHANGED`); check that the change in each other copy is the intended one.

## Compute a numeric tolerance against real data

A tolerance that sounds precise is often unreachable or meaningless, and only
data tells which. "p-values within 1e-12 relative" fails every reordering when
the p-value is `1 - CDF`: cancellation dominates the tail and many reference
values are exactly 0, so a pure `fastmath` reordering reaches a **relative**
difference of 0.286 at a worst **absolute** difference of 2.13e-14. That gate
has to be absolute, on a quantity bounded by 1.

**Generate the error distribution of a change the user considers acceptable
and of one they do not, and put the threshold between them.** Write both on
*Gate proof* and put the threshold to the user (*Decisions that are the
user's*) rather than choosing silently. The gap is often orders of magnitude.

- **An absolute tolerance on a bounded quantity is usually the honest one.**
  Relative error means nothing wherever the quantity is near zero.
- **Pair a numeric gate with an observer for the decision it feeds**, such as
  how many elements cross the significance threshold anybody applies. A
  change that moves that observer while passing the gate goes to the user.

- **The threshold holds for the data it was computed on.** Check it on the
  edge cases of `references/step2-checks.md` (*Write the checks*) too: an
  absolute one that fits values in [0, 1] can be out of reach at 1e7.

**A tolerance is a budget that iterations spend.** Each iteration's README
says how much of it the iteration used. An idea that spends most of it in one
step forces every later idea that needs room to fork from the baseline. Keep
two numbers apart: the headroom over the *current* error, and the room an idea
needs. "99.9% of the budget is unspent" is the first; narrowing float64 to
float32 can need orders of magnitude more than that.

## Running the baseline

```bash
python3 $AO/run_iteration.py $WORK/autooptimize/iterations/0
# add --background when it may pass four minutes, then wait on iterations/0/probe/runner.log
```

A0 runs `runs_per_iteration` runs, like every iteration: its median is the first frontier, and its spread across runs sets the noise band. Check
three things in its report; one that fails is a question for the user
(*Decisions that are the user's*):

1. **The objective moves across seeds, but not wildly.** A standard deviation
   of zero means the seed reaches nothing that varies. One as large as the
   hoped-for improvement means more runs per iteration, and that is cheapest
   to decide at this step.
2. **Every gate passes, with margin.** A baseline sitting on its own gate
   leaves no room: is the threshold right?
3. **One run's wall clock.** Multiply by the runs per iteration, the round
   size and the number of rounds. If the product is a week, the plan changes
   at this step: a smaller input, fewer runs per iteration, fewer thread counts.

In repository mode the unit tests MUST pass on A0 (`references/repo-mode.md`,
*Setting it up*, step 5).

## The price of the base

When A0 finishes, the runner prints what each later step that runs the base
costs, from A0's own seconds a run (`autoopt.py price $WORK` prints it again):
an iteration, the base's side of the paired timing at `end` and, in
repository mode, a re-measurement of the base outside the search. A line of an hour or more is marked `!`, and the paired
timing is marked when `end` would refuse it under `after.pair_cap_hours` (4).

With `floor` set (step 0), the table also says how many times A0 is above
it, marked under 20: a search can gain more than tenfold, and one that reaches
the floor stops there with nothing left to resolve.

With a marked line, ask the user before step 2 closes (`setup --ask`), with
the table: a smaller input for the timing probe (`checks.time`), the cap
raised, or the prices as they are; for the floor, a larger input. The objective's own input stays the user's.

With `workers` set, `setup --done` refuses while A0's runs never had that many
threads running at once (`result.json` `workers`): the count the task names
is not in effect, such as a launcher that failed to start and left one rank.

## After the baseline

Write A0's profile with `python3 $AO/autoopt.py profile $WORK --id A0`
(`iterations/0/profile.txt`; every later root gets one from `promote`). Then
write the first ledger entries in its format
(`references/shared-knowledge.md`) to `$WORK/autooptimize/setup/ledger.txt`:
the machine and toolchain (`[machine]`), what the harness measures and how
(`[harness]`), and the baseline's largest shares from that profile
(`[code:<subsystem>]`).

Write A0's notes the way every iteration does, in `iterations/0/notes.md`,
as `## ` sections in this order, each non-empty, with nothing before the
first: `## The idea`, what the baseline is; `## What happened`, its numbers in
words; `## Notes and failures`, anything surprising in the setup; `## What to
try next`, "the idea miner's stages in `ideas.md`". Then one call writes the
README and appends the entries:

```bash
python3 $AO/autoopt.py finish $WORK --id A0 --ledger $WORK/autooptimize/setup/ledger.txt
```

## Closing step 2

```bash
python3 $AO/autoopt.py setup $WORK --done
```

It refuses with `step 2 is not finished`, one line per item missing: a TODO
left in `spec.md`, A0 not `ok` with its full count of runs, A0 without a
README, no entry in `knowledge.md`, a question still waiting for the user,
in a GPU search no `gpu_command`, with `workers` set an A0 that never ran that many threads at once, and, in an algorithm search, `checks.compare` or
`checks.time` not registered or A0's compare outputs not cached. Then report back exactly this, and
nothing more:

1. The *Gate proof* and *Width measured* lines you wrote in `spec.md`.
2. The block `run_iteration.py` printed for A0.
3. Each check's proof, one line each: it passes on unchanged code and fails
   on its planted faults.
4. The documented speed options' verdict: the table's rows that moved the objective, or "no documented option moves it".
5. At most two sentences of anything else the main session must know.

## A benchmark skeleton

The reference gate and the parse-once load are the snippets above.

```python
count_words(lines)                               # warmup on the full input
start = time.perf_counter()
counts = count_words(lines)                      # the one timed call
seconds = time.perf_counter() - start

times = []                                       # latency gate: one line is too short to time alone
for i in range(200):
	start = time.perf_counter()
	count_words(lines[i:i + 1])
	times.append((time.perf_counter() - start) * 1000)

json.dump({'objective': seconds,
	'gates': {'single_line_ms': float(numpy.median(times)), 'n_mismatch_vs_base': n_mismatch},
	'observers': {'peak_rss_mb': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024}},
	open(os.path.join(args.out, 'metrics.json'), 'w'))
```
