# Exploring and retesting alternatives

These commands leave the source search and its winner in place. All accept
`--json`. Use the same Python environment as the benchmark. The examples assume
`AO` points to the skill's scripts and `WORK` is a search directory.

## Find a target before the interview

```bash
python3 "$AO/autoopt.py" scout --repo examples/fasta-stats -- fasta_stats.py example.fa
```

Give a trusted Python script relative to the project, followed by its arguments.
An optional leading `python3` is accepted. The scout uses its own interpreter.
It runs the script three times by default, then profiles it once with cProfile.
Each run gets a fresh copy, skipping symlinks, Git metadata, virtual environments
named `.venv` and common caches. The script can still access absolute paths,
the network and environment variables. Use only commands safe to repeat.
Keep scripts outside skipped paths. Wait for all workers before returning.
The scout stops unfinished workers in the command's process group and
rejects that timing. Relative `PYTHONPATH` entries resolve from the project.
The scout redirects project entries to the copy, preserves their order and
adds the copied `src` directory for editable installs, or the project root
for flat layouts. It flags functions still loaded from the original project.

The report shows the median process time including start-up, range divided by
median, whether standard output was repeatable, and up to three project
functions by self time. A function spending fraction *f* of profiled time in
its own code has a theoretical ceiling of 1/(1−*f*) if that time vanished and
everything else stayed fixed. Profiling adds overhead and excludes interpreter
start-up. A stable output is only a hint. Always agree the correctness gates.

The scout also times an empty interpreter and subtracts its median start-up
time from the process median to estimate the workload. Check the benchmark
when that estimate falls below 10 ms, stdout changes, the process time range
exceeds 20% of the median or imports reach the original project. A top share
below 5% gives no clear Python target. Check native calls and I/O separately.
Try several representative inputs before choosing the target. No search starts.

## Explore a different budget

```bash
python3 "$AO/autoopt.py" tradeoffs "$WORK" --within-pct 2 --max peak_mb=10
```

Use the observer names and units from the search. The reference defaults to
`best`. The allowance applies to its absolute median, in the direction that
makes the objective worse. Better versions always qualify on the objective.
Each `--max` or `--min` must hold on every recorded seed. A known violation
excludes the version even if other measurements are missing.

The report skips failed iterations, controls and check-only splits. It flags
incomplete seeds, subset tests and failed or pending paired confirmations
for retesting, and a measurement that was started again and not finished.
It also checks the measured branch, benchmark harness and
comparison inputs. Each measurement records which benchmark files it used.
After changing and accepting a harness, rerun the parent and candidates.
Older measurements without this record also need a fresh run when a harness
is present. A small difference in medians does not establish equivalence. Recheck current gates, the full test suite and paired timings
before changing a decision. No result, gate or promotion is rewritten.

In **Compare iterations**, expand **Explore trade-offs**, select the
reference in A and choose an observer and limit. Click a candidate to load
it in B. Leave the limit blank to compare medians without requiring that
observer. A value exactly on either limit qualifies. Check any warning on A
before relying on the comparison. The dashboard shows the evidence at the
last scan. Run the CLI to check the current files or apply multiple limits.

## Recalibrate short timings

```bash
python3 "$AO/autoopt.py" recalibrate "$WORK" --target-ms 100
python3 "$AO/autoopt.py" recalibrate "$WORK" --target-ms 100 --dest "$NEW_WORK"
```

The first command previews the required number of calls. The second creates
a new search outside the original and runs a fresh baseline. Use a positive
per-call time in a known unit. The count is the target duration divided by
the source median, rounded up, with a ceiling of one million calls per seed.
If the current count already meets the target, neither command writes anything.

The benchmark and timing probe must support `AUTOOPT_INNER_REPEATS` and
report **time per call**. The benchmark must also write the actual count as
the integer `inner_repeats` in `metrics.json`. See the benchmark skeleton in
`step2-baseline.md`. Use independent work on each repeat. Avoid reusing a
mutated input or timing a cached answer. A legacy benchmark that ignores
the count fails the linked baseline. Review the log in the new directory,
adapt the harness in a fresh search and repeat the preview.

Both recalibration and patch minimisation require a confirmed reference
with current checks and full seed coverage. Resolve any retest warnings
before starting either experiment.

The linked search records the source in `autooptimize/linked.json`. It starts
from the selected commit with a new history of measurements. Seed references
are copied and checked before results can be reused. The runner and manual
checks verify the same inputs before publishing comparison outputs. If the
inputs change, restore the original files and retry. Gate proofs and width
checks use scratch copies and the linked build environment. For more seeds, measure the extra seeds on the original A0
and create a new linked search. Compare outputs are rebuilt from the
original implementation. New timing probes inherit the repeat count.

Use literal paths to the work area in shell commands. The tool redirects
those paths to the copy and stops if it detects an unresolved source path.
It cannot follow arbitrary paths constructed at runtime. A virtual
environment directly under `inputs/` remains an external dependency listed
in `linked.json` because its executables can contain absolute paths. Keep
those environments available and unchanged. Review scripts for hard-coded
paths and external side effects. Repository searches get a local source copy. No shipping
choice or validation approval carries over. Check the budget and complete
setup, including the gate proof and width check, before resuming the loop.

## Test a smaller patch

```bash
python3 "$AO/autoopt.py" ablate "$WORK" --max-steps 3
python3 "$AO/autoopt.py" ablate "$WORK" --max-steps 3 --out "$NEW_REPORT"
```

Preview first. This requires a minimised time objective, a timing probe and
a numeric gate or compare probe. The measured commits must form a single
line of ancestry. Steps that change only `after.build_outputs` are skipped.
If excluding generated files changes the winner, the experiment checks
the filtered version for correctness. Every timing trial still compares the
proposed patch directly with the original measured winner, including its
generated files. If nothing remains to test, the command reports zero
comparisons and creates no directory.

With `--out`, a new directory receives `ablation.json`, timing logs and
runner and comparison setup logs under `evidence/`. Check the tree, commit, gate
values, test scope, comparison verdict and any build errors there.
The experiment tries removing changes from
the winning path in reverse order, five steps by default. A conflict leaves
the change in place. Each trial includes any earlier successful removals.
It runs the configured gates, full tests and compare in a disposable copy.

A removal must beat the reference winner on a one-sided sign test over 24
fixed pairs. With an explicit `--max-loss-pct 2`, a pair counts in favour
when the candidate takes strictly less than 102% of the winner's time.
The threshold is 0.005 divided by the planned number of removal trials.
A tie at the limit, missing evidence or an expired deadline cannot establish
a win. The pair cap applies to each comparison. Allow for one additional
comparison against A0 and for the benchmark and test costs.

The combined candidate must also beat A0 with no allowance. Only a smaller
non-empty binary Git diff is exported as `reduced.patch`, relative to this
search's A0. Review it before applying it anywhere. Nothing is applied,
promoted, pushed or posted. The procedure is greedy and can miss combinations
that work only when several changes are removed together.

## Recheck a shipped winner

```bash
python3 "$AO/autoopt.py" recheck "$WORK"
python3 "$AO/autoopt.py" recheck "$WORK" --ref v2.1
```

Later edits can remove a gain or change the output. This runs the search's own
compare and paired timing on the original (A0) and on today's code, on this
machine, now. It never sets new seconds against recorded ones. It needs an
ended search with a kept winner, a time objective, `checks.compare` and
`checks.time`. Linked searches are refused.

Today's code is the last commit of the branch the search began from. `--repo`
and `--ref` name another. Nothing is fetched, and uncommitted changes are not
tested. A search of copied files reads them where they came from, or where
`ship.py apply --to` wrote them, as they are now. Code with submodules, or with
a link that leads outside it, is refused.

A winner sent as a pull request is on a branch of its own until it is merged.
Until then, name that branch with `--ref`.

| Verdict | Meaning | Exit |
|---|---|---|
| `holds` | the output is the original's, or each difference was accepted, and the paired timing finds today's code faster than the original | 0 |
| `slower than original` | the same, but slower | 1 |
| `output differs` | the compare found a difference that was not accepted; the speed is still measured | 1 |
| `matches original` | today's code is the original, file for file | 1 |
| `unknown` | anything else: no clear difference in time, a cap, a crash or a refusal | 2 |

`holds` says faster than the original, not as fast as the day it shipped. The
timing against the winner is there for that, as information only.

A difference may be meant, such as a version number in the output. Read what
changed first, then run it again with `--accept NAME` for each such output, by
the name `compare.py` prints. A name is accepted only when the compare lists
every output, one a line, passing ones included, as `compare.py` should. Its last line may be a count, such as
`2 of 46 inputs differ`. Nothing is remembered: give
the names each time. If `time_one.py` refuses changed output, `--time COMMAND`
times with another command. It takes `{src}`, as `checks.time` does.

The result is in `autooptimize/rechecks/<time>/`. The commands run on a copy of
the checks, the harness, the references and the tools. The search's records and
the user's code stay as they are. As in the search itself, that rests on the
task's scripts: one that writes to a fixed path elsewhere, or through a link in
those folders that leads out of the search, still does.
