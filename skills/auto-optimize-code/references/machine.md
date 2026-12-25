# The machine: concurrency, other jobs, GPUs

What the benchmark can share the machine with, measured and checked before the
baseline and before raising `gpus_per_agent`.

## Measure what concurrency does to the objective

One iteration runs at a time, so the runs at once are one iteration's:
`gpus_per_agent` (without a GPU, `gpus_per_agent` is the runs the iteration
starts at once). They decide how many benchmarks run at the same moment, and
for anything bound by memory bandwidth that number **changes the objective**.
Measure it on the real benchmark:

```bash
python3 $AO/autoopt.py width $WORK --write --background          # writes autooptimize/setup/width.log; runs in $WORK/setup/width/
python3 $AO/autoopt.py wait $WORK/autooptimize/setup/width.log   # repeat until `wait: finished`
```

It runs A0's code N at once, each run with its own scratch reference, for N
in 1, the powers of two up to twice the plan's runs at once, and the plan
(`--counts` overrides), twice each (`--reps`). It prints the table and the
largest count the rule below allows, says when that is narrower than the
plan (a question for the user), and with `--write` puts the verdict on
*Width measured*.

**Take the largest count at which neither the median nor the slowest run is
slower than the slowest run made alone by more than the runs made alone
spread** (their range, from the N = 1 rows: the baseline's noise band does
not exist yet). The slowest of several runs is slower than one by chance,
so the spread is the tolerance; past it, an iteration measured alone scores
better than an identical one inside a full set of concurrent runs, and the search ranks
scheduling luck. A 5-run median absorbs two slow runs and not three, so the
slowest run sets the limit before the median moves. One single-threaded CPU
benchmark, two repetitions per width:

| concurrent runs | median | slowest run |
|---|---|---|
| 1 | 0.917–0.926 s | 0.917–0.926 s |
| 4 | 0.901–0.907 s | 0.916–0.918 s |
| 8 | 0.899–0.908 s | 0.931–0.935 s |
| 12 | 0.899–0.902 s | 0.914–1.012 s |
| 16 | 0.904–0.923 s | 1.078–1.182 s |

The runs made alone spread 0.009 s, so the limit is 0.926 + 0.009 = 0.935 s.
The median never slows; at 8 the slowest run (0.935 s) stays within the
limit, and at 12 it passes it (1.012 s), so this benchmark supports eight
concurrent runs: `gpus_per_agent` can go to eight.
`width` says when other processes were busy while it measured: a width
measured under load is measured again once the machine is quiet. The answer
moves as the code changes: re-measure on the current root before raising
`gpus_per_agent`. Two searches running side by side share the budget, so
halve each one's `gpus_per_agent`.

## Check the machine is quiet

Size every thread and worker count inside what `spec.md`'s *Machine and
environment* line allows. On a CPU benchmark, before A0 runs: `python3 $AO/autoopt.py busy $WORK`
samples every process for two seconds and names each one outside this search
above about 110% of one core (`busy_percent` in `config.json`, or
`AUTOOPT_BUSY_PERCENT`), with its user, its share and its command. It exits 1
when there is one, unless the idle cores are at least twice what this search's
runs use at once (`gpus_per_agent` times the larger of `workers` and
`checks.threads`; with neither recorded, any busy process counts). It reads `/proc`: on a machine without it, the check stops
with `needs /proc (Linux)`, and `AUTOOPT_SKIP_QUIET_CHECK=1` skips it.
The runner reports each run's CPU idle share (`idle 82%` in its report,
`runs[].idle` in `result.json`), and `width` prints it per concurrency. When
`busy` exits 1, or a `width` measured beside those processes is narrower than
the plan, it is the user's decision (`references/step2-baseline.md`,
*Decisions that are the user's*): ask with `setup --ask`, giving those processes and these options,
and on their answer run A0 as usual. The runner names what was busy at A0's
start in its report (`busy at start:`) and `result.json`, and never
refuses: when A0 ran under load, say so in its README and the ledger.

| Option | What it means |
|---|---|
| Hold off (Recommended) | run nothing until the machine is quiet; say what you will watch |
| Run the baseline now | its median and its spread are measured under load |

Recommend waiting: the baseline sets the frontier and the noise band, so
measured under load it makes every later iteration look like a win once the
other jobs finish.

**A library that threads by default turns one run into the whole machine.**
BLAS calls, a `prange`, a torch op and anything OpenMP take every core unless
told otherwise. Set the count in the benchmark (`OMP_NUM_THREADS`,
`numba.set_num_threads`, `torch.set_num_threads`) and check what ran:

```bash
python3 bench.py & echo $! > bench.pid      # the launcher records the pid
ps -o nlwp,pcpu -p $(cat bench.pid)
```

Find a process by its pid file or its exit file, never with `pgrep -f` in a wait
loop: the loop's own command line holds the pattern, so it matches itself and
never ends.

`nlwp` counts threads that exist, not threads that run: numba allocates its
pool at import, so many threads at 100% CPU is one busy thread and a sleeping
pool. `pcpu` well above 100 is a run using more of the machine than planned.

## GPU leases

Two iterations never hold the same GPU, and no agent picks a device from
`nvidia-smi` for itself. `gpu_command` in `config.json` (`init --gpu-command`,
`config --set gpu_command=...`) holds the machine's allocator as the words
before a command (`srun --gres=gpu:1`); `setup --done` and `brief` refuse a GPU
search without it. On a machine with no allocator that the user has to
themselves, record `env CUDA_VISIBLE_DEVICES=<index>` with the index they named.

- **Run these bare**: `run_iteration.py`, `check_seeding.py`, `prove`, `end`
  and `final` start themselves again under it when `CUDA_VISIBLE_DEVICES` is
  unset, and wait while no GPU is free (a try a minute, a day at most).
- **Put the allocator's words before anything else that runs the code**:
  `paired.py`, `cold.py`, `width`, `check`, `validate`, a probe.

Allocator words before `width --background` or `validate --background` hold
the lease only until the command detaches, which is at once: the detached job
then runs with no lease. Detach the whole command, allocator included:
`python3 $AO/autoopt.py bg $WORK <log> '<allocator words> python3
$AO/autoopt.py validate …'`.

`gpus_per_agent` = 1 is one card, seeds one after another; with 4, the lease
is four cards (`CUDA_VISIBLE_DEVICES=2,3,4,5`, or four in `gpu_command`) and
four seeds run at once. The runner pins each run to one index and says so
when fewer were given than `gpus_per_agent`.

`error: CUDA_VISIBLE_DEVICES is unset, so this run holds no GPU lease` means
no `gpu_command` is recorded; an allocator that does not set
`CUDA_VISIBLE_DEVICES` for the command after it is refused. A benchmark that
needs no GPU is initialized with `init --no-gpu`, which lifts the check.
