#!/usr/bin/env python3
"""`autoopt.py recheck`: whether a shipped winner's gain holds in today's
code, in a repository search and in one of copied files.

	python3 test_recheck.py

The code under test states its own output and time, and the task's scripts
print them, so no verdict here depends on how busy the machine is.
"""

import hashlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, SCRIPTS)
sys.path.insert(0, HERE)

import autoopt
import test_runner as tr
from test_lease import Suite

AUTOOPT, RUNNER = tr.AUTOOPT, tr.RUNNER

CORE = 'SECONDS = {seconds!r}\nOUTPUT = {output!r}\n'
SAME = {'first': 1, 'second': 2}
READ = """\
import os, sys, json
sys.dont_write_bytecode = True
def core(src):
	values = {}
	exec(open(os.path.join(src, 'pkg', 'core.py')).read(), values)
	return values
"""
BENCH = READ + """
import argparse
parser = argparse.ArgumentParser()
parser.add_argument('--src', default='.')
parser.add_argument('--seed', type=int)
parser.add_argument('--out')
args = parser.parse_args()
os.makedirs(args.out, exist_ok=True)
json.dump({'objective': core(args.src)['SECONDS'] + args.seed % 7 * 1e-4},
	open(os.path.join(args.out, 'metrics.json'), 'w'))
"""
# It writes in the reference folder, as a script that keeps a lock or a cache
# does: a recheck's must not reach the search.
COMPARE = READ + """
src, reference = sys.argv[1:3]
path = os.path.join(reference, 'outputs.json')
found = core(src)['OUTPUT']
if os.environ.get('AUTOOPT_WRITE_REFERENCE') == '1':
	json.dump(found, open(path, 'w')); sys.exit(0)
if found == 'crash':
	print('it crashed'); sys.exit(2)
open(os.path.join(reference, 'written.lock'), 'a').write('x')
known = json.load(open(path))
bad = [name for name in known if found.get(name) != known[name]]
for name in known:
	print(name, 'differs' if name in bad else 'identical')
print('{} of {} inputs differ'.format(len(bad), len(known)))
sys.exit(1 if bad else 0)
"""
TIME = READ + """
values = core(sys.argv[1])
if values['OUTPUT'] != {'first': 1, 'second': 2} and len(sys.argv) < 3:
	sys.exit('the output is wrong')
print(values['SECONDS'])
"""


def write(path, text):
	os.makedirs(os.path.dirname(path), exist_ok=True)

	with open(path, 'w') as out:
		out.write(text)


def set_core(folder, seconds, output=None):
	write(os.path.join(folder, 'pkg', 'core.py'), CORE.format(seconds=seconds,
		output=SAME if output is None else output))


def commit(repo, message='edit'):
	tr.git('-C', repo, 'add', '-A')
	tr.git('-C', repo, '-c', 'user.name=t', '-c', 'user.email=t@t', 'commit',
		'-q', '--allow-empty', '-m', message)


def snapshot(*folders):
	"""Every file's content, mode and link target, but for what a recheck may
	write: its own folder and the search's lock files."""

	found = {}

	for folder in folders:
		for path, names, files in os.walk(folder):
			names[:] = [name for name in names if name != 'rechecks']
			for name in files:
				full = os.path.join(path, name)
				if name in ('end.lock', 'lifecycle.lock'):
					continue
				if os.path.islink(full):
					found[full] = os.readlink(full)
				else:
					with open(full, 'rb') as handle:
						found[full] = (os.stat(full).st_mode, hashlib.sha256(
							handle.read()).hexdigest())

	return found


def finish_setup(search, winner_edit):
	"""The checks, A0 measured, and a winner A1 made by `winner_edit`."""

	checks = os.path.join(search, 'checks')
	write(os.path.join(checks, 'compare.py'), COMPARE)
	write(os.path.join(checks, 'time_one.py'), TIME)
	tr.call([AUTOOPT, 'config', search, '--set',
		'checks.compare=python3 "{}/compare.py" {{src}} {{reference}}'.format(
			checks), '--set', 'checks.time=python3 {}/time_one.py {{src}}'.format(
			checks.replace(' ', '\\ ')), '--reason', 'test'])
	tr.call([RUNNER, autoopt.iteration_dir(search, 0)])
	tr.call([AUTOOPT, 'new', search, '--id', '1', '--parent', '0', '--title',
		'faster', '--category', 'MICRO'])
	winner_edit(autoopt.iteration_dir(search, 1))
	tr.call([RUNNER, autoopt.iteration_dir(search, 1)])
	tr.call([AUTOOPT, 'check', search, '--id', '1'])
	tr.call([AUTOOPT, 'promote', search, '--id', '1'])
	tr.fake_end(search, 1)


INIT = ['--objective', 'latency', '--direction', 'min', '--no-gpu', '--runs',
	'3', '--promote', 'orchestrator']


def repository_search(base):
	original = os.path.join(base, 'original')
	set_core(original, 2.0)
	tr.git('init', '-q', '-b', 'main', original)
	# Git's own upkeep, in the background, would change what is compared.
	for key in ('maintenance.auto', 'gc.auto'):
		tr.git('-C', original, 'config', key, '0')
	commit(original)
	harness = os.path.join(base, 'bench.py')
	write(harness, BENCH)
	work = os.path.join(base, 'repository search')
	search = os.path.join(work, 'autooptimize')
	tr.call([AUTOOPT, 'init', work, '--task', 'test', '--repo', original,
		'--copy', harness, '--command', 'python3 "{}/harness/bench.py" --src '
		'{{src}} --seed {{seed}} --out {{out}}'.format(search)] + INIT)
	return original, work, search


def recheck(work, *extra, env=None):
	"""`(exit code, record or None, all that was printed)`."""

	done = subprocess.run([sys.executable, AUTOOPT, 'recheck', work, '--json']
		+ list(extra), capture_output=True, text=True, env=env)
	record = json.loads(done.stdout) if done.stdout.strip() else None

	return done.returncode, record, done.stdout + done.stderr


def expect(suite, name, got, code, verdict):
	found = (got[0], (got[1] or {}).get('verdict'))
	suite.check(name, found == (code, verdict), '{}\n{}'.format(found,
		got[2][-1500:]))


def repository_mode(suite, base):
	original, work, search = repository_search(base)
	compare = os.path.join(search, 'checks')
	os.makedirs(compare, exist_ok=True)
	finish_setup(search, lambda folder: set_core(os.path.join(folder, 'src'),
		1.0))
	before = snapshot(search)

	expect(suite, 'code the winner never reached matches the original',
		recheck(work), 1, 'matches original')

	set_core(original, 1.0)
	got = recheck(work)
	suite.check('an uncommitted change is not what is tested', got[1]
		['verdict'] == 'matches original', got[2])
	commit(original)
	mine = snapshot(original)
	got = recheck(work)
	expect(suite, 'the shipped change holds', got, 0, 'holds')
	suite.check('and is found in today\'s code, with no second timing against '
		'the same files', got[1]['change'] == {'files': 1, 'as_left': 1}
		and 'winner_timing' not
		in got[1], got[1])
	suite.check('the user\'s repository is left as it was', snapshot(original)
		== mine)

	write(os.path.join(original, 'NEW.md'), 'x\n')
	commit(original)
	got = recheck(work)
	expect(suite, 'an unrelated later commit does not lose the gain', got, 0,
		'holds')
	suite.check('and today\'s code is timed against the winner too, for '
		'information', got[1]['winner_timing']['verdict'] ==
		'no difference resolved', got[1].get('winner_timing'))

	set_core(original, 2.0)
	commit(original)
	got = recheck(work)
	expect(suite, 'the change undone beside an unrelated one is timed, and '
		'not called a gain', got, 2, 'unknown')
	suite.check('its change is reported as gone', got[1]['change'] ==
		{'files': 1, 'as_left': 0}, got[1]['change'])
	expect(suite, '--ref picks another commit', recheck(work, '--ref',
		'main~2'), 0, 'holds')
	clone = os.path.join(base, 'clone')
	tr.git('clone', '-q', original, clone)
	set_core(clone, 3.0)
	commit(clone)
	expect(suite, '--repo picks another repository, here slower', recheck(work,
		'--repo', clone), 1, 'slower than original')

	set_core(original, 1.0, {'first': 1, 'second': 3})
	commit(original)
	got = recheck(work)
	expect(suite, 'an output that differs is reported', got, 1,
		'output differs')
	suite.check('naming it, with the timing script\'s refusal reported',
		got[1]['compare']['lines'] == ['second differs'] and not got[1]
		['timing']['measured'], got[1])
	plain = 'python3 "{}/time_one.py" {{src}} plain'.format(compare)
	got = recheck(work, '--time', plain)
	expect(suite, 'and stays the verdict when --time can time it', got, 1,
		'output differs')
	suite.check('though the speed is measured', got[1]['timing']['verdict'] ==
		'B better', got[1]['timing'])
	expect(suite, '--accept excuses the output it names', recheck(work,
		'--time', plain, '--accept', 'second'), 0, 'holds')
	expect(suite, 'not one it does not name', recheck(work, '--time', plain,
		'--accept', 'first'), 1, 'output differs')
	expect(suite, 'nor on part of a name', recheck(work, '--time', plain,
		'--accept', 'sec'), 1, 'output differs')
	got = recheck(work, '--time', plain, '--accept', 'second', '--accept',
		'third')
	suite.check('a name the compare never prints is refused, saying so',
		got[0] == 1 and 'does not name' in got[1]['compare']['not_accepted'],
		got[2][-800:])

	set_core(original, 1.0, 'crash')
	commit(original)
	expect(suite, 'a compare that crashes settles nothing', recheck(work), 2,
		'unknown')

	set_core(original, 1.0)
	commit(original)
	suite.check('the search is byte for byte as it was', snapshot(search) ==
		before, sorted(set(snapshot(search).items()) ^ set(before.items()))[:6])
	runs = os.listdir(os.path.join(search, 'rechecks'))
	suite.check('each recheck leaves its record and logs, and no code', runs and
		not [name for name in runs if os.path.exists(os.path.join(search,
			'rechecks', name, 'work'))] and all(os.path.exists(os.path.join(
			search, 'rechecks', name, 'recheck.json')) for name in runs), runs)

	refusals(suite, base, original, work, search)
	hazards(suite, base, original, work, search)
	suite.check('nor does any of that change the search', snapshot(search) ==
		before, sorted(set(snapshot(search).items()) ^ set(before.items()))[:6])


def killed(work, base, search, env=None):
	"""Whether a recheck stopped while it times ends all it started."""

	started = os.path.join(base, 'started')
	running = subprocess.Popen([sys.executable, AUTOOPT, 'recheck', work,
		'--time', 'echo $$ > "{0}.new"; mv "{0}.new" "{0}"; sleep 60 # '
		'{{src}}'.format(started)], stdout=subprocess.DEVNULL,
		stderr=subprocess.DEVNULL, env=env)
	limit = time.time() + 60

	while not os.path.exists(started) and time.time() < limit:
		time.sleep(0.05)

	running.send_signal(signal.SIGTERM)
	code = running.wait(60)
	left = tr.survivors(started)
	os.unlink(started)
	runs = os.path.join(search, 'rechecks')

	return (code not in (0, 1) and not left and all(
		os.path.exists(os.path.join(runs, name, 'recheck.json')) for name in
		os.listdir(runs)))


def refusals(suite, base, original, work, search):
	config = os.path.join(search, 'config.json')

	with open(config) as handle:
		kept = handle.read()

	def changed(**values):
		data = json.loads(kept)
		data.update(values)
		write(config, json.dumps(data))

	cap = dict(json.loads(kept).get('after') or {}, pair_cap_hours=1e-9)
	changed(after=cap)
	expect(suite, 'a timing over the search\'s cap settles nothing', recheck(
		work), 2, 'unknown')
	write(config, kept)

	got = recheck(work, '--ref', 'no-such-branch')
	suite.check('a missing ref is refused with exit 2, not 1', got[0] == 2 and
		'no commit no-such-branch' in got[2], got)
	got = recheck(work, '--repo', os.path.join(base, 'nowhere'))
	suite.check('so is a missing repository', got[0] == 2 and got[1] is None,
		got)
	runs = os.listdir(os.path.join(search, 'rechecks'))
	suite.check('a refusal leaves no folder', all(os.path.exists(os.path.join(
		search, 'rechecks', name, 'recheck.json')) for name in runs), runs)

	changed(objective=dict(json.loads(kept)['objective'], direction='max'))
	got = recheck(work)
	suite.check('a search for something other than time is refused', got[0] == 2
		and 'time objective' in got[2], got)
	write(config, kept)

	ship = os.path.join(work, 'ship', 'branch.json')
	write(ship, json.dumps({'id': 1, 'repo': os.path.join(base, 'clone')}))
	got = recheck(work)
	suite.check('a winner shipped to another repository needs --repo', got[0]
		== 2 and 'pass --repo' in got[2], got)
	os.unlink(ship)

	# A search made on a clone holding step 1's tests: the real original is the
	# one that step recorded, here the slower repository.
	suite_record = autoopt.work_path(work, 'tests-branch')
	write(suite_record, json.dumps({'path': os.path.join(base, 'clone'),
		'branch': 'main', 'commit': 'x'}))
	expect(suite, 'a search on a test suite\'s clone rechecks the real '
		'original', recheck(work), 1, 'slower than original')
	os.unlink(suite_record)

	suite.check('a killed recheck leaves no folder, verdict or process', killed(
		work, base, search), 'left something running or behind')

	# Under gpu_command the command starts itself again: with a lock already
	# held, the second one would refuse.
	if sys.platform != 'darwin':
		allocator = os.path.join(base, 'alloc')
		write(allocator, '#!/bin/bash\nCUDA_VISIBLE_DEVICES=7 exec "$@"\n')
		os.chmod(allocator, 0o755)
		changed(gpu=True, gpu_command=shlex.quote(allocator))
		env = {key: value for key, value in os.environ.items() if key not in (
			'CUDA_VISIBLE_DEVICES', 'AUTOOPT_LEASE_MARK')}
		expect(suite, 'a GPU search is rechecked under its lease', recheck(work,
			env=env), 0, 'holds')
		suite.check('and a kill reaches the run under the lease', killed(work,
			base, search, env), 'left something running or behind')
		# One that stays, and has an exit code of its own.
		write(allocator, '#!/bin/bash\nCUDA_VISIBLE_DEVICES=7 "$@" || exit 1\n')
		suite.check('also through an allocator that waits for it', killed(work,
			base, search, env), 'left something running or behind')
		got = recheck(work, '--ref', 'no-such-branch', env=env)
		suite.check('whose exit code does not replace the refusal\'s', got[0]
			== 2 and 'no commit' in got[2], got)
		write(config, kept)

	outputs = os.path.join(search, 'reference', 'checks', 'outputs',
		'outputs.json')

	with open(outputs) as handle:
		cached = handle.read()

	write(outputs, json.dumps({'first': 9, 'second': 2}))
	got = recheck(work)
	expect(suite, 'cached outputs the original itself fails settle nothing',
		got, 2, 'unknown')
	suite.check('and the reason names the original', 'original no longer passes'
		in got[1].get('why', ''), got[1])
	write(outputs, cached)

	os.rename(os.path.join(search, 'ended.json'), os.path.join(base, 'ended'))
	got = recheck(work)
	suite.check('a search that has not ended is refused', got[0] == 2 and
		'has not ended' in got[2], got)
	os.rename(os.path.join(base, 'ended'), os.path.join(search, 'ended.json'))


def hazards(suite, base, original, work, search):
	"""What once gave a wrong verdict, or wrote outside the recheck."""

	checks = os.path.join(search, 'checks')
	probe = 'python3 "{}/time_one.py" {{src}} plain'.format(checks)

	# The names the recheck uses for itself, already taken beside the search.
	taken = os.path.join(work, 'trees', 'today', 'pkg', 'core.py')
	write(taken, 'mine\n')
	recheck(work)
	with open(taken) as handle:
		suite.check('a user\'s folder beside the search is not written to',
			handle.read() == 'mine\n')
	shutil.rmtree(os.path.join(work, 'trees'))

	here = os.path.join(base, 'here')
	os.makedirs(here)
	done = subprocess.run([sys.executable, AUTOOPT, 'recheck', work, '--time',
		'touch made; ' + probe], cwd=here, capture_output=True, text=True)
	suite.check('a timing script\'s relative files stay out of the caller\'s '
		'folder', done.returncode == 0 and not os.listdir(here), done.stdout +
		done.stderr)

	# By another name for the same folder, both ways round.
	alias = os.path.join(base, 'alias')
	os.symlink(work, alias)
	for name, root, spelled in (('the folder', alias, checks), ('the command',
			work, os.path.join(alias, 'autooptimize', 'checks'))):
		got = recheck(root, '--time', 'touch "{}/made"; '.format(spelled) +
			probe)
		suite.check('{} spelled through a link still writes in the copy'.format(
			name), got[0] == 0 and not os.path.exists(os.path.join(checks,
				'made')), got[2][-600:])

	got = recheck(work, '--time', 'touch "{}"/checks/made; '.format(search) +
		probe)
	suite.check('a path quoted up to the search still writes in the copy',
		got[0] == 0 and not os.path.exists(os.path.join(checks, 'made')),
		got[2][-600:])
	got = recheck(work, '--time', 'touch "{}"mize/checks/made; '.format(
		search[:-4]) + probe)
	suite.check('one quoted in the middle of a name is refused before it is run', got[0] ==
		2 and 'one quoted path' in got[2] and not os.path.exists(os.path.join(
			checks, 'made')), got[2][-600:])
	sign = os.path.join(base, 'work=v2')
	os.symlink(work, sign)
	got = recheck(work, '--time', 'touch "{}/autoopti"mize/checks/made; '
		.format(sign) + probe)
	suite.check('nor does an equals sign in the path hide it', got[0] == 2 and
		'one quoted path' in got[2] and not os.path.exists(os.path.join(checks,
			'made')), got[2][-600:])
	expect(suite, 'the search\'s own path in a variable is followed', recheck(
		work, '--time', 'D="{}"; touch "$D/checks/made"; '.format(search) +
		probe), 0, 'holds')
	set_core(os.path.join(original, 'nested'), 2.0)
	commit(original)
	expect(suite, '--repo on a folder of the repository means all of it, even '
		'where the folder is a copy of the original', recheck(work, '--repo',
			os.path.join(original, 'nested')), 0, 'holds')

	tr.git('-C', original, 'tag', 'main')
	set_core(original, 3.0)
	commit(original)
	expect(suite, 'a tag named as the branch is not mistaken for it', recheck(
		work), 1, 'slower than original')
	tr.git('-C', original, 'tag', '-d', 'main')

	set_core(original, 1.0)
	write(os.path.join(original, '.gitattributes'),
		'pkg/core.py export-ignore\n')
	commit(original)
	expect(suite, 'a file that git archive leaves out is still tested', recheck(
		work), 0, 'holds')

	outside = os.path.join(base, 'outside')
	write(outside, 'mine\n')
	os.symlink(outside, os.path.join(original, 'pkg', 'out'))
	commit(original)
	got = recheck(work, '--time', 'echo x > {src}/pkg/out; ' + probe)
	with open(outside) as handle:
		suite.check('code with a link leading out of it is refused, and not '
			'written through', got[0] == 2 and 'outside the code' in got[2] and
			handle.read() == 'mine\n', got[2][-600:])
	os.unlink(os.path.join(original, 'pkg', 'out'))
	os.symlink('core.py', os.path.join(original, 'pkg', 'again.py'))
	commit(original)
	expect(suite, 'a link within the code is not', recheck(work), 0, 'holds')

	write(os.path.join(work, 'ship', 'branch.json'), json.dumps({'id': 1,
		'repo': original, 'branch': 'faster-pkg'}))
	done = subprocess.run([sys.executable, AUTOOPT, 'recheck', work],
		capture_output=True, text=True)
	suite.check('the report names the branch the winner went out on, and says '
		'which commands were not checked', done.returncode == 0 and
		'faster-pkg' in done.stdout and 'not checked against' in done.stdout,
		done.stdout)
	os.unlink(os.path.join(work, 'ship', 'branch.json'))

	# A compare that goes through what it finds in the cache.
	outputs = os.path.join(search, 'reference', 'checks', 'outputs',
		'outputs.json')
	with open(outputs) as handle:
		cached = handle.read()
	set_core(original, 1.0, {'first': 1, 'second': 3})
	commit(original)
	write(outputs, json.dumps({'first': 1}))
	expect(suite, 'an output lost from the cache is still compared', recheck(
		work, '--time', probe), 1, 'output differs')
	os.unlink(outputs)
	os.symlink(os.path.join(base, 'nowhere'), outputs)
	got = recheck(work)
	suite.check('an unreadable cache exits 2, with a reason and no traceback',
		got[0] == 2 and 'Traceback' not in got[2] and 'error' in got[2], got)
	os.unlink(outputs)
	write(outputs, cached)

	config = os.path.join(search, 'config.json')
	with open(config) as handle:
		kept = handle.read()
	data = json.loads(kept)
	data['checks']['build'] = 'echo why; exit 12'
	write(config, json.dumps(data))
	got = recheck(work)
	log = (got[1] or {}).get('why', '').rpartition('(see ')[2].rstrip(')')
	suite.check('a failed build settles nothing, and its log is kept', got[0]
		== 2 and os.path.exists(log), got[2][-600:])
	write(config, kept)


def accepting(suite, base):
	"""`--accept` on logs of other shapes than the fixture's."""

	import recheck as module
	paths = [os.path.join(base, name) for name in ('old.log', 'new.log')]

	def accepted(old, new, *names):
		for path, lines in zip(paths, (old, new)):
			write(path, '\n'.join(lines) + '\n')
		return module.differences(paths[0], paths[1], names)[1]

	good = ['OK a', 'OK b', '2 inputs identical']
	for name, want, old, new, names in (
			('the named one', True, good, ['DIFF a: was b', 'OK b',
				'1 / 2 inputs differ'], ['a']),
			('no second one', False, good, ['DIFF a', 'DIFF b',
				'2 / 2 inputs differ'], ['a']),
			('not one that only mentions the name', False, good, ['OK a',
				'DIFF b: was a', '1 / 2 inputs differ'], ['a']),
			('not the last output of a log with no summary', False, ['OK a',
				'OK b'], ['DIFF a', 'DIFF b'], ['a']),
			('nor when outputs are numbered', False, ['0 same', '1 same',
				'2 same'], ['0 differs', '1 differs', '2 differs'], ['0', '1']),
			('not an output whose name opens with a number', False, ['first '
				'identical', '1.txt identical'], ['first differs',
				'1.txt differs'], ['first']),
			('not a summary whose count is off', False, good, ['DIFF a', 'OK b',
				'2 / 2 inputs differ'], ['a']),
			('not a summary of more outputs than are listed', False, good,
				['DIFF a', 'OK b', '1 of 3 inputs differ'], ['a']),
			('not one that counts no difference', False, good, ['DIFF a',
				'OK b', '0 of 1 inputs differ'], ['a']),
			('the named one, where the summary counts what matches', True, good,
				['DIFF a', 'OK b', '1 of 2 inputs identical'], ['a']),
			('not when an output is missing', False, good, ['DIFF a',
				'1 / 2 inputs differ'], ['a']),
			('not a word on every line', False, good, ['DIFF a', 'DIFF b',
				'2 / 2 inputs differ'], ['OK'])):
		suite.check('--accept excuses ' + name, accepted(old, new, *names)
			== want)


def copied_mode(suite, base):
	mine = os.path.join(base, 'mine')
	set_core(mine, 2.0)
	write(os.path.join(mine, 'pkg', 'old.py'), 'x = 1\n')
	write(os.path.join(mine, 'pkg', 'spare.py'), 'x = 1\n')
	write(os.path.join(mine, 'pkg', 'result.log'), 'ignored\n')
	write(os.path.join(mine, 'bench.py'), BENCH)
	work = os.path.join(base, 'copied')
	search = os.path.join(work, 'autooptimize')
	tr.call([AUTOOPT, 'init', work, '--task', 'test', '--copy', os.path.join(
		mine, 'pkg'), '--copy', os.path.join(mine, 'bench.py'), '--command',
		'python3 bench.py --seed {seed} --out {out}'] + INIT)

	def winner(folder):
		set_core(folder, 1.0)
		write(os.path.join(folder, 'table.py'), 'y = 2\n')
		os.unlink(os.path.join(folder, 'pkg', 'spare.py'))

	finish_setup(search, winner)
	expect(suite, 'copied files still as they were match the original', recheck(
		work), 1, 'matches original')

	set_core(mine, 1.0)
	before = snapshot(mine, search)
	index = os.path.join(base, 'index')
	got = recheck(work, env=dict(os.environ, GIT_INDEX_FILE=index))
	suite.check('the caller\'s own git index is not written to', not
		os.path.exists(index))
	expect(suite, 'a winner copied back in part is timed as it is', got, 0,
		'holds')
	suite.check('and its file that never shipped is not taken from the winner',
		got[1]['change'] == {'files': 3, 'as_left': 1}, got[1]['change'])
	write(os.path.join(mine, 'table.py'), 'y = 2\n')
	os.unlink(os.path.join(mine, 'pkg', 'spare.py'))
	got = recheck(work)
	suite.check('once that file is there, the change is whole', got[1]['change']
		== {'files': 3, 'as_left': 3} and got[0] == 0, got[2][-800:])
	os.unlink(os.path.join(mine, 'table.py'))
	write(os.path.join(mine, 'pkg', 'spare.py'), 'x = 1\n')
	suite.check('neither the search nor the user\'s files change', snapshot(mine,
		search) == before)

	os.unlink(os.path.join(mine, 'pkg', 'core.py'))
	got = recheck(work)
	with open(os.path.join(search, 'rechecks', max(os.listdir(os.path.join(
			search, 'rechecks')), key=lambda name: os.path.getmtime(os.path.join(
			search, 'rechecks', name))), 'compare-today.log')) as handle:
		suite.check('a file the user deleted stays deleted: nothing is '
			'restored from A0', got[0] == 1 and 'FileNotFoundError' in
			handle.read(), got[2][-800:])
	set_core(mine, 1.0)

	got = recheck(work, '--ref', 'main')
	suite.check('--ref is refused for copied files', got[0] == 2 and
		'copied files' in got[2], got)

	other = os.path.join(base, 'other')
	shutil.copytree(os.path.join(mine, 'pkg'), os.path.join(other, 'pkg'))
	set_core(other, 3.0)
	os.unlink(os.path.join(other, 'pkg', 'spare.py'))
	applied = os.path.join(work, 'ship', 'applied.json')
	write(applied, json.dumps({'id': 1, 'files': [{'path': 'pkg/core.py',
		'destination': os.path.join(other, 'pkg', 'core.py'), 'action':
		'replace'}], 'already': [], 'by_hand': [], 'skipped': []}))
	got = recheck(work)
	expect(suite, 'files applied to another folder are read from there, less '
		'one the winner deleted', got, 1, 'slower than original')
	suite.check('and the record says so', got[1]['source']['copied']['pkg'] ==
		os.path.join(other, 'pkg'), got[1]['source'])
	os.unlink(os.path.join(other, 'pkg', 'old.py'))
	got = recheck(work)
	suite.check('unless it holds only part of the code', got[0] == 2 and
		'only part of' in got[2], got)
	os.unlink(applied)

	shutil.move(mine, mine + '-gone')
	got = recheck(work)
	suite.check('a source that is gone is refused', got[0] == 2 and
		'is not there now' in got[2], got)


def main():
	suite = Suite()

	# A path with a space in it, and its physical name: macOS links /var.
	with tempfile.TemporaryDirectory(prefix='recheck ') as base:
		base = os.path.realpath(base)
		repository_mode(suite, os.path.join(base, 'a'))
		copied_mode(suite, os.path.join(base, 'b'))
		accepting(suite, os.path.join(base, 'c'))

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))

	for line in suite.failed:
		print('  - ' + line)

	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
