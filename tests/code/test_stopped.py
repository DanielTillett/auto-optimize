#!/usr/bin/env python3
"""A kill sent to a command alone ends the benchmark it runs, and a command
under a GPU lease exits with its own code, not its allocator's.

	python3 test_stopped.py

No GPU is used: the allocator is a script that sets CUDA_VISIBLE_DEVICES.
"""

import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, os.pardir, os.pardir,
	'skills', 'auto-optimize-code', 'scripts')))
sys.path.insert(0, HERE)

import autoopt
import test_recheck as search_of
import test_runner as tr
from test_lease import Suite

AUTOOPT = tr.AUTOOPT
SEEDING = os.path.join(os.path.dirname(AUTOOPT), 'check_seeding.py')


def environment():
	return {key: value for key, value in os.environ.items() if key not in (
		'CUDA_VISIBLE_DEVICES', 'AUTOOPT_LEASE_MARK')}


def stopped(base, command, number=signal.SIGTERM):
	"""`(its benchmark started, what is left of it, output)` for a command
	that gets signal `number` once its benchmark runs."""

	started = os.path.join(base, 'started')
	log = os.path.join(base, 'log')

	with open(log, 'w') as out:
		running = subprocess.Popen([sys.executable] + command, stdout=out,
			stderr=out, env=environment(), start_new_session=True)
		limit = time.time() + 60

		while (not os.path.exists(started) and running.poll() is None
				and time.time() < limit):
			time.sleep(0.05)

		running.send_signal(number)
		running.wait(60)

	with open(log) as handle:
		text = handle.read()

	if not os.path.exists(started):
		return False, [], text

	left = tr.survivors(started)
	os.unlink(started)

	return True, left, text


def leased(suite, base, search, commands, changed):
	"""The same commands under an allocator that stays, whose exit code is its
	own."""

	allocator = os.path.join(base, 'alloc')

	def allocate(line):
		search_of.write(allocator, '#!/bin/bash\nexport CUDA_VISIBLE_DEVICES=7\n'
			+ line + '\n')
		os.chmod(allocator, 0o755)

	gpu = {'gpu': True, 'gpu_command': shlex.quote(allocator)}
	allocate('"$@"; exit 1')

	for name, key, line, command in commands:
		changed(key, line, **gpu)
		began, left, text = stopped(base, command)
		suite.check('killing `{}` as it waits for its lease ends the leased '
			'benchmark'.format(name), began and not left, 'started {}, left {}'
			'\n{}'.format(began, left, text[-1500:]))

	def final():
		done = subprocess.run([sys.executable, AUTOOPT, 'final', search],
			capture_output=True, text=True, env=environment())
		return done.returncode, (done.stdout + done.stderr)[-1500:]

	# The leased run dies with the benchmark unfinished.
	changed('command', commands[4][2], **gpu)
	started = os.path.join(base, 'started')
	allocate('"$@" & while [ ! -e {0} ]; do sleep 0.1; done; pkill -KILL -P $$ '
		'-f check_seeding; exit 0'.format(shlex.quote(started)))
	done = subprocess.run([sys.executable] + commands[4][3], env=environment(),
		capture_output=True, text=True, timeout=120)
	tr.survivors(started, wait=0.2)
	os.unlink(started)
	suite.check('check_seeding.py whose leased run was killed gives no verdict',
		done.returncode == 3, (done.returncode, done.stderr[-800:]))

	changed(**gpu)
	allocate('"$@"; exit 1')
	got = final()
	suite.check('a `final` that worked exits 0 under an allocator that exits 1',
		got[0] == 0, got)
	allocate('"$@"; exit 0')
	changed('time', 'false # {src}', **gpu)
	got = final()
	suite.check('one that failed exits 1 under an allocator that exits 0',
		got[0] == 1, got)


def main():
	suite = Suite()

	with tempfile.TemporaryDirectory(prefix='stopped ') as base:
		base = os.path.realpath(base)
		_, work, search = search_of.repository_search(base)
		search_of.finish_setup(search, lambda folder: search_of.set_core(
			autoopt.checkout_dir(search, 1), 1.0))
		os.unlink(os.path.join(search, 'ended.json'))
		# `end` waits for it.
		search_of.write(os.path.join(autoopt.iteration_dir(search, 1),
			'README.md'), 'done\n')
		tr.call([AUTOOPT, 'prove', search, '--make', 'same'])
		config = os.path.join(search, 'config.json')

		with open(config) as handle:
			kept = json.load(handle)

		def changed(key=None, command=None, **values):
			data = json.loads(json.dumps(kept))
			data.update(values)
			if key:
				(data if key == 'command' else data['checks'])[key] = command
			search_of.write(config, json.dumps(data))

		hang = ('sleep 60 & echo $$ $! > "{0}.new"; mv "{0}.new" "{0}"; wait'
			.format(os.path.join(base, 'started')))
		commands = [
			('final', 'time', hang + ' # {src}', [AUTOOPT, 'final', search]),
			('end', 'time', hang + ' # {src}', [AUTOOPT, 'end', search,
				'--reason', 'user']),
			('check', 'compare', hang + ' # {src} {reference}', [AUTOOPT,
				'check', search, '--id', '1']),
			('prove', 'command', hang + ' # {seed} {out}', [AUTOOPT, 'prove',
				search]),
			('check_seeding.py', 'command', hang + ' # {seed} {out}', [SEEDING,
				autoopt.iteration_dir(search, 0)])]

		for name, key, line, command in commands:
			changed(key, line)
			began, left, text = stopped(base, command)
			suite.check('killing `{}` ends its benchmark'.format(name), began
				and not left, 'started {}, left {}\n{}'.format(began, left,
				text[-1500:]))

		changed('command', commands[3][2])
		began, left, text = stopped(base, commands[3][3], signal.SIGINT)
		suite.check('so does Ctrl-C on `prove`', began and not left,
			'started {}, left {}\n{}'.format(began, left, text[-1500:]))

		if sys.platform != 'darwin':
			leased(suite, base, search, commands, changed)

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))

	for line in suite.failed:
		print('  - ' + line)

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
