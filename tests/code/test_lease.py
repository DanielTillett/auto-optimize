#!/usr/bin/env python3
"""Check the GPU lease a benchmark-running script takes for itself
(`autoopt.hold_lease`, `gpu_command`), the `--under` words a stage that runs
as its own unit is started with, that setup does not close on a GPU repository
search with no allocator, and which runs of an iteration take the lease.

	python3 test_lease.py     # a few seconds

No GPU is used: the allocator is a script that sets CUDA_VISIBLE_DEVICES.
"""

import os
import sys
import json
import time
import tempfile
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
# The skill's scripts, which these tests import and run.
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, SCRIPTS)

import autoopt

CHILD = '''import sys, json
sys.path.insert(0, {here!r})
import autoopt
autoopt.LEASE_RETRY_SECONDS = 0.2
print('devices', autoopt.hold_lease(json.loads(sys.argv[1])))
'''

# A run stopped by a signal to the waiting parent alone: it needs a moment to
# clean up.
STOPPED = '''import sys, os, time, signal
sys.path.insert(0, {here!r})
import autoopt
def stop(number, frame):
    raise KeyboardInterrupt('stopped')
signal.signal(signal.SIGTERM, stop)
try:
    autoopt.hold_lease({{'gpu_command': sys.argv[1]}})
    open(sys.argv[2], 'w').close()
    time.sleep(60)
except KeyboardInterrupt:
    if os.environ.get('CUDA_VISIBLE_DEVICES'):
        time.sleep(0.5)
        open(sys.argv[2] + '.clean', 'w').close()
'''

# A run its allocator starts again when it fails: each names its benchmark's
# process.
AGAIN = '''import sys, os, time, signal
sys.path.insert(0, {here!r})
import autoopt
open(sys.argv[2] + '.runs', 'a').write('x')
def main():
    with autoopt.clean_stop():
        try:
            autoopt.hold_lease({{'gpu_command': sys.argv[1]}})
            autoopt.run_shell('echo $$ >> "' + sys.argv[2] + '"; exec sleep '
                '60', None)
        except KeyboardInterrupt:
            return 1
sys.exit(autoopt.run_script(main))
'''

# A script that ends as it is told to under its lease.
ENDS = '''import sys, os, signal
sys.path.insert(0, {here!r})
import autoopt
autoopt.LEASE_RETRY_SECONDS = 0.2
def main():
    autoopt.hold_lease({{'gpu_command': sys.argv[1]}})
    if sys.argv[2] == 'killed':
        os.kill(os.getpid(), signal.SIGKILL)
    if sys.argv[2] == 'crash':
        raise ValueError('crash')
    if sys.argv[2] == 'refusal':
        autoopt.fail('no')
    return int(sys.argv[2])
sys.exit(autoopt.run_script(main))
'''

# A benchmark whose seed reaches nothing: check_seeding.py's FAIL.
SEEDLESS = '''import os, json, argparse
parser = argparse.ArgumentParser()
parser.add_argument('--seed', type=int)
parser.add_argument('--out')
args = parser.parse_args()
os.makedirs(args.out, exist_ok=True)
json.dump({'objective': 0.5}, open(os.path.join(args.out, 'metrics.json'),
	'w'))
'''


class Suite:
	def __init__(self):
		self.passed, self.failed = [], []

	def check(self, name, ok, detail=''):
		if ok:
			self.passed.append(name)
			print('  ok    {}'.format(name))
		else:
			self.failed.append('{}: {}'.format(name, detail))
			print('  FAIL  {} -- {}'.format(name, detail))


def main():
	suite = Suite()

	with tempfile.TemporaryDirectory() as base:
		child = os.path.join(base, 'child.py')
		allocator = os.path.join(base, 'alloc')
		idle = os.path.join(base, 'idle')

		with open(child, 'w') as out:
			out.write(CHILD.format(here=SCRIPTS))

		busy = os.path.join(base, 'busy')

		# `busy` claims nothing on its first call, as an allocator with no GPU
		# free does, and leases on its second.
		for path, line in ((allocator, 'CUDA_VISIBLE_DEVICES=7 exec "$@"'), (
				idle, 'exec "$@"'), (busy, 'if [ -e {0} ]; then '
				'CUDA_VISIBLE_DEVICES=5 exec "$@"; fi; touch {0}; echo none '
				'free >&2; exit 1'.format(os.path.join(base, 'asked')))):
			with open(path, 'w') as out:
				out.write('#!/bin/bash\n[ "$1" = -- ] && shift\n' + line + '\n')

			os.chmod(path, 0o755)

		def held(config, devices=None):
			env = dict((key, value) for key, value in os.environ.items() if key
				not in ('CUDA_VISIBLE_DEVICES', 'AUTOOPT_LEASE_MARK'))

			if devices:
				env['CUDA_VISIBLE_DEVICES'] = devices

			done = subprocess.run([sys.executable, child, json.dumps(config)],
				capture_output=True, text=True, env=env)

			return done.returncode, done.stdout + done.stderr

		code, out = held({'gpu': False})
		suite.check('a search with no GPU needs no lease', code == 0 and
			'devices None' in out, out)
		code, out = held({}, '3')
		suite.check('a lease already held is kept', code == 0 and 'devices 3'
			in out, out)
		code, out = held({})
		suite.check('a GPU search with no lease and no gpu_command is refused, '
			'naming the setting', code != 0 and 'gpu_command' in out and
			'devices' not in out.replace('CUDA_VISIBLE_DEVICES', ''), out)
		code, out = held({'gpu_command': allocator + ' --'})
		suite.check('with gpu_command the script starts again under the '
			'allocator and holds what it set', code == 0 and 'devices 7' in
			out, out)
		code, out = held({'gpu_command': idle + ' --'})
		suite.check('an allocator that does not set CUDA_VISIBLE_DEVICES is '
			'refused, not run in a loop', code != 0 and 'must set it' in out,
			out)

		code, out = held({'gpu_command': busy + ' --'})
		suite.check('an allocator with no GPU free is tried again until it '
			'leases, and the script then runs once', code == 0 and
			out.count('devices 5') == 1 and 'no GPU free; again' in out, out)

		# The allocator either becomes the run or stays and waits for it.
		stopped = os.path.join(base, 'stopped.py')
		with open(stopped, 'w') as out:
			out.write(STOPPED.format(here=SCRIPTS))
		cases = [('becomes', 'exec "$@"', {}), ('waits for', '"$@"; exit 1',
			{})]
		for name, line, extra in cases:
			waiting = os.path.join(base, 'waiting')
			with open(waiting, 'w') as out:
				out.write('#!/bin/bash\nexport CUDA_VISIBLE_DEVICES=7\n' + line
					+ '\n')
			os.chmod(waiting, 0o755)
			ready = os.path.join(base, 'ready ' + name)
			running = subprocess.Popen([sys.executable, stopped, waiting, ready],
				stderr=subprocess.DEVNULL, env={key: value for key, value in
				list(os.environ.items()) + list(extra.items()) if key not in (
				'CUDA_VISIBLE_DEVICES', 'AUTOOPT_LEASE_MARK')})
			limit = time.time() + 30
			while not os.path.exists(ready) and time.time() < limit:
				time.sleep(0.05)
			running.terminate()
			running.wait(30)
			suite.check('killing the waiting parent lets a run clean up under '
				'an allocator that {} it'.format(name), os.path.exists(ready +
				'.clean'))

		ends = os.path.join(base, 'ends.py')
		with open(ends, 'w') as out:
			out.write(ENDS.format(here=SCRIPTS))
		for own in (0, 9):
			with open(waiting, 'w') as out:
				out.write('#!/bin/bash\nexport CUDA_VISIBLE_DEVICES=7\n"$@"\n'
					'exit {}\n'.format(own))
			for how, want in (('0', 0), ('3', 3), ('refusal', 1), ('crash',
					own or 1), ('killed', own or 1)):
				done = subprocess.run([sys.executable, ends, waiting, how],
					capture_output=True, text=True, env={key: value for key,
					value in os.environ.items() if key not in (
					'CUDA_VISIBLE_DEVICES', 'AUTOOPT_LEASE_MARK')})
				suite.check('a leased run\'s end ({}) is not hidden by an '
					'allocator that exits {}'.format(how, own), done.returncode
					== want, (done.returncode, done.stderr[-400:]))

		# The same script by another path.
		link = os.path.join(base, 'link.py')
		os.symlink(ends, link)
		with open(waiting, 'w') as out:
			out.write('#!/bin/bash\necho x >> "{0}.runs"\nexport '
				'CUDA_VISIBLE_DEVICES=7\n"$1" "{0}" "${{@:3}}"\nexit 0\n'
				.format(ends))
		done = subprocess.Popen([sys.executable, link, waiting, '3'],
			stderr=subprocess.DEVNULL, env={key: value for key, value in
			os.environ.items() if key not in ('CUDA_VISIBLE_DEVICES',
			'AUTOOPT_LEASE_MARK')})
		try:
			done.wait(20)
		except subprocess.TimeoutExpired:
			done.kill()
			done.wait()
		with open(ends + '.runs') as handle:
			runs = len(handle.readlines())
		suite.check('a leased run started by its link\'s target runs once',
			(done.returncode, runs) == (3, 1), (done.returncode, runs))

		again = os.path.join(base, 'again.py')
		with open(again, 'w') as out:
			out.write(AGAIN.format(here=SCRIPTS))
		with open(waiting, 'w') as out:
			out.write('#!/bin/bash\nexport CUDA_VISIBLE_DEVICES=7\n"$@" || '
				'"$@"\n')
		ready = os.path.join(base, 'ready again')
		running = subprocess.Popen([sys.executable, again, waiting, ready],
			stderr=subprocess.DEVNULL, env={key: value for key, value in
			os.environ.items() if key not in ('CUDA_VISIBLE_DEVICES',
			'AUTOOPT_LEASE_MARK')})
		limit = time.time() + 30
		while not os.path.exists(ready) and time.time() < limit:
			time.sleep(0.05)
		running.terminate()
		running.wait(40)
		with open(ready) as handle:
			runs = [int(line) for line in handle]
		with open(ready + '.runs') as handle:
			scripts = len(handle.read())
		left = []
		for pid in runs:
			try:
				os.kill(pid, 9)
				left.append(pid)
			except OSError:
				pass
		suite.check('killing the waiting parent also ends a run its allocator '
			'starts again', scripts == 3 and runs and not left, (scripts, runs,
			left))

		# An allocator that runs one of these scripts itself, and has no GPU
		# free the first time.
		with open(waiting, 'w') as out:
			out.write('#!/bin/bash\n"{0}" "{1}/autoopt.py" --help >/dev/null\n'
				'if [ ! -e "{2}" ]; then touch "{2}"; exit 1; fi\nexport '
				'CUDA_VISIBLE_DEVICES=7\n"$@"\n"{0}" "{1}/autoopt.py" --help '
				'>/dev/null\n'.format(sys.executable, SCRIPTS, os.path.join(base,
				'tried')))
		done = subprocess.run([sys.executable, ends, waiting, '3'],
			capture_output=True, text=True, env={key: value for key, value in
			os.environ.items() if key not in ('CUDA_VISIBLE_DEVICES',
			'AUTOOPT_LEASE_MARK')})
		suite.check('a script the allocator runs is not taken for the leased '
			'run', done.returncode == 3 and 'no GPU free; again' in done.stderr,
			(done.returncode, done.stderr[-400:]))

		kept = os.environ.pop('CUDA_VISIBLE_DEVICES', None)

		try:
			work = os.path.join(base, 'search')
			os.makedirs(os.path.join(work, 'autooptimize'))
			with open(os.path.join(work, 'autooptimize', 'config.json'), 'w') \
					as out:
				json.dump({'repo': 'x', 'task': 't', 'command': 'c {iteration} '
					'{seed} {out}', 'objective': {'name': 't', 'direction':
					'min'}}, out)

			with open(os.path.join(work, 'autooptimize', 'ended.json'), 'w') \
					as out:
				json.dump({'winner': {'id': 1}}, out)

			os.environ['AUTOOPT_SKIP_SPEC_CHECK'] = '1'
			root = os.path.join(work, 'autooptimize')
			owed = lambda: [line for line in autoopt.setup_missing(root,
				autoopt.load_config(root)) if 'gpu_command' in line]
			suite.check('setup does not close on a GPU repository search with '
				'no gpu_command', len(owed()) == 1, owed())

			# `check --id` runs the iteration's code, in the compare and in the
			# first call.
			work = os.path.join(base, 'checked')
			subprocess.run([sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
				'init', work, '--task', 't', '--command', 'python3 bench.py '
				'--seed {seed} --out {out}', '--objective', 'score',
				'--direction', 'max', '--runs', '1', '--gpu-command',
				allocator + ' --'], check=True, capture_output=True)
			root = os.path.join(work, 'autooptimize')
			with open(os.path.join(root, 'iterations', '0', 'bench.py'), 'w') \
					as out:
				out.write(SEEDLESS)
			subprocess.run([sys.executable, os.path.join(SCRIPTS,
				'run_iteration.py'), os.path.join(root, 'iterations', '0')],
				check=True, capture_output=True, timeout=300)
			path = os.path.join(root, 'config.json')
			with open(path) as infile:
				config = json.load(infile)
			config['checks'] = {'compare': 'touch {reference}/saved && echo '
				'devices $CUDA_VISIBLE_DEVICES', 'first_call': 'echo 0.01'}
			with open(path, 'w') as out:
				json.dump(config, out)

			def check(identifier):
				done = subprocess.run([sys.executable, os.path.join(SCRIPTS,
					'autoopt.py'), 'check', work, '--id', identifier],
					capture_output=True, text=True, timeout=300)
				return done.returncode, done.stdout + done.stderr

			code, out = check('0')
			suite.check('check --id runs both checks under a lease', code == 0
				and 'cold first call' in out and 'pass (devices 7)' in out, out)
			code, out = check('9')
			suite.check('an iteration with no result is refused before a lease',
				code != 0 and 'needs a result.json' in out and
				'no GPU lease held' not in out, out)

			# check_seeding.py started again under gpu_command: the run under
			# the lease gives the verdict and writes setup/seeding.log.
			work = os.path.join(base, 'seeding')
			subprocess.run([sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
				'init', work, '--task', 't', '--command', 'python3 bench.py '
				'--seed {seed} --out {out}', '--objective', 'score',
				'--direction', 'max', '--gpu-command', allocator + ' --'],
				check=True, capture_output=True)
			zero = os.path.join(work, 'autooptimize', 'iterations', '0')
			with open(os.path.join(zero, 'bench.py'), 'w') as out:
				out.write(SEEDLESS)
			done = subprocess.run([sys.executable, os.path.join(SCRIPTS,
				'check_seeding.py'), zero], capture_output=True, text=True,
				timeout=300, env=dict((key, value) for key, value in
				os.environ.items() if key != 'AUTOOPT_LEASE_MARK'))
			with open(os.path.join(work, 'autooptimize', 'setup',
					'seeding.log')) as log:
				log = log.read()
			suite.check('check_seeding.py under gpu_command exits with the '
				'FAIL (2) its leased run gave, and that run\'s log is whole',
				done.returncode == 2 and [line for line in log.splitlines()
				if 'exit ' in line] == ['exit 2'], 'exit {}\n{}'.format(
				done.returncode, log[-600:]))

			# run_iteration.py: whatever is measured is measured under a lease.
			work = os.path.join(base, 'runs')
			subprocess.run([sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
				'init', work, '--task', 't', '--command', 'python3 bench.py '
				'--seed {seed} --out {out}', '--objective', 'score',
				'--direction', 'max', '--runs', '1', '--gpu-command',
				allocator + ' --'], check=True, capture_output=True)
			root = os.path.join(work, 'autooptimize')
			zero = os.path.join(root, 'iterations', '0')
			with open(os.path.join(zero, 'bench.py'), 'w') as out:
				out.write(SEEDLESS)

			def run(count):
				"""The exit code, whether it leased, the seeds, the output."""

				done = subprocess.run([sys.executable, os.path.join(SCRIPTS,
					'run_iteration.py'), zero, '--runs', str(count)],
					capture_output=True, text=True, timeout=300)
				return (done.returncode, 'no GPU lease held' in done.stderr,
					(autoopt.load_result(root, 0) or {}).get('n_runs'),
					done.stdout + done.stderr)

			for count, leased, name in (
					(1, True, 'a run to be measured is leased'),
					(1, False, 'a saved run is read again without a lease'),
					(2, True, 'a run past runs_per_iteration is leased'),
					(2, False, 'and is read again without one')):
				got = run(count)
				suite.check(name, got[:3] == (0, leased, count), got)

			for count in (0, -1):
				got = run(count)
				suite.check('--runs {} is refused'.format(count), got[0] != 0
					and not got[1] and 'at least 1' in got[3], got)

			path = os.path.join(root, 'config.json')
			with open(path) as infile:
				config = json.load(infile)
			config['checks'] = dict(config.get('checks') or {},
				first_call='echo 0.01')
			with open(path, 'w') as out:
				json.dump(config, out)

			for leased, name in ((True, 'a first-call check not yet made is '
					'leased'), (False, 'and is read again without a lease')):
				got = run(2)
				suite.check(name, got[:3] == (0, leased, 2) and 'cold' in got[3],
					got)

			# The runs are saved, and code runs for another reason. Each
			# command writes down the devices it saw.
			seen = os.path.join(base, 'seen')
			record = 'echo "{{}}[$CUDA_VISIBLE_DEVICES]" >> {}'.format(seen)

			def devices(*command):
				"""The exit code and what ran, on which devices."""

				open(seen, 'w').close()
				done = subprocess.run([sys.executable] + list(command),
					capture_output=True, text=True, timeout=300)
				with open(seen) as infile:
					return done.returncode, sorted(set(infile.read().split())), \
						done.stdout + done.stderr

			def configure(**changes):
				with open(path) as infile:
					config = json.load(infile)
				config.update(changes)
				with open(path, 'w') as out:
					json.dump(config, out)

			def compare(word):
				return {'compare': record.format(word) + '; touch '
					'{reference}/saved'}

			runner = (os.path.join(SCRIPTS, 'run_iteration.py'), zero)
			check = (os.path.join(SCRIPTS, 'autoopt.py'), 'check', work)
			configure(checks=compare('one'))
			got = devices(*runner)
			suite.check('the runner caches A0\'s compare outputs under a lease',
				got[:2] == (0, ['one[7]']), got)
			configure(checks=compare('two'))
			got = devices(*check, '--reference')
			suite.check('so does check --reference', got[:2] == (0,
				['two[7]']), got)
			got = devices(*check, '--reference')
			suite.check('which leases nothing when they are cached',
				got[:2] == (0, []) and 'no GPU lease held' not in got[2], got)
			got = devices(*runner)
			suite.check('a compare on saved runs is leased', got[:2] == (0,
				['two[7]']), got)
			configure(tests={'command': record.format('tests'),
				'timeout_seconds': 60})
			got = devices(*runner, '--full-tests')
			suite.check('so are the unit tests', got[:2] == (0, ['tests[7]']),
				got)
			got = devices(*runner, '--full-tests')
			suite.check('and both are read again without a lease', got[:2] == (0,
				[]) and 'no GPU lease held' not in got[2], got)

			for flag, value in (('--floor', 'nan'), ('--after',
					'{"pair_cap_hours": NaN}'), ('--after',
					'{"budget_hours": 1e999}')):
				done = subprocess.run([sys.executable, os.path.join(SCRIPTS,
					'autoopt.py'), 'init', os.path.join(base, 'refused'),
					'--task', 't', '--command', 'true {seed} {out}',
					'--objective', 'score', '--direction', 'min', '--no-gpu',
					flag, value], capture_output=True, text=True)
				suite.check('init {} {} is refused'.format(flag, value),
					done.returncode != 0 and 'finite' in done.stderr,
					done.stderr[-300:])
		finally:
			if kept is not None:
				os.environ['CUDA_VISIBLE_DEVICES'] = kept

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))

	for line in suite.failed:
		print('  - ' + line)

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
