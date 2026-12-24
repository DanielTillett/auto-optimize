#!/usr/bin/env python3
"""Paired separate-process timing of two versions, with a stopping rule.

	python3 paired.py --a DIR_A --b DIR_B --cmd 'python3 probe.py --src {src}'

Each pair runs the command once for each side, in a fresh process, alternating
which side goes first (the side run first in a pair can be the slower one,
so a fixed order hands the second a fake win). Each side keeps its
own compiler cache, `<DIR>/.paired-cache`, warmed by one unrecorded run before
the first pair, so no pair times a compile.

The command prints the seconds it measured as the last number on its last
line of stdout, and exits non-zero if its output is wrong; any failure stops
the comparison. `{src}` is the side's directory and `{side}` its name, `a` or
`b`.

After `--min-pairs` non-tied pairs, and after each pair from then on, an exact
two-sided sign test on the paired differences is checked against a calibrated
per-look threshold whose family-wise false-positive rate over
`--min-pairs..--max-pairs` is at most `--alpha` (pass `--uncalibrated` to use
`--alpha` directly at each look). With the defaults (`--min-pairs 8`,
`--max-pairs 24`, `--alpha 0.005`), a unanimous result stops at 11 pairs
(family-wise false-positive rate 0.43%) and a close call runs all 24.

The two unrecorded runs also price the comparison: `priced` in the log gives
a pair's seconds and the hours `--min-pairs` and `--max-pairs` take. With
`--cap-hours`, a comparison whose `--min-pairs` would pass the cap exits 3
before the first pair. Every later run is killed past `--run-timeout` seconds
(default: ten times that side's unrecorded run, plus 60), and that exits 4.
With `--deadline-hours`, a hard wall-clock budget stops cleanly between runs
with an inconclusive verdict (or exits 5 if zero pairs finished).
"""

import os
import sys
import json
import math
import time
import signal
import argparse
import statistics

from probe_run import run_probe


def _on_sigterm(signum, frame):
	raise KeyboardInterrupt('terminated by signal {}'.format(signum))


def sign_test(wins, losses):
	"""Exact two-sided sign test; ties are dropped before calling."""

	n = wins + losses

	if n == 0:
		return 1.0

	k = min(wins, losses)
	tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n

	return min(1.0, 2 * tail)


def exact_sequential_fpr(min_pairs, max_pairs, per_look_alpha, _p_table=None):
	"""Exact family-wise false-positive rate of the two-sided sign test when
	checked after every non-tied pair from `min_pairs` to `max_pairs` under
	p = 0.5."""

	probs = {0: 1.0}
	stopped = 0.0

	for n in range(1, max_pairs + 1):
		nxt = {}
		for w, pr in probs.items():
			half = pr * 0.5
			nxt[w] = nxt.get(w, 0.0) + half
			nxt[w + 1] = nxt.get(w + 1, 0.0) + half
		if n >= min_pairs:
			keep = {}
			row = _p_table[n] if _p_table is not None else None
			for w, pr in nxt.items():
				p_val = row[w] if row is not None else sign_test(w, n - w)
				if p_val < per_look_alpha:
					stopped += pr
				else:
					keep[w] = pr
			probs = keep
		else:
			probs = nxt

	return stopped


def calibrated_per_look_alpha(min_pairs, max_pairs, target_alpha, deadline=None):
	"""Largest per-look threshold <= `target_alpha` whose exact sequential
	family-wise false-positive rate over `min_pairs..max_pairs` non-tied pairs
	is at most `target_alpha`."""

	if target_alpha <= 0.0:
		return 0.0

	p_table = {}
	for n in range(min_pairs, max_pairs + 1):
		if deadline is not None and time.monotonic() >= deadline:
			return None
		p_table[n] = [sign_test(w, n - w) for w in range(n + 1)]

	if exact_sequential_fpr(min_pairs, max_pairs, target_alpha,
			_p_table=p_table) <= target_alpha:
		return target_alpha

	low, high = 0.0, target_alpha
	for _ in range(60):
		if deadline is not None and time.monotonic() >= deadline:
			return None
		mid = 0.5 * (low + high)
		if exact_sequential_fpr(min_pairs, max_pairs, mid,
				_p_table=p_table) <= target_alpha:
			low = mid
		else:
			high = mid

	return low


def median_diff_ci(diffs, alpha=0.05):
	"""Approximate (1 - alpha) order-statistic confidence interval for the
	median of `diffs` (unadjusted for sequential stopping). Returns
	`(low, high, coverage)` or `(None, None, None)` when `n` is too small to
	achieve at least `1 - alpha` nominal coverage (n < 6 for 95%)."""

	n = len(diffs)
	if n < 2:
		return None, None, None

	ordered = sorted(diffs)
	half = alpha / 2.0
	k = -1
	cum = 0.0
	denom = 2 ** n
	for i in range(n // 2):
		cum += math.comb(n, i) / denom
		if cum <= half:
			k = i
		else:
			break

	if k < 0:
		return None, None, None

	tail = sum(math.comb(n, i) for i in range(k + 1)) / denom
	coverage = 1.0 - 2.0 * tail
	return ordered[k], ordered[n - 1 - k], coverage


def run_once(args, side, directory, timeout=None):
	return run_probe(args.cmd, directory, side, os.path.join(directory,
		'.paired-cache'), args.env, args.regex, timeout)


def price(warm, min_pairs, max_pairs):
	"""`(seconds a pair, hours at min_pairs, hours at max_pairs)` from the
	wall seconds of each side's unrecorded run."""

	pair = warm['a'] + warm['b']

	return pair, min_pairs * pair / 3600, max_pairs * pair / 3600


def main(argv=None):
	previous_sigterm = signal.signal(signal.SIGTERM, _on_sigterm)
	try:
		return _run_main(argv)
	finally:
		signal.signal(signal.SIGTERM, previous_sigterm)


def _run_main(argv=None):
	parser = argparse.ArgumentParser(description=__doc__,
		formatter_class=argparse.RawDescriptionHelpFormatter)
	parser.add_argument('--a', required=True, help='directory of version A')
	parser.add_argument('--b', required=True, help='directory of version B')
	parser.add_argument('--cmd', required=True, help='the timing command; '
		'{src} and {side} are substituted')
	parser.add_argument('--env', action='append', default=[],
		help='KEY=VALUE for every run, e.g. NUMBA_NUM_THREADS=1; repeatable')
	parser.add_argument('--min-pairs', type=int, default=8)
	parser.add_argument('--max-pairs', type=int, default=24)
	parser.add_argument('--alpha', type=float, default=0.005)
	parser.add_argument('--uncalibrated', action='store_true',
		help='use --alpha directly at every look instead of calibrating '
		'the per-look boundary for the sequential family-wise error rate')
	parser.add_argument('--direction', choices=('min', 'max'), default='min',
		help='min: smaller is better (seconds); max: larger is better')
	parser.add_argument('--log', help='append one line per run to this file')
	parser.add_argument('--regex', help='a pattern whose first group is the '
		'seconds on the command\'s last line (default: its last number)')
	parser.add_argument('--cap-hours', type=float, help='exit 3 before the '
		'first pair when --min-pairs would take longer than this, and kill '
		'an unrecorded run that passes it')
	parser.add_argument('--deadline-hours', type=float, help='hard wall-clock '
		'budget in hours; stops cleanly with an inconclusive result (or '
		'exits 5 if no pair finished) when reached')
	parser.add_argument('--run-timeout', type=float, help='seconds after '
		'which a recorded run is killed (default: ten times that side\'s '
		'unrecorded run, plus 60)')
	parser.add_argument('--json', action='store_true')
	args = parser.parse_args(argv)

	if args.max_pairs < 1 or args.max_pairs < args.min_pairs:
		parser.error('--max-pairs ({}) must be at least 1 and at least '
			'--min-pairs ({})'.format(args.max_pairs, args.min_pairs))

	if args.deadline_hours is not None and (
			not math.isfinite(args.deadline_hours) or args.deadline_hours <= 0):
		parser.error('--deadline-hours ({}) must be a finite positive number'
			.format(args.deadline_hours))

	deadline = (time.monotonic() + args.deadline_hours * 3600.0) \
		if args.deadline_hours is not None else None
	per_look_alpha = args.alpha if args.uncalibrated else \
		calibrated_per_look_alpha(args.min_pairs, args.max_pairs, args.alpha,
			deadline=deadline)
	if per_look_alpha is None:
		print('deadline of {:g} h reached before warm-up'.format(
			args.deadline_hours), file=sys.stderr)
		return 5

	if sign_test(args.max_pairs, 0) >= per_look_alpha:
		print('warning: even {0}/{0} unanimous pairs (p = {1:.3g}) cannot '
			'reach per-look alpha {2:.3g}'.format(args.max_pairs,
				sign_test(args.max_pairs, 0), per_look_alpha), file=sys.stderr)

	def _effective_timeout(base_timeout):
		if deadline is None:
			return base_timeout
		remaining = deadline - time.monotonic()
		if remaining <= 0:
			return 0.0
		return remaining if base_timeout is None else min(base_timeout,
			remaining)

	sides = {'a': os.path.abspath(args.a), 'b': os.path.abspath(args.b)}

	for side, directory in sides.items():
		if not os.path.isdir(directory):
			sys.exit('--{} {} is not a directory'.format(side, directory))

	log = open(args.log, 'a') if args.log else None

	warm = {}

	try:
		for side in ('a', 'b'):                   # fill both caches, not counted
			timeout = _effective_timeout(args.cap_hours * 3600 if
				args.cap_hours else None)
			if timeout is not None and timeout <= 0:
				print('deadline of {:g} h reached during warm-up'.format(
					args.deadline_hours), file=sys.stderr)
				return 5
			start = time.time()
			try:
				run_once(args, side, sides[side], timeout)
			except SystemExit as exc:
				if exc.code == 4 and deadline is not None and \
						time.monotonic() >= deadline:
					print('deadline of {:g} h reached during warm-up'.format(
						args.deadline_hours), file=sys.stderr)
					return 5
				raise
			warm[side] = time.time() - start

		pair, least, most = price(warm, args.min_pairs, args.max_pairs)
		line = ('priced: a pair is about {:.0f} s (a {:.0f} s, b {:.0f} s); {} to '
			'{} pairs take {:.2f} to {:.2f} h'.format(pair, warm['a'], warm['b'],
			args.min_pairs, args.max_pairs, least, most))

		if log:
			log.write(line + '\n')
			log.flush()

		if args.cap_hours and least > args.cap_hours:
			print('over the cap of {:g} h: {}'.format(args.cap_hours, line),
				file=sys.stderr)
			return 3

		limit = {side: args.run_timeout or 10 * warm[side] + 60 for side in warm}

		a_times, b_times, diffs, p, stopped = [], [], [], 1.0, 'max-pairs'
		wins, losses = 0, 0

		for index in range(args.max_pairs):
			if deadline is not None and time.monotonic() >= deadline:
				stopped = 'deadline'
				break

			order = ('a', 'b') if index % 2 == 0 else ('b', 'a')
			seconds = {}
			hit_deadline = False

			for side in order:
				timeout = _effective_timeout(limit[side])
				if timeout is not None and timeout <= 0:
					hit_deadline = True
					break
				try:
					seconds[side] = run_once(args, side, sides[side], timeout)
				except SystemExit as exc:
					if exc.code == 4 and deadline is not None and \
							time.monotonic() >= deadline:
						hit_deadline = True
						break
					raise

				if log:
					log.write('pair {} {} {:.9g}\n'.format(index + 1, side,
						seconds[side]))
					log.flush()

			if hit_deadline:
				stopped = 'deadline'
				break

			a_times.append(seconds['a'])
			b_times.append(seconds['b'])
			diffs.append(seconds['b'] - seconds['a'])
			wins = sum(d < 0 if args.direction == 'min' else d > 0 for d in diffs)
			losses = sum(d > 0 if args.direction == 'min' else d < 0 for d in diffs)
			p = sign_test(wins, losses)

			if wins + losses >= args.min_pairs and p < per_look_alpha:
				stopped = 'sign test'
				break
	finally:
		if log:
			log.close()

	if not diffs:
		print('deadline of {:g} h reached before any pair finished'.format(
			args.deadline_hours), file=sys.stderr)
		return 5

	median = statistics.median(diffs)
	median_a = statistics.median(a_times)
	median_b = statistics.median(b_times)
	pct_change = (100.0 * (median_b - median_a) / abs(median_a)) \
		if median_a else None
	if median_a > 0 and median_b > 0:
		speedup = (median_a / median_b) if args.direction == 'min' \
			else (median_b / median_a)
	else:
		speedup = None
	ci_low, ci_high, ci_coverage = median_diff_ci(diffs)

	if wins + losses >= args.min_pairs and p < per_look_alpha:
		verdict = 'B better' if wins > losses else 'B worse'
	else:
		verdict = 'no difference resolved'

	result = {'pairs': len(diffs), 'median_b_minus_a': median,
		'mean_b_minus_a': statistics.mean(diffs), 'b_better_in': wins,
		'median_a': median_a, 'median_b': median_b,
		'pct_change': pct_change, 'speedup': speedup,
		'diff_ci_low': ci_low, 'diff_ci_high': ci_high,
		'diff_ci_coverage': ci_coverage,
		'ci_note': ('approximate {:.1f}% order-statistic CI (unadjusted for '
			'sequential stopping)'.format(ci_coverage * 100.0)
			if ci_coverage is not None else 'unavailable (< 6 pairs for 95% CI)'),
		'p': p, 'alpha': args.alpha, 'per_look_alpha': per_look_alpha,
		'calibrated': not args.uncalibrated, 'stopped_by': stopped,
		'verdict': verdict, 'diffs': diffs, 'a_times': a_times,
		'b_times': b_times}

	if args.json:
		print(json.dumps(result, indent='\t'))
	else:
		extra = ''
		if pct_change is not None:
			extra = ', {:+.2f}%'.format(pct_change)
		if speedup is not None and args.direction == 'min':
			extra += ' ({:.3g}x)'.format(speedup)
		print('paired, B - A: median {:+.3g}{}, B better in {}/{}, sign test '
			'p = {:.3g} (per-look alpha {:.3g}) -> {} (stopped by {})'.format(
				median, extra, wins, len(diffs), p, per_look_alpha, verdict,
				stopped))

	return 0


if __name__ == '__main__':
	sys.exit(main())
