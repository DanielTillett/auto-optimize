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


def paired(a, b, *flags):
	"""paired.py's record for two sides that time as the lists `a` and `b`."""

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
		return done.stderr

	record = json.loads(done.stdout)
	return record['pairs'], record['median_b_minus_a'], record['verdict']


def main():
	suite = tr.Suite()

	for direction, low, high in (('min', 'B better', 'B worse'),
			('max', 'B worse', 'B better')):
		flags = ('--direction', direction)
		suite.equal('{}: 9 lower pairs'.format(direction),
			paired([2.0] * 9, [1.0] * 9, *flags), (9, -1.0, low))
		suite.equal('{}: 10 ties, then 9 lower pairs'.format(direction),
			paired([2.0] * 19, [2.0] * 10 + [1.0] * 9, *flags), (19, 0.0, low))
		suite.equal('{}: 10 ties, then 9 higher pairs'.format(direction),
			paired([2.0] * 19, [2.0] * 10 + [3.0] * 9, *flags), (19, 0.0, high))

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))

	for failure in suite.failed:
		print('  - {}'.format(failure))

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
