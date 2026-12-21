#!/usr/bin/env python3
"""Check that a gate's `worst` value is the run closest to breaking it, for
every gate op, including the strict `<` and `>`.

	python3 test_gate_worst.py     # a few seconds

A real search in a temporary directory, driven with the real scripts. No
GPU, no network.
"""

import os
import sys
import json
import shutil
import tempfile
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, SCRIPTS)

import autoopt
import run_iteration
import test_runner

AUTOOPT = test_runner.AUTOOPT
RUNNER = test_runner.RUNNER

os.environ['AUTOOPT_SKIP_SPEC_CHECK'] = '1'
os.environ['AUTOOPT_SKIP_QUIET_CHECK'] = '1'

# One run per seed: the max abs diff against the baseline under a strict
# `< 1e-9` gate, and a correlation under a strict `> 0.99` gate.
BENCH = """import argparse, json, os

parser = argparse.ArgumentParser()
parser.add_argument('--seed', type=int, required=True)
parser.add_argument('--out', required=True)
args = parser.parse_args()

DIFF = {0: 0.0, 1: 8e-13, 2: 4e-13}
CORR = {0: 0.9999, 1: 0.995, 2: 0.999}
os.makedirs(args.out, exist_ok=True)
with open(os.path.join(args.out, 'metrics.json'), 'w') as out:
	json.dump({'objective': 1.0, 'gates': {'diff': DIFF[args.seed % 3],
		'corr': CORR[args.seed % 3]}}, out)
"""


def main():
	suite = test_runner.Suite()

	values = [0.0, 8e-13, 4e-13]
	for op in ('<', '<='):
		suite.equal('worst of a `{}` gate is the largest value'.format(op),
			run_iteration.worst_of(values, op, 1e-9), 8e-13)

	values = [0.9999, 0.995, 0.999]
	for op in ('>', '>='):
		suite.equal('worst of a `{}` gate is the smallest value'.format(op),
			run_iteration.worst_of(values, op, 0.99), 0.995)

	suite.equal('worst of an `==` gate is the farthest from the threshold',
		run_iteration.worst_of([0.0, -3e-10, 2e-10], '==', 0), -3e-10)

	base = tempfile.mkdtemp(prefix='gate-worst-')

	try:
		work = os.path.join(base, 'work')
		staging = os.path.join(base, 'staging')
		os.makedirs(work)
		os.makedirs(staging)
		with open(os.path.join(staging, 'bench.py'), 'w') as out:
			out.write(BENCH)

		test_runner.call([AUTOOPT, 'init', work, '--task', 'gate worst',
			'--command', 'python3 bench.py --seed {seed} --out {out}',
			'--objective', 'seconds', '--direction', 'min', '--no-gpu',
			'--runs', '3', '--no-staged', '--promote', 'orchestrator',
			'--gates', json.dumps([
				{'name': 'diff', 'op': '<', 'threshold': 1e-9},
				{'name': 'corr', 'op': '>', 'threshold': 0.99},
			]),
			'--copy', os.path.join(staging, 'bench.py')])
		search = os.path.join(work, 'autooptimize')
		done = subprocess.run([sys.executable, RUNNER,
			autoopt.iteration_dir(search, 0)], capture_output=True, text=True)
		result = autoopt.load_result(search, 0) or {}
		gates = result.get('gates') or {}

		suite.check('the baseline runs 3 seeds and passes both gates',
			done.returncode == 0 and result.get('n_runs') == 3
			and all(gate.get('pass') for gate in gates.values()),
			(done.returncode, done.stdout[-500:], done.stderr[-500:]))
		suite.equal('result.json reports the largest diff as the worst run '
			'of `diff < 1e-9`', (gates.get('diff') or {}).get('worst'), 8e-13)
		suite.equal('result.json reports the smallest correlation as the '
			'worst run of `corr > 0.99`', (gates.get('corr') or {}).get(
			'worst'), 0.995)
	finally:
		shutil.rmtree(base, ignore_errors=True)

	print('\n{} passed, {} failed'.format(len(suite.passed),
		len(suite.failed)))

	for failure in suite.failed:
		print('  - {}'.format(failure))

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
