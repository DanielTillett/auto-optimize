#!/usr/bin/env python3
"""A kill sent to a command alone, or to the pid `--background` prints, ends
the benchmark it runs, and a command under a GPU lease exits with its own code,
not its allocator's.

	python3 test_stopped.py

No GPU is used: the allocator is a script that sets CUDA_VISIBLE_DEVICES.
"""

import json
import os
import re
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
import test_runner as tr
from test_lease import Suite

AUTOOPT = tr.AUTOOPT
SEEDING = os.path.join(os.path.dirname(AUTOOPT), 'check_seeding.py')


# A benchmark that says its own time, a compare and a timing that pass.
CORE = 'SECONDS = {!r}\n'
BENCH = '''import argparse, json, os
parser = argparse.ArgumentParser()
parser.add_argument('--src', default='.')
parser.add_argument('--seed', type=int)
parser.add_argument('--out')
args = parser.parse_args()
values = {}
exec(open(os.path.join(args.src, 'pkg', 'core.py')).read(), values)
os.makedirs(args.out, exist_ok=True)
json.dump({'objective': values['SECONDS'] + args.seed % 7 * 1e-4},
	open(os.path.join(args.out, 'metrics.json'), 'w'))
'''
COMPARE = '''import os, sys
if os.environ.get('AUTOOPT_WRITE_REFERENCE') == '1':
	open(os.path.join(sys.argv[2], 'outputs.txt'), 'w').write('1')
print('1 of 1 outputs identical')
'''
TIME = '''import os, sys
values = {}
exec(open(os.path.join(sys.argv[1], 'pkg', 'core.py')).read(), values)
print(values['SECONDS'])
'''

# The runner on two devices, told to stop as its threads sample the CPUs before
# their runs.
SAMPLING = '''import signal, sys, threading, time
sys.path.insert(0, {!r})
import autoopt, run_iteration
def sample(self, seconds):
    if threading.current_thread() is not threading.main_thread():
        print('sampling', flush=True)
        signal.pthread_kill(threading.main_thread().ident, signal.SIGTERM)
        time.sleep(1)
autoopt.CpuSampler.sample = sample
run_iteration.leased_devices = lambda config, count: ['0', '1']
sys.exit(autoopt.run_script(lambda: run_iteration.main(sys.argv[1:])))
'''


def write(path, text):
	os.makedirs(os.path.dirname(path), exist_ok=True)

	with open(path, 'w') as out:
		out.write(text)


def commit(repo):
	tr.git('-C', repo, 'add', '-A')
	tr.git('-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit',
		'-q', '-m', 'edit')


def make_search(base):
	"""A repository search whose A1 is faster than A0 and is the root."""

	original = os.path.join(base, 'original')
	write(os.path.join(original, 'pkg', 'core.py'), CORE.format(2.0))
	tr.git('init', '-q', '-b', 'main', original)
	commit(original)
	write(os.path.join(base, 'bench.py'), BENCH)
	work = os.path.join(base, 'work')
	search = os.path.join(work, 'autooptimize')
	tr.call([AUTOOPT, 'init', work, '--task', 'test', '--repo', original,
		'--copy', os.path.join(base, 'bench.py'), '--command', 'python3 '
		'"{}/harness/bench.py" --src {{src}} --seed {{seed}} --out {{out}}'
		.format(search), '--objective', 'latency', '--direction', 'min',
		'--no-gpu', '--runs', '3', '--promote', 'orchestrator'])
	checks = os.path.join(search, 'checks')
	write(os.path.join(checks, 'compare.py'), COMPARE)
	write(os.path.join(checks, 'time_one.py'), TIME)
	tr.call([AUTOOPT, 'config', search, '--set', 'checks.compare=python3 '
		'"{}/compare.py" {{src}} {{reference}}'.format(checks), '--set',
		'checks.time=python3 "{}/time_one.py" {{src}}'.format(checks),
		'--reason', 'test'])
	tr.call([tr.RUNNER, autoopt.iteration_dir(search, 0)])
	tr.call([AUTOOPT, 'new', search, '--id', '1', '--parent', '0', '--title',
		'faster', '--category', 'MICRO'])
	checkout = autoopt.checkout_dir(search, 1)
	write(os.path.join(checkout, 'pkg', 'core.py'), CORE.format(1.0))
	commit(checkout)
	tr.call([tr.RUNNER, autoopt.iteration_dir(search, 1)])
	tr.call([AUTOOPT, 'check', search, '--id', '1'])
	tr.call([AUTOOPT, 'promote', search, '--id', '1'])
	# `end` waits for it.
	write(os.path.join(autoopt.iteration_dir(search, 1), 'README.md'),
		'done\n')
	return search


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


def stopped_detached(base, command, log):
	"""The same for one started in the background: `(started, what is left,
	its log)`."""

	started = os.path.join(base, 'started')
	out = tr.call(command, expect=(0,))
	pid = int(re.search(r'\(pid (\d+)\)', out).group(1))
	limit = time.time() + 60

	while (not os.path.exists(started) and tr.alive(pid)
			and time.time() < limit):
		time.sleep(0.05)

	try:
		os.kill(pid, signal.SIGTERM)
	except OSError:
		pass

	ended(pid)
	began = os.path.exists(started)
	left = tr.survivors(started) if began else []

	if began:
		os.unlink(started)

	return began, left, settled(log)


def ended(pid):
	limit = time.time() + 30

	while tr.alive(pid) and time.time() < limit:
		time.sleep(0.05)


def settled(log):
	"""The log once anything still writing to it has had time to."""

	time.sleep(0.6)

	with open(log) as handle:
		return handle.read()


def background(suite, base, search, hang, changed):
	zero = autoopt.iteration_dir(search, 0)
	probe = os.path.join(search, 'bg.log')
	quiet = {'external_validation': {'command': hang + ' # {iteration} {out}',
		'approved': True, 'measures': ['m']}}
	os.environ['AUTOOPT_SKIP_QUIET_CHECK'] = '1'

	for name, key, line, command, log in (
			('final', 'time', hang + ' # {src}', [AUTOOPT, 'final', search],
				os.path.join(search, 'final.log')),
			('prove', 'command', hang + ' # {seed} {out}', [AUTOOPT, 'prove',
				search], os.path.join(search, 'setup', 'prove-gates.log')),
			# Two runs at once, each adding its processes.
			('width', 'command', hang.replace('> ', '>> ', 1).replace('mv ',
				'sleep 1; mv ') + ' # {seed} {out}', [AUTOOPT, 'width', search,
				'--counts', '2', '--reps', '1'], os.path.join(search, 'setup',
				'width.log')),
			('validate', None, None, [AUTOOPT, 'validate', search, '--id', '0'],
				os.path.join(search, 'validations', 'validate.log')),
			('run_iteration.py', 'command', hang + ' # {seed} {out}', [tr.RUNNER,
				zero, '--rerun'], os.path.join(zero, 'probe', 'runner.log'))):
		changed(key, line, **quiet)
		began, left, text = stopped_detached(base, command + ['--background'],
			log)
		suite.check('killing the pid of `{} --background` ends its benchmark'
			.format(name), began and not left, 'started {}, left {}\n{}'.format(
			began, left, text[-1500:]))
		suite.check('and its log ends by saying so', re.search(
			r'^exit [1-9]\d*\n\Z', text, re.M), text[-600:])

	# A line of several commands, none of them the skill's.
	began, left, text = stopped_detached(base, [AUTOOPT, 'bg', search, probe,
		'true; ' + hang + '; true'], probe)
	suite.check('so does the pid of `bg`', began and not left and re.search(
		r'^exit 143\n\Z', text, re.M), (began, left, text))
	changed()

	allocator = os.path.join(base, 'alloc')
	write(allocator, '#!/bin/bash\nexport CUDA_VISIBLE_DEVICES=7'
		'\n"$@"; exit 1\n')
	os.chmod(allocator, 0o755)
	changed('time', hang + ' # {src}', gpu=True, gpu_command=shlex.quote(
		allocator))
	began, left, text = stopped_detached(base, [AUTOOPT, 'final', search,
		'--background'], os.path.join(search, 'final.log'))
	suite.check('so does the pid of `final --background` under a GPU lease',
		began and not left and re.search(r'^exit [1-9]\d*\n\Z', text, re.M),
		(began, left, text[-800:]))
	changed()

	tr.call([AUTOOPT, 'bg', search, probe, 'echo said; exit 7'])

	for _ in range(200):
		with open(probe) as handle:
			text = handle.read()
		if 'exit' in text:
			break
		time.sleep(0.05)

	suite.check('a background command left alone logs its output and code',
		text == 'said\nexit 7\n', text)


def promoting(suite, base, search, hang, changed):
	"""The runner, killed alone while the promote it started profiles."""

	changed()
	tr.call([AUTOOPT, 'new', search, '--id', '2', '--parent', '1', '--title',
		'faster still', '--category', 'MICRO'])
	checkout = autoopt.checkout_dir(search, 2)
	write(os.path.join(checkout, 'pkg', 'core.py'), CORE.format(0.5))
	commit(checkout)
	changed('profile', hang + ' # {src} {out}', promote='auto')
	began, left, text = stopped(base, [tr.RUNNER, autoopt.iteration_dir(search,
		2)])
	suite.check('killing the runner as it promotes ends the profile', began and
		not left, 'started {}, left {}\n{}'.format(began, left, text[-1500:]))


def leased(suite, base, search, commands, changed):
	"""The same commands under an allocator that stays, whose exit code is its
	own."""

	allocator = os.path.join(base, 'alloc')

	def allocate(line):
		write(allocator, '#!/bin/bash\nexport CUDA_VISIBLE_DEVICES=7\n'
			+ line + '\n')
		os.chmod(allocator, 0o755)

	gpu = {'gpu': True, 'gpu_command': shlex.quote(allocator)}
	allocate('"$@"; exit 1')

	for name, key, line, command in commands:
		if name == 'profile':
			continue
		changed(key, line, **gpu)
		began, left, text = stopped(base, command)
		suite.check('killing `{}` as it waits for its lease ends the leased '
			'benchmark'.format(name), began and not left, 'started {}, left {}'
			'\n{}'.format(began, left, text[-1500:]))

	def final():
		done = subprocess.run([sys.executable, AUTOOPT, 'final', search],
			capture_output=True, text=True, env=environment())
		return done.returncode, (done.stdout + done.stderr)[-1500:]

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


def starting(suite, base, search, changed):
	"""A kill that comes before the runs of parallel threads start."""

	script = os.path.join(base, 'starts.py')
	began = os.path.join(base, 'began')
	write(script, SAMPLING.format(tr.SCRIPTS))
	changed('command', 'echo x >> "{}"; exit 1 # {{seed}} {{out}}'.format(began))
	done = subprocess.run([sys.executable, script, autoopt.iteration_dir(search,
		0), '--rerun'], capture_output=True, text=True, env=environment(),
		timeout=120)
	suite.check('a kill before parallel runs start starts none', 'sampling' in
		done.stdout and 'KeyboardInterrupt' in done.stderr and not
		os.path.exists(began),
		(done.returncode, (done.stdout + done.stderr)[-1500:]))
	changed()


def main():
	suite = Suite()
	# A shell ignores Ctrl-C for its background jobs, and so would all that this
	# starts.
	signal.signal(signal.SIGINT, signal.default_int_handler)

	with tempfile.TemporaryDirectory(prefix='stopped ') as base:
		base = os.path.realpath(base)
		search = make_search(base)
		tr.call([AUTOOPT, 'prove', search, '--make', 'same'])
		config = os.path.join(search, 'config.json')

		with open(config) as handle:
			kept = json.load(handle)

		def changed(key=None, command=None, **values):
			data = json.loads(json.dumps(kept))
			data.update(values)
			if key:
				(data if key == 'command' else data['checks'])[key] = command
			write(config, json.dumps(data))

		hang = ('sleep 60 & echo $$ $! > "{0}.new"; mv "{0}.new" "{0}"; wait'
			.format(os.path.join(base, 'started')))
		commands = [
			('final', 'time', hang + ' # {src}', [AUTOOPT, 'final', search]),
			('end', 'time', hang + ' # {src}', [AUTOOPT, 'end', search,
				'--reason', 'user']),
			('check', 'compare', hang + ' # {src} {reference}', [AUTOOPT,
				'check', search, '--id', '1']),
			('profile', 'profile', hang + ' # {src} {out}', [AUTOOPT, 'profile',
				search]),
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

		changed('command', commands[4][2])
		began, left, text = stopped(base, commands[4][3], signal.SIGINT)
		suite.check('so does Ctrl-C on `prove`', began and not left,
			'started {}, left {}\n{}'.format(began, left, text[-1500:]))

		began, left, text = stopped(base, commands[4][3], signal.SIGHUP)
		suite.check('and closing its terminal', began and not left,
			'started {}, left {}\n{}'.format(began, left, text[-1500:]))

		changed('first_call', commands[0][2])
		began, left, text = stopped(base, [AUTOOPT, 'check', search, '--id',
			'1'])
		suite.check('killing `check` ends its first-call timing', began and not
			left, 'started {}, left {}\n{}'.format(began, left, text[-1500:]))
		background(suite, base, search, hang, changed)
		starting(suite, base, search, changed)

		leased(suite, base, search, commands, changed)
		promoting(suite, base, search, hang, changed)

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))

	for line in suite.failed:
		print('  - ' + line)

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
