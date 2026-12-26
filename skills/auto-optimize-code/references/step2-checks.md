# The task's checks

The setup subagent writes these at step 2, before the baseline, for a speed or
memory search (`references/step2-baseline.md`, *In this order*, item 6).

## Write the checks

Once, written by you, into `autooptimize/checks/`, outside every worktree like
the harness, and off limits to every iteration. The runner runs them on each
iteration (`references/subagent.md`, *Checks beyond the runner*); a subagent
writes checks only for paths they cannot reach:

| Script | Takes | Does | Exits |
|---|---|---|---|
| `compare.py` | `{src}`: one version's tree, as `git archive` writes it; `{reference}`: the directory of A0's cached outputs | imports the version from its tree and runs two groups of inputs: the timed call on the benchmark's inputs and the edge cases (empty, one element, the largest size, degenerate shapes, other dtypes, every class the unit tests name), and every public function the package exports on small and odd inputs. Compares each output with A0's under the gate's rule: hashes for a bitwise gate, the gate's quantity for a tolerance. A version that raises where A0 returned differs. With `AUTOOPT_WRITE_REFERENCE=1` it writes its outputs into `{reference}` instead. One line per input; the last line a summary such as `46 inputs identical` | 0 alike, 1 different, 2 with no outputs in `{reference}` |
| `time_one.py` | `{src}` | imports from the tree, warms up at full size, times one benchmark call, prints the seconds last; what `autoopt.py final` pairs, A0 against the winner (`references/measuring.md`, *Paired separate processes: `paired.py`*) | 0, or non-zero on a wrong output |
| `first_call.py` | `{src}` | compiled code only: one small call, which the runner times with `cold.py` on empty caches before each iteration's runs | 0 |
| `checks.build` | `{src}` | compiled code only: a command (not a file under `checks/`) that builds that exported tree in place exactly as the harness builds a worktree, the same compiler, flags and toolchain; what `variant` builds a subagent's copies with | 0 |
| `profile_call.py` (never `profile.py`, which shadows the standard library's `profile` that `cProfile` imports, since a script's own directory comes first on the import path) | `{src}`, `{out}` (a scratch directory) | prints where one benchmark call spends its time on that tree: one line per function or stage, `<share of the call>  <file>:<function>`, largest first, at most 60 lines. Python: cProfile's cumulative time over the call's total; compiled code: a sampling profiler (`perf`, or one that needs no privileges where `perf` is blocked); numba: wrap a dispatcher to time it only after the warm-up call, since a jitted caller compiled later sees the wrapper, a Python object, and fails to type, which breaks the profile on every new jitted helper. What `promote` runs on each new root, so the miner's *Gain* and each brief's premise come from the root being changed, not from A0 | 0 |

**Edge cases a fast rewrite gets wrong**, for `compare.py` to include where the
input can hold them:

- **Floating-point values:** NaN, inf and `-0.0`; values shifted by a large
  constant; one value far larger than the rest; an input longer than the
  benchmark's. A prefix sum spreads one NaN to every later position. Count a
  NaN in only one of the two outputs as a difference: `nanmax` hides it.
- **Text formats:** `\r\n` line endings, no newline at the end, blank lines, and
  a separator inside a field, such as `>` inside a FASTA header.

When A0 and the change you accept in the gate's proof differ on one of these,
ask the user whether that input matters (`setup --ask`). If it does not,
leave it out and say so on *Gate proof*.

The public functions are the second group because the benchmark calls one
entry point: a change to a shared helper can keep its output identical and
break every other caller (`references/subagent.md`, *Off-benchmark callers of the code you are
changing*).

Register them, absolute paths in double quotes, and `checks.threads`, the
second thread count `final` pairs at, when `spec.md` names one. A check that
loads the parsed inputs starts its command with
`AUTOOPT_REF=$WORK/autooptimize/reference`:

```bash
python3 $AO/autoopt.py config $WORK --reason "step 2: the task's checks" \
	--set checks.compare="python3 $WORK/autooptimize/checks/compare.py {src} {reference}" \
	--set checks.time="python3 $WORK/autooptimize/checks/time_one.py --src {src}" \
	--set checks.first_call="python3 $WORK/autooptimize/checks/first_call.py --src {src}" \
	--set checks.threads=8
python3 $AO/autoopt.py config $WORK --reason "step 2: how a copy is built" \
	--set checks.build="make -C {src} -j 8"      # compiled code: as the harness builds
python3 $AO/autoopt.py config $WORK --reason "step 2: the root's profile" \
	--set checks.profile="python3 $WORK/autooptimize/checks/profile_call.py {src} {out}"
```

**Only A0's outputs are cached**, in `autooptimize/reference/checks/outputs/`,
as only A0 writes the gate's reference. The runner caches them itself before
the first compare, and again from A0 whenever A0's commit, the gates, the
compare command, a file under `checks/` or the accepted harness files change,
so an edited check is in force before the next iteration's compare;
`autoopt.py check $WORK --reference` does the same by hand. Each cache is
proven as it is written: A0 compared against its own outputs must pass, or
the runner refuses to start. The compare writes nothing under `checks/`: a
file that changes there makes every compare stale.

A package with compiled extensions is built inside each tree first, as the
harness builds the worktree (`references/repo-mode.md`, *Setting it up*).

**Prove them as you prove a gate** (`references/step2-baseline.md`, *Prove the
gate*), before the baseline, against a scratch
reference. Plant two faults, each in a copy of its own: one output value
changed, and one public function the benchmark never calls raising. `prove
--compare` caches A0's outputs there (`AUTOOPT_WRITE_REFERENCE=1`) and runs
the compare on every copy: `same` passes, each fault differs. With
`checks.time` registered it runs that on each copy too, its exit in the row
(`time exit`): 0 on `same`, non-zero on a fault, or `final` would pair a
wrong output. It runs only the copies `--make` made, never another folder in
the scratch directory.

```bash
python3 $AO/autoopt.py prove $WORK --make fault_value,fault_raise
# plant the two faults
python3 $AO/autoopt.py prove $WORK --compare "python3 $WORK/autooptimize/checks/compare.py {src} {reference}"
```

It takes the registered `checks.compare` when `--compare` is not given. `time_one.py`'s seconds should agree with the runner's
timing within its noise.

## How the scripts call what you write

The benchmark and each check, so nothing here needs the scripts' source:

| What | Run by | How |
|---|---|---|
| `command`, the benchmark | `run_iteration.py`, once per run; `prove` and `width` the same way | in the iteration directory, with `{seed}`, `{out}` (the run's directory, relative to it; `{out_abs}` absolute), `{iteration}` (the iteration's absolute directory), `{src}` (its worktree) and `{cache}` (`iterations/<id>/cache/<commit>`, the commit's first 12 characters, as in `check/` and `profile/`) filled shell-quoted; `CUDA_VISIBLE_DEVICES` set to one leased GPU; killed with its process group after `timeout_seconds`. A non-zero exit, or a `metrics.json` without the objective or a gate, fails the run |
| `checks.compare` | the runner, after an iteration's first run; `check --reference`; `prove --compare` | `{src}`: the iteration's commit as `git archive` writes it (tracked files, no `.git`) in `iterations/<id>/check/<commit>/`; `{reference}`: `reference/checks/outputs/`; in the iteration directory, with the same timeout. Exit 0 is `pass`, 1 `differ`, anything else or a timeout `error`; its last non-empty line is the `check:` line's summary |
| caching A0's outputs | the runner, before the first compare and after any change to A0's commit, the compare command, the gates, a file under `checks/` or the accepted harness files | A0's commit exported to `reference/checks/trees/`; the compare run with `AUTOOPT_WRITE_REFERENCE=1` into a new directory, which must not stay empty; then A0 compared against it, which must pass. Earlier outputs stay beside the new ones |
| `checks.time` | `final`, through `paired.py` | `{src}`, a tree; the seconds are the last number on its last line; a non-zero exit stops the pairing as a wrong output. Run again at `checks.threads` with `OMP_NUM_THREADS`, `NUMBA_NUM_THREADS`, `MKL_NUM_THREADS` and `OPENBLAS_NUM_THREADS` all set to it |
| `checks.first_call` | the runner, before an iteration's runs, through `cold.py` | `{src}`, the exported tree; two repetitions, each with `NUMBA_CACHE_DIR`, `TRITON_CACHE_DIR` and `TORCHINDUCTOR_CACHE_DIR` on an empty directory of its own; the seconds are the last number on its last line. A repetition that exceeds `timeout_seconds` is killed with its process group. |
| `checks.build` | `variant` | `{src}`: an exported tree under the iteration's `probe/`; run in that tree with the runner's timeout, once per tree, its log beside it as `<tree>.build.log` ending `exit <code>` |
| `checks.profile` | `promote`, on each new root; `autoopt.py profile --id <id>` by hand | `{src}`: the measured commit exported under `iterations/<id>/profile/` and built with `checks.build`; `{out}`: `iterations/<id>/profile/`; in the iteration directory with the runner's timeout. Its standard output becomes `iterations/<id>/profile.txt`; a failure is reported on `promote`'s `profile:` line and never stops a promotion |
