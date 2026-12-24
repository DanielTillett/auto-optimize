#!/usr/bin/env python3
"""Check `paired.py`'s verdict when most pairs tie, so the median difference
is 0 while the sign test, which leaves ties out, is decided.

	python3 test_paired.py     # a second

No GPU, no network.
"""

import os
import sys
import json
import tempfile
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, HERE)

import test_runner as tr

# Prints this side's next value: the first is the untimed warm-up.
PROBE = """import os, sys, json
side, folder = sys.argv[1:]
values = json.load(open(os.path.join(folder, side + '.json')))
print(values.pop(0))
json.dump(values, open(os.path.join(folder, side + '.json'), 'w'))
"""


def paired_record(a, b, *flags):
	"""Full JSON record from paired.py for two sides that time as `a` and `b`."""

	with tempfile.TemporaryDirectory(prefix='paired-') as folder:
		with open(os.path.join(folder, 'probe.py'), 'w') as out:
			out.write(PROBE)

		for side, values in (('a', a), ('b', b)):
			with open(os.path.join(folder, side + '.json'), 'w') as out:
				json.dump(values[:1] + values, out)

		done = subprocess.run([sys.executable, os.path.join(SCRIPTS,
			'paired.py'), '--a', folder, '--b', folder, '--cmd',
			'{} {}/probe.py {{side}} {}'.format(sys.executable, folder, folder),
			'--json'] + list(flags), capture_output=True, text=True)

	if done.returncode:
		return done.returncode, done.stderr

	return 0, json.loads(done.stdout)


def paired(a, b, *flags):
	"""paired.py's summary tuple for two sides that time as `a` and `b`."""

	code, record = paired_record(a, b, *flags)
	if code:
		return record
	return record['pairs'], record['median_b_minus_a'], record['verdict']


def main():
	sys.path.insert(0, SCRIPTS)
	import paired as paired_mod

	suite = tr.Suite()

	for direction, low, high in (('min', 'B better', 'B worse'),
			('max', 'B worse', 'B better')):
		flags = ('--direction', direction)
		# Calibrated sequential default (FWER <= 0.005 across 8..24) stops at 11/11.
		suite.equal('{}: 11 lower pairs (calibrated)'.format(direction),
			paired([2.0] * 11, [1.0] * 11, *flags), (11, -1.0, low))
		suite.equal('{}: 12 ties, then 11 lower pairs'.format(direction),
			paired([2.0] * 23, [2.0] * 12 + [1.0] * 11, *flags), (23, 0.0, low))
		suite.equal('{}: 12 ties, then 11 higher pairs'.format(direction),
			paired([2.0] * 23, [2.0] * 12 + [3.0] * 11, *flags), (23, 0.0, high))
		# Uncalibrated opt-out preserves the per-look 9/9 stop.
		suite.equal('{}: 9 lower pairs (uncalibrated)'.format(direction),
			paired([2.0] * 9, [1.0] * 9, '--uncalibrated', *flags),
			(9, -1.0, low))

	# Exact sequential FPR calibration: family-wise error <= target alpha.
	for target in (0.005, 0.01, 0.05):
		per_look = paired_mod.calibrated_per_look_alpha(8, 24, target)
		fpr = paired_mod.exact_sequential_fpr(8, 24, per_look)
		suite.check('calibrated FWER <= {} (got {:.6f})'.format(target, fpr),
			fpr <= target + 1e-12 and per_look <= target)

	# Effect-size and approximate CI fields.
	code, rec = paired_record([2.0] * 11, [1.0] * 11)
	suite.equal('effect-size record exit 0', code, 0)
	suite.equal('median_a', rec['median_a'], 2.0)
	suite.equal('median_b', rec['median_b'], 1.0)
	suite.equal('pct_change', rec['pct_change'], -50.0)
	suite.equal('speedup', rec['speedup'], 2.0)
	suite.equal('diff_ci_low', rec['diff_ci_low'], -1.0)
	suite.equal('diff_ci_high', rec['diff_ci_high'], -1.0)
	suite.check('calibrated flag true', rec['calibrated'] is True)

	# Hard deadline stops cleanly after >= 1 pair with inconclusive verdict.
	slow_probe = (
		'import sys, time\n'
		'time.sleep(0.08)\n'
		'print(1.0)\n'
	)
	with tempfile.TemporaryDirectory(prefix='paired-deadline-') as folder:
		probe = os.path.join(folder, 'slow.py')
		with open(probe, 'w') as out:
			out.write(slow_probe)
		done = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'paired.py'),
			'--a', folder, '--b', folder,
			'--cmd', '{} {}'.format(sys.executable, probe),
			'--min-pairs', '8', '--max-pairs', '24',
			'--deadline-hours', str(0.55 / 3600.0),
			'--json',
		], capture_output=True, text=True)
		suite.equal('deadline run exits 0 with partial pairs', done.returncode, 0)
		if done.returncode == 0:
			drec = json.loads(done.stdout)
			suite.equal('deadline stopped_by', drec['stopped_by'], 'deadline')
			suite.equal('deadline verdict', drec['verdict'],
				'no difference resolved')
			suite.check('deadline completed fewer than max_pairs',
				1 <= drec['pairs'] < 24, str(drec['pairs']))

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))

	for failure in suite.failed:
		print('  - {}'.format(failure))

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
