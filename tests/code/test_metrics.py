#!/usr/bin/env python3
"""Check what `metrics.json`, a gate's threshold and tolerance, and the
dashboard's JSON accept: no booleans and no NaN or +/-Infinity, and `gates`
and `observers` only as objects.

	python3 test_metrics.py     # a few seconds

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
sys.path.insert(0, os.path.join(SCRIPTS, 'dashboard'))

import autoopt
import run_iteration
import monitor_writer
import test_runner

AUTOOPT = test_runner.AUTOOPT
RUNNER = test_runner.RUNNER

os.environ['AUTOOPT_SKIP_SPEC_CHECK'] = '1'
os.environ['AUTOOPT_SKIP_QUIET_CHECK'] = '1'

NOT_NUMBERS = (False, True, float('nan'), float('inf'), float('-inf'))
NOT_OBJECTS = ([1], [], 'text', '')

CONFIG = {'gates': [{'name': 'g'}], 'observers': [{'name': 'o'}]}


def load(directory, metrics):
	with open(os.path.join(directory, 'metrics.json'), 'w') as out:
		json.dump(metrics, out)

	return run_iteration.load_metrics(directory, CONFIG)


def metrics_files(suite, base):
	nested = {'objective': 1, 'gates': {'g': 2}, 'observers': {'o': 3}}
	flat = {'objective': 1.5, 'g': 2.5, 'o': 3.5}

	for label, metrics, want in (
			('nested ints', nested, (1.0, 2.0, 3.0)),
			('flat floats', flat, (1.5, 2.5, 3.5)),
			('null gates and observers', dict(flat, gates=None,
				observers=None), (1.5, 2.5, 3.5))):
		record, error = load(base, metrics)
		suite.equal('metrics with ' + label + ' are read', record and (
			record['objective'], record['gates']['g'],
			record['observers']['o']), want)

	refused = []

	for value in NOT_NUMBERS:
		refused += [('objective', dict(nested, objective=value)),
			('"g"', dict(nested, gates={'g': value})),
			('"g"', dict(flat, g=value))]

	for value in NOT_OBJECTS:
		refused += [(field, dict(flat, **{field: value}))
			for field in ('gates', 'observers')]

	for named, metrics in refused:
		record, error = load(base, metrics)
		suite.check('metrics are refused: {}'.format(metrics),
			record is None and named in error, (record, error))

	for value in NOT_NUMBERS:
		for metrics in (dict(nested, observers={'o': value}),
				dict(flat, o=value)):
			record, error = load(base, metrics)
			suite.check('an unusable observer is None: {}'.format(metrics),
				record is not None and record['observers']['o'] is None,
				(record, error))


def searches(suite, base):
	search = test_runner.make_search(os.path.join(base, 'search'),
		staged=False, runs=1)

	for identifier, (field, value) in enumerate((('gates', [1]),
			('observers', [])), 1):
		test_runner.call([AUTOOPT, 'new', search, '--id', str(identifier),
			'--title', 'malformed metrics', '--category', 'MISC'])
		directory = autoopt.iteration_dir(search, identifier)
		metrics = {'objective': 0.6, 'cost': 1.0, field: value}

		with open(os.path.join(directory, 'bench.py'), 'w') as out:
			out.write('import sys\nfrom pathlib import Path\n'
				'Path(sys.argv[-1], "metrics.json").write_text({!r})\n'
				.format(json.dumps(metrics)))

		done = subprocess.run([sys.executable, RUNNER, directory],
			capture_output=True, text=True)
		result = autoopt.load_result(search, identifier) or {}
		failures = result.get('failures', [])
		suite.check('{} = {!r} is recorded as a failed seed'.format(field,
			value), done.returncode == 2 and result.get('status') == 'error'
			and len(failures) == 1 and field in failures[0]['error'],
			done.stdout + done.stderr)

	done = subprocess.run([sys.executable, AUTOOPT, 'config', search, '--set',
		'gates.cost.tol=inf', '--reason', 'test'], capture_output=True,
		text=True)
	suite.check('config --set refuses an infinite tol', done.returncode == 1
		and 'tol' in done.stderr, done.stdout + done.stderr)

	config = autoopt.load_config(search)

	for field, values, accepted in (
			('threshold', NOT_NUMBERS + ('1', None), False),
			('tol', NOT_NUMBERS + ('1e-6',), False),
			('tol', (None, 0, 1e-6), True)):
		for value in values:
			gate = {'name': 'g', 'op': '==', 'threshold': 0, field: value}

			try:
				autoopt.check_config(dict(config, gates=[gate]))
				got = True
			except SystemExit:
				got = False

			suite.equal('check_config on {} = {!r}'.format(field, value), got,
				accepted)


def dashboard_json(suite):
	def forbid(token):
		raise ValueError(token)

	text = monitor_writer.dumps({'pos': float('inf'), 'neg': float('-inf'),
		'nan': float('nan'), 'ok': 0.25})

	try:
		got = json.loads(text, parse_constant=forbid)
	except ValueError:
		got = text

	suite.equal('dashboard JSON writes non-finite numbers as null', got,
		{'pos': None, 'neg': None, 'nan': None, 'ok': 0.25})


def main():
	suite = test_runner.Suite()
	base = tempfile.mkdtemp(prefix='metrics-')

	try:
		metrics_files(suite, base)
		searches(suite, base)
		dashboard_json(suite)
	finally:
		shutil.rmtree(base, ignore_errors=True)

	print('\n{} passed, {} failed'.format(len(suite.passed),
		len(suite.failed)))

	for failure in suite.failed:
		print('  - {}'.format(failure))

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
