"""Does a shipped winner's gain still hold in today's code?

	python3 autoopt.py recheck WORK [--repo PATH] [--ref REF] [--accept NAME]

Runs the search's own compare and paired timing on the original (A0) and on
the code as it is now. It writes only a new folder under `rechecks/`: the
search's records and the user's code are read and left as they are.
"""

import contextlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time

import autoopt
from autoopt import fail, git

HOLDS, SLOWER, DIFFERS, ORIGINAL, UNKNOWN = ('holds', 'slower than original',
	'output differs', 'matches original', 'unknown')
EXITS = {HOLDS: 0, SLOWER: 1, DIFFERS: 1, ORIGINAL: 1, UNKNOWN: 2}
# What the task's commands may read or write in the search: they run on a copy.
# Git settings of the caller's that would point the commands here at another
# repository or index, such as a hook's.
GIT_CONTEXT = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR',
	'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE',
	'GIT_PREFIX')
# Where a run started again under a GPU lease leaves its exit code: an
# allocator need not pass it on.
RESULT_ENV = 'AUTOOPT_RECHECK_RESULT'
# The last line of a compare, as references/step2-baseline.md asks for it.
SUMMARY = re.compile(r'(\d+)(?:\s*(?:/|of)\s*(\d+))?\s+(?:inputs?|outputs?|'
	r'cases?|checks?)\s+(?:are\s+)?(?:(identical|alike|the same|match)|'
	r'differs?|different)\.?', re.IGNORECASE)
COPIED = ('checks', 'harness', 'reference', 'tools')


def supported(root, config):
	"""The winner's id, once the search has all a recheck needs."""

	autoopt.require_ended(root, 'be rechecked')
	winner = (autoopt.load_ended(root).get('winner') or {}).get('id', 0)

	if not winner:
		fail('the search kept nothing, so there is no gain to recheck')

	if os.path.isfile(os.path.join(root, 'linked.json')):
		fail('a linked search is checked against another search\'s original: '
			'recheck supports only a search of its own')

	checks = config.get('checks') or {}
	missing = [key for key in ('compare', 'time') if not checks.get(key)]

	if missing or not autoopt.is_time_objective(config):
		fail('recheck needs a time objective, checks.compare and checks.time'
			+ ('; missing: ' + ', '.join(missing) if missing else ''))

	result = autoopt.load_result(root, winner) or {}
	problem = (autoopt.winner_mismatch(root, winner)
		or autoopt.harness_problem(root)
		or autoopt.stale_harness_problem(root, (0, winner))
		or autoopt.compare_problem(root, config, result))

	if problem:
		fail(problem)

	if not autoopt.stored_reference(root, config, autoopt.checks_fingerprint(
			root, config)) or not os.listdir(os.path.join(
			autoopt.reference_dir(root), 'outputs')):
		fail('A0\'s compare outputs are missing or out of date: run '
			'`autoopt.py check {} --reference` first'.format(
				os.path.dirname(root)))

	return winner


def shipped(root, name):
	path = os.path.join(os.path.dirname(root), 'ship', name)
	return autoopt.read_json(path) if os.path.exists(path) else {}


def from_repository(root, config, args):
	"""Today's code in a repository search: `(git directory, commit, source)`."""

	original = autoopt.original_of(os.path.dirname(root), config)
	path = args.repo or original['path']

	if not path:
		fail('this search does not record where the original repository is: '
			'pass --repo PATH')

	path = os.path.abspath(os.path.expanduser(path))
	branch = shipped(root, 'branch.json').get('repo')

	if branch and not args.repo and os.path.realpath(branch) \
			!= os.path.realpath(path):
		fail('the winner was shipped to {}, and the search began from {}: '
			'pass --repo and --ref for the one to recheck'.format(branch, path))

	# As a branch: a tag of the same name would win otherwise.
	ref = args.ref or (original['branch'] and 'refs/heads/'
		+ original['branch'])

	if not ref:
		fail('this search does not record a branch: pass --ref')

	try:
		commit = git('-C', path, 'rev-parse', '--verify', '-q',
			'--end-of-options', ref + '^{commit}').strip()
	except RuntimeError:
		fail('{} has no commit {}: pass --repo and --ref'.format(path, ref))

	return path, commit, {'repo': path, 'ref': ref, 'commit': commit}


def current_entry(entry, applied, before):
	"""Where a copied file or folder is now: its source, or the other place
	that `ship.py apply --to` wrote it. `before` is A0's files, without those
	the winner deleted."""

	name, places = entry['as'], set()
	inside = lambda path: path == name or path.startswith(name + '/')

	for row in applied:
		if inside(row['path']):
			tail = row['path'][len(name):]
			target = row['destination']
			places.add(target[:len(target) - len(tail)] if tail and
				target.endswith(tail) else target)

	if len(places) > 1:
		fail('ship/applied.json puts {} in more than one place: {}'.format(name,
			', '.join(sorted(places))))

	place = places.pop() if places else entry['source']

	if not os.path.exists(place):
		fail('{}, copied into the search as {}, is not there now'.format(place,
			name))

	if os.path.realpath(place) != os.path.realpath(entry['source']):
		# `--to` may have been a folder that never held the whole program.
		absent = [path for path in before if inside(path) and not
			os.path.exists(place + path[len(name):])]
		if absent:
			fail('{} holds only part of {} (no {}), so today\'s code cannot '
				'be rebuilt from it'.format(place, name, absent[0]))

	return place


def tree_files(folder, tree):
	"""`{path: (mode, blob)}` of a tree."""

	found = {}

	for line in git('-C', folder, 'ls-tree', '-r', '-z',
			'--full-tree', tree).split('\0'):
		if line:
			head, path = line.split('\t', 1)
			mode, _, blob = head.split()
			found[path] = (mode, blob)

	return found


def from_copies(root, config, args, commits, folder):
	"""Today's code in a copied search, committed to a scratch repository as
	`init` committed the baseline: `(git directory, tree, source)`. It starts
	from A0's own files and never from the winner's, which would hide a change
	that did not ship."""

	if args.repo or args.ref:
		fail('--repo and --ref are for a repository search: this one copied '
			'files')

	copied = config.get('copied')

	if not copied:
		fail('this search does not record where its files came from')

	bare = os.path.join(root, 'repo.git')
	before, after = (tree_files(bare, commit) for commit in commits)
	record = shipped(root, 'applied.json')
	applied = [row for key in ('files', 'already', 'by_hand') for row in
		record.get(key) or []]
	mine = lambda path: any(path == entry['as'] or path.startswith(
		entry['as'] + '/') for entry in copied)
	export(bare, commits[0], folder)
	kept = [path for path in before if path in after]
	read = {}

	for entry in copied:
		target = os.path.join(folder, entry['as'])
		place = read[entry['as']] = current_entry(entry, applied, kept)

		if os.path.isdir(target):
			shutil.rmtree(target)
		elif os.path.exists(target):
			os.unlink(target)

		# Links are followed, as `init --copy` follows them.
		if os.path.isdir(place):
			shutil.copytree(place, target, ignore=shutil.ignore_patterns(
				'__pycache__', '.git', '.vera'))
		else:
			shutil.copy2(place, target)

	parents = {os.path.dirname(entry['source']) for entry in copied}

	for path in sorted(set(after) - set(before)):
		if mine(path):
			continue

		places = {row['destination'] for row in applied if row['path'] == path}

		if not places and len(parents) == 1:
			places = {os.path.join(next(iter(parents)), path)}

		if len(places) != 1:
			fail('the winner added {}, and no record says which folder it went '
				'to'.format(path))

		place = places.pop()

		if os.path.exists(place):
			read[path] = place
			os.makedirs(os.path.dirname(os.path.join(folder, path)),
				exist_ok=True)
			shutil.copy2(place, os.path.join(folder, path))

	git('init', '-q', folder)

	with open(os.path.join(folder, '.git', 'info', 'exclude'), 'w') as out:
		out.write(autoopt.EXCLUDES)

	git('-C', folder, 'add', '-A')
	tree = git('-C', folder, 'write-tree').strip()

	return folder, tree, {'copied': read, 'tree': tree}


def export(folder, tree, target):
	"""A tree's files in `target`, which must be new or empty. Not by `git
	archive`, whose export attributes drop files and rewrite others."""

	os.makedirs(target, exist_ok=True)
	# An index of its own, and no hook: the repository may be the user's.
	command = ['git', '-c', 'core.hooksPath=/dev/null', '-c',
		'core.splitIndex=false', '-c', 'core.fsmonitor=false', '-c',
		'core.sparseCheckout=false', '--git-dir', git('-C', folder,
			'rev-parse', '--absolute-git-dir').strip(), '--work-tree', target]

	for step in (['read-tree', tree], ['checkout-index', '-a', '-f']):
		done = subprocess.run(command + step, cwd=target, capture_output=True,
			text=True, env=dict(os.environ, GIT_INDEX_FILE=target + '.index'))
		if done.returncode != 0:
			fail('exporting {} failed: {}'.format(tree[:12],
				done.stderr.strip()))

	inside = os.path.realpath(target) + os.sep

	for path in links(target):
		if not os.path.realpath(path).startswith(inside):
			fail('{} in {} links to {}, outside the code: a command could '
				'write there, so this is not run'.format(os.path.relpath(path,
					target), tree[:12], os.readlink(path)))


def links(folder):
	return [os.path.join(path, name) for path, folders, files in
		os.walk(folder) for name in folders + files if os.path.islink(
			os.path.join(path, name))]


def presence(before, after, today):
	"""How many of the files the winner changed are still as it left them. A
	file that is not may have been edited since, or never have shipped."""

	changed = [path for path in set(before) | set(after)
		if before.get(path) != after.get(path)]
	kept = sum(today.get(path) == after.get(path) for path in changed)

	return {'files': len(changed), 'as_left': kept}


def redirect(command, root, search):
	"""`command` with the search's own checks, harness, references and tools
	read from their copy in `search`, however it spells the search's path."""

	def found(command):
		"""`(the search's path as spelled, what follows it)`, for each path
		in the command that leads into the search."""

		try:
			words = shlex.split(command)
		except ValueError:
			words = [command]

		pairs = set()

		# Any part of a word may be a path, with spaces or signs in it. One
		# through a link is the same folder, however it is spelled.
		for word in words:
			ends = [at.start() for at in re.finditer(r'[^\w.-]|$', word)]
			for at in re.finditer(r'(?<![\w.-])/', word):
				for end in ends:
					path = word[at.start():end]
					if path.strip('/') and os.path.exists(path) and \
							os.path.samefile(path, root):
						pairs.add((path.rstrip('/'), re.match(
							r'(?:/[^\s\'";]*)?', word[end:]).group()))

		return pairs

	# As written in quotes, and as escaped outside them.
	escape = lambda path: re.sub(r'([^\w@%+=:,./-])', r'\\\1', path)
	spelled = {root, os.path.realpath(root)} | {path for path, _ in found(
		command)}

	for path in sorted(spelled, key=len, reverse=True):
		for old, new in {path: search, escape(path): escape(search)}.items():
			command = re.sub(r'(?<![\w.-])' + re.escape(old) + r'(?=/+(?:' +
				'|'.join(COPIED) + r')(?:[/\s\'"]|$)|/*(?:[\s\'";]|$))',
				lambda match, new=new: new, command)

	# Quoted in parts, say: refused, as it would write in the search.
	for path, rest in found(command):
		first = os.path.normpath(rest.strip('/') or '.').split(os.sep)[0]
		if first in COPIED + ('.',):
			fail('this command names the search\'s own folder in a way that '
				'cannot be pointed at a copy: write {}/{} as one quoted '
				'path\n\n  {}'.format(path, first, command))

	return command


def scratch_config(root, config, work, time_command):
	"""The search's settings with its commands pointed at a copy of the checks,
	harness and references: some of them write lock and cache files."""

	# In a folder of its own: beside it are the trees and outputs made here.
	search = os.path.join(work, 'search', 'autooptimize')
	os.makedirs(search)
	real = os.path.realpath(root)

	for name in COPIED:
		source, copy = (os.path.join(top, name) for top in (root, search))
		if not os.path.isdir(source):
			continue
		shutil.copytree(source, copy, symlinks=True,
			ignore=shutil.ignore_patterns('__pycache__', 'trees',
				'outputs.old-*', 'outputs.new-*'))
		# A relative link would now miss, and one within the search must
		# lead to the copy.
		for link in links(copy):
			target = os.path.realpath(os.path.join(source, os.path.relpath(
				link, copy)))
			tail = os.path.relpath(target, real)
			if tail.split(os.sep)[0] in COPIED:
				target = os.path.join(search, tail)
			os.unlink(link)
			os.symlink(target, link)

	checks = dict(config['checks'], **({'time': time_command} if time_command
		else {}))

	for key in ('compare', 'time', 'build'):
		if checks.get(key):
			checks[key] = redirect(checks[key], root, search)

	return dict(config, checks=checks), search


def differences(before, after, accept):
	"""`(the lines of today's compare that differ, whether they are all
	accepted, why not when names were given)`.

	A name excuses the one line that holds it in both logs, and only when the
	logs list the same outputs, one a line: a script that stops at its first
	difference, or lists only the failures, cannot show that nothing else
	differs."""

	def lines(path):
		with open(path, errors='replace') as handle:
			return [line.strip() for line in handle if line.strip()]

	def is_summary(found, differing):
		"""Whether the last line only counts the others, and is right.
		Anything else is an output, which has to be accounted for."""

		read, every = SUMMARY.fullmatch(found[-1]), len(found) - 1
		return read and int(read[2] or every) == every and int(read[1]) == (
			every - differing if read[3] else differing)

	old, new = lines(before), lines(after)

	if len(old) == len(new) > 1:
		count = sum(a != b for a, b in zip(old[:-1], new[:-1]))
		if is_summary(old, 0) and is_summary(new, count):
			old, new = old[:-1], new[:-1]

	pairs = [(a, b) for a, b in zip(old, new) if a != b]
	changed = ([b for _, b in pairs] if len(old) == len(new) else
		[line for line in new if line not in old])

	if not accept:
		return changed, False, None

	names = {name: re.compile(r'(?<![\w./-])' + re.escape(name)
		+ r'(?![\w/-]|\.\w)') for name in accept}
	unlisted = [name for name in names if sum(bool(names[name].search(line))
		for line in old) != 1]

	if unlisted:
		problem = ('the compare does not name {} on one line of its own when '
			'the original passes, so it cannot show that nothing else '
			'differs'.format(' or '.join(unlisted)))
	elif len(old) != len(new):
		problem = ('the compare lists other outputs for today\'s code than '
			'for the original')
	elif not pairs or not all(any(name.search(a) and name.search(b) for name
			in names.values()) for a, b in pairs):
		problem = 'an output that was not accepted differs too'
	else:
		problem = None

	return changed, problem is None, problem


def timing(config, a, b, log, cwd):
	# The probe runs in this process's directory, which is the user's.
	here = os.getcwd()
	os.chdir(cwd)

	try:
		paired = autoopt.run_paired(config, a, b, log)
	finally:
		os.chdir(here)

	if paired['verdict'] in autoopt.PAIRED_NOT_MADE:
		return dict(paired, measured=False)

	return dict(paired, measured=True)


def decide(compare, paired):
	"""The verdict: only a timing that found today's code faster holds."""

	if compare['verdict'] == 'differ' and not compare.get('accepted'):
		return DIFFERS

	if compare['verdict'] not in ('pass', 'differ') or not paired:
		return UNKNOWN

	return {'B better': HOLDS, 'B worse': SLOWER}.get(paired['verdict'],
		UNKNOWN)


def measure(root, config, args, winner, folder, record):
	"""Fill `record` in, everything run in `folder/work`."""

	work = os.path.join(folder, 'work')
	bare = os.path.join(root, 'repo.git')
	commits = [autoopt.compare_base_commit(root),
		(autoopt.load_result(root, winner) or {})['commit']]
	marks = lambda: (autoopt.checks_fingerprint(root, config),
		autoopt.harness_files(root))
	start = marks()

	if config.get('repo'):
		source, tree, record['source'] = from_repository(root, config, args)
	else:
		source, tree, record['source'] = from_copies(root, config, args,
			commits, os.path.join(work, 'now'))

	before, after = (tree_files(bare, commit) for commit in commits)
	today = tree_files(source, tree)

	if any(mode == '160000' for mode, _ in today.values()):
		fail('today\'s code has git submodules, whose files an export leaves '
			'out')

	record.update(original=commits[0], winner_commit=commits[1],
		change=presence(before, after, today))

	if today == before:
		record['verdict'] = ORIGINAL
		return

	scratch, search = scratch_config(root, config, work, args.time)
	record['commands'] = {key: (args.time if key == 'time' and args.time else
		config['checks'].get(key)) for key in ('compare', 'time', 'build')}
	trees = {'original': (bare, commits[0]), 'today': (source, tree)}

	if today != after:
		trees['winner'] = (bare, commits[1])

	for name, (where, what) in trees.items():
		target = os.path.join(work, 'trees', name)
		export(where, what, target)
		problem = autoopt.build_code(scratch, target)
		log = target + '.build.log'
		if os.path.exists(log):
			kept = os.path.join(folder, 'build-{}.log'.format(name))
			shutil.copy(log, kept)
			problem = problem and problem.replace(log, kept)
		if problem:
			if name != 'winner':
				record['why'] = 'the {} code does not build: {}'.format(name,
					problem)
				return
			record['winner_timing'] = {'verdict': 'error', 'measured': False,
				'summary': problem}

	tree_of = lambda name: os.path.join(work, 'trees', name)
	outputs = os.path.join(search, 'reference', 'checks', 'outputs')
	runs = os.path.join(search, 'iterations', 'recheck')
	os.makedirs(runs)
	logs = {name: os.path.join(folder, 'compare-{}.log'.format(name))
		for name in ('original', 'outputs', 'today')}

	def check(name, reference, **kwargs):
		done = autoopt.run_compare(scratch, tree_of('today' if name == 'today'
			else 'original'), reference, logs[name], runs, **kwargs)
		print('  compare, {}: {}{}'.format(name, done['verdict'],
			' ({})'.format(done['summary']) if done['summary'] else ''),
			flush=True)
		return done

	# A0 first: cached outputs that A0 itself fails say nothing of today's.
	shutil.copytree(outputs, os.path.join(work, 'outputs-cached'))
	compare = check('original', os.path.join(work, 'outputs-cached'))

	if compare['verdict'] != 'pass':
		record['why'] = ('the original no longer passes its own compare: '
			+ compare['summary'])
		return

	# Today's is held to outputs made now. One lost from the cache would not
	# be missed by a compare that goes through what it finds there.
	fresh = os.path.join(work, 'outputs-new')
	os.makedirs(fresh)
	compare = check('outputs', fresh, write=True)

	if compare['verdict'] != 'pass' or not os.listdir(fresh):
		record['why'] = ('the original\'s outputs could not be made again: '
			+ compare['summary'])
		return

	compare = check('today', fresh)

	if compare['verdict'] == 'differ':
		compare['lines'], compare['accepted'], problem = differences(
			logs['original'], logs['today'], args.accept)
		if problem:
			compare['not_accepted'] = problem
	elif compare['verdict'] == 'error':
		record.update(compare=compare, why='the compare did not finish on '
			'today\'s code')
		return

	record['compare'] = compare

	# Timed even when the output differs: whether the gain is there is a
	# question of its own, and the difference may be meant.
	record['timing'] = timing(scratch, tree_of('original'), tree_of('today'),
		os.path.join(folder, 'paired-original.log'), runs)
	print('  ' + timing_line('today against the original', record['timing']),
		flush=True)

	if 'winner' in trees and 'winner_timing' not in record \
			and record['timing']['measured']:
		record['winner_timing'] = timing(scratch, tree_of('winner'),
			tree_of('today'), os.path.join(folder, 'paired-winner.log'), runs)

	if record.get('winner_timing'):
		print('  ' + timing_line('today against the winner',
			record['winner_timing']), flush=True)

	if marks() != start:
		record['why'] = 'the harness or the checks changed while this ran'
		return

	record['verdict'] = decide(compare, record['timing'])

	if record['verdict'] == UNKNOWN:
		record['why'] = ('the timing did not settle which is faster: the gain '
			'is gone, or too small to see' if record['timing']['measured'] else
			'the timing was not made: ' + str(record['timing'].get('summary')))


def timing_line(name, paired):
	if not paired['measured']:
		return '{}: not measured ({}: {})'.format(name, paired['verdict'],
			paired.get('summary'))

	words = {'B better': 'faster', 'B worse': 'slower'}.get(paired['verdict'],
		'no difference resolved')
	speed = paired.get('speedup')

	return '{}: {}{}, {} of {} pairs'.format(name, words, ', {:.3g}x'.format(
		speed) if speed else '', paired['wins'], paired['pairs'])


def report(record):
	"""What the numbers above mean, after the verdict."""

	lines = ['', 'recheck: {}'.format(record['verdict'])]

	if record.get('why'):
		lines.append('  ' + record['why'])

	compare = record.get('compare') or {}

	if compare.get('lines'):
		lines.append('  output that differs{}:'.format(' (accepted)' if
			compare['accepted'] else ''))
		lines += ['    ' + line[:200] for line in compare['lines'][:20]]
		if len(compare['lines']) > 20:
			lines.append('    and {} more'.format(len(compare['lines']) - 20))
		if compare.get('not_accepted'):
			lines.append('  not accepted: ' + compare['not_accepted'])
		elif not compare['accepted']:
			lines.append('  It may be meant. `--accept NAME` excuses an output '
				'the compare lists by name.')

	if record.get('change'):
		change = record['change']
		lines.append('  {} of the {} files the winner changed {} still as it '
			'left {}'.format(change['as_left'], change['files'], *(('is', 'it')
				if change['as_left'] == 1 else ('are', 'them'))))

	if record.get('commands'):
		lines.append('  the timing and build commands are the ones recorded '
			'now, not checked against those the winner was measured with')

	if record.get('ship_branch') and not record['asked_ref']:
		lines.append('  the winner went out on the branch {}: `--ref` checks '
			'it, or another it was merged into'.format(record['ship_branch']))

	if record.get('shipped') not in (None, record['winner_id']):
		lines.append('  ship/ records A{} as the iteration that shipped, not '
			'the winner'.format(record['shipped']))

	medians = record.get('recorded') or {}

	if medians.get('A0') and medians.get('winner'):
		lines.append('  when the search ended the gain was {:.3g}x, a guide '
			'only'.format(medians['A0'] / medians['winner']))

	if record['verdict'] == HOLDS:
		lines.append('  This says faster than the original, not as fast as the '
			'day it shipped.')

	return lines


def run(args):
	root = autoopt.resolve(args.root)
	config = autoopt.load_config(root)
	supported(root, config)
	# Before any lock or export: it may run this command again.
	autoopt.hold_lease(config)
	os.environ.pop(RESULT_ENV, None)

	with autoopt._end_lock(root), autoopt._lifecycle_lock(root,
			exclusive=True):
		winner = supported(root, config)
		folder = os.path.join(root, 'rechecks', '{}-{}'.format(
			time.strftime('%Y%m%d-%H%M%S'), os.getpid()))
		record = {'created': autoopt.now(), 'verdict': UNKNOWN,
			'winner': autoopt.label(root, winner), 'winner_id': winner,
			'shipped': (shipped(root, 'applied.json') or shipped(root,
				'branch.json')).get('id'), 'ship_branch': shipped(root,
				'branch.json').get('branch'), 'asked_ref': args.ref, 'accept': args.accept,
			'recorded': autoopt.load_ended(root).get('medians'),
			'machine': autoopt.machine_record()}
		os.makedirs(os.path.join(folder, 'work'))

		# With --json, only the record goes to stdout.
		quiet = contextlib.redirect_stdout(sys.stderr) if args.json else \
			contextlib.nullcontext()

		try:
			with quiet:
				measure(root, config, args, winner, folder, record)
		except BaseException:
			shutil.rmtree(folder, ignore_errors=True)
			raise

		shutil.rmtree(os.path.join(folder, 'work'), ignore_errors=True)
		path = os.path.join(folder, 'recheck.json')
		autoopt.write_json(path, record)

	if args.json:
		print(json.dumps(record, indent=1))
	else:
		print('\n'.join(report(record) + ['  recorded in ' + path]))

	return EXITS[record['verdict']]


def attempt(args):
	try:
		return run(args)
	except autoopt.LeaseExit:
		raise
	except SystemExit as error:
		# A refusal settles nothing, and 1 says that the gain is lost.
		return EXITS[UNKNOWN] if error.code == 1 else error.code
	except Exception as error:
		sys.stderr.write('error: {}: {}\n'.format(type(error).__name__, error))
		return EXITS[UNKNOWN]


def recheck(args):
	for name in GIT_CONTEXT:
		os.environ.pop(name, None)

	asked = os.environ.pop(RESULT_ENV, None)

	if asked:
		code = attempt(args)
		with open(asked, 'w') as out:
			out.write(str(code))
		return code

	with tempfile.TemporaryDirectory(prefix='autoopt-recheck-') as folder:
		result = os.path.join(folder, 'exit')
		os.environ[RESULT_ENV] = result

		try:
			return attempt(args)
		except autoopt.LeaseExit:
			try:
				with open(result) as handle:
					return int(handle.read())
			except (OSError, ValueError):
				return EXITS[UNKNOWN]
		finally:
			os.environ.pop(RESULT_ENV, None)
