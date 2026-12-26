"""Isolated follow-up searches and leave-one-change-out experiments."""

import copy
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

import autoopt
import tradeoffs
from autoopt import fail, git


def source(args):
	root = autoopt.resolve(args.root)
	config = autoopt.load_config(root)
	autoopt.require_spec(root, args.subcommand)
	if os.path.isfile(os.path.join(root, 'linked.json')):
		check_reference(root)
	if not autoopt.compare_base_commit(root):
		fail('the original baseline has no recorded commit')
	if not autoopt.is_time_objective(config):
		fail('requires a minimised time objective')
	winner = autoopt.resolve_id(root, config, args.id)
	problem = autoopt.measured_problem(root, config, winner)
	if problem:
		fail(problem)
	result = autoopt.load_result(root, winner)
	entry = tradeoffs.evidence(config, result)
	if not result.get('commit') or not entry:
		fail('choose a fully measured, confirmed iteration')
	if entry['retest']:
		fail('retest {} before using it as a reference ({})'.format(
			autoopt.label(root, winner), ', '.join(entry['retest'])))
	return Path(root), config, winner, result


def create_destination(path, root):
	dest = Path(path).expanduser().resolve()
	if root.parent.resolve() in dest.parents:
		fail('choose a new directory outside the source search')
	if not re.fullmatch(r'[\w./ +\-]+', str(dest)):
		fail('choose a destination without shell special characters')
	try:
		dest.mkdir(parents=True)
	except FileExistsError:
		fail('{} exists; choose a new directory'.format(dest))
	return dest


def relocate(config, old, new, environments=()):
	"""Replace complete project paths without changing shell word boundaries."""

	aliases = {str(old), os.path.realpath(old)}
	if sys.platform == 'darwin':
		for path in list(aliases):
			if path.startswith('/private/') and os.path.realpath(path[8:]) == path:
				aliases.add(path[8:])
	home = os.path.expanduser('~')
	for path in list(aliases):
		if path.startswith(home + '/'):
			aliases.update(var + path[len(home):] for var in ('~', '$HOME', '${HOME}', '${{HOME}}'))
	# Permit redundant separators without normalising unrelated arguments.
	prefix = '|'.join(re.escape(path).replace('/', '/+') for path in sorted(
		aliases, key=len, reverse=True))
	project = re.compile(r"""(?:^|(?<=[\s:='",;|&()<>])|(?<=-I)|(?<=-L))"""
		+ '(?:' + prefix + r')(?=$|[/:,])')
	# Use a broader check for unresolved source paths than for the rewrite.
	residual = re.compile('(?:' + prefix + r')(?![\w.+-])')
	external = [re.compile('/' + re.escape(env) + r'(?=$|[/:,])') for env in environments]

	def move_word(word):
		def outside(match):
			return any(pattern.match(match.string, match.end()) for pattern in external)

		def replace(match):
			return match.group() if outside(match) else str(new)

		updated = project.sub(replace, word)
		if any(not outside(hit) for hit in residual.finditer(updated)):
			fail('unresolved source work path in a command. Use an absolute, '
				'separately quoted path to the input or harness.')
		return updated

	def move(command, shell=True):
		return autoopt.map_shell_words(command, move_word) if shell else move_word(command)

	for block, key in [(config, 'command'), (config, 'gpu_command'),
			(config.get('tests') or {}, 'command'),
			(config.get('external_validation') or {}, 'command'),
			(config.get('after') or {}, 'oldest_toolchain_command')]:
		if block.get(key):
			block[key] = move(block[key])
	for name, command in (config.get('checks') or {}).items():
		if isinstance(command, str):
			config['checks'][name] = move(command)
	for name, value in (config.get('build_env') or {}).items():
		flags = name.endswith('FLAGS') and name != 'CARGO_ENCODED_RUSTFLAGS'
		config['build_env'][name] = move(value, shell=flags)


def reference_digest(folder):
	"""Seed references must survive even a harness that writes them on A0."""

	digest = hashlib.sha256()
	for base, dirs, files in os.walk(folder):
		dirs.sort()
		if Path(base) == folder and 'checks' in dirs:
			dirs.remove('checks')
		for name in sorted(files):
			path = Path(base) / name
			digest.update(os.fsencode(path.relative_to(folder)) + b'\0')
			with path.open('rb') as inp:
				for chunk in iter(lambda: inp.read(1024 * 1024), b''):
					digest.update(chunk)
	return digest.hexdigest()


def check_reference(root):
	root = Path(root)
	link = autoopt.linked_reference(root)
	if reference_digest(root / 'reference') != link.get('reference_digest'):
		fail('linked seed references changed. Restore the originals before measuring again.')
	return link['reference_digest']


def check_scratch(folder, expected):
	if reference_digest(Path(folder)) != expected:
		fail('linked seed references changed in the scratch copy')


def scratch_reference(root, folder):
	"""Start proofs and width trials with private copies of the verified seeds."""

	expected = check_reference(root)
	source = Path(root) / 'reference'
	shutil.copytree(source, folder, dirs_exist_ok=True,
		ignore=lambda path, names: {'checks'} if Path(path) == source else set())
	check_scratch(folder, expected)
	return expected


def checkout(root, config, index, commit):
	bare = root / 'repo.git'
	branch = 'autoopt/{}'.format(index)
	folder = autoopt.checkout_dir(root, index, config)
	git('-C', str(bare), 'worktree', 'add', '-q', '-b', branch, folder, commit)
	autoopt.write_meta(root, index, {'id': index, 'parent': 0 if index else None,
		'round': 1 if index else 0, 'branch': branch, 'commit': commit,
		'category': 'MISC' if index else 'ROOT', 'created': autoopt.now(),
		'title': 'removal trial' if index else 'baseline'})


def prepare(parent, config, work, winner, result, repeats=None):
	"""A new local tree with independent refs, records, inputs and check outputs."""

	root = work / 'autooptimize'
	config = copy.deepcopy(config)
	if config.get('inner_repeats'):
		for block, key in ((config, 'command'), (config.get('checks') or {}, 'time')):
			if block.get(key):
				block[key] = autoopt.without_repeat_prefix(block[key])
	# Python environments contain absolute shebangs and activation paths.
	# Treat them as external dependencies, never recursively copy them.
	inputs = parent.parent / 'inputs'
	environments = sorted('inputs/' + p.name for p in inputs.iterdir()
		if (p / 'pyvenv.cfg').is_file() or (p / 'bin' / 'activate').is_file()
		or (p / 'conda-meta').is_dir()) if inputs.is_dir() else []
	relocate(config, parent.parent, work, environments)
	for directory in ('iterations', 'rounds', 'reference'):
		(root / directory).mkdir(parents=True)

	def ignore(folder, names):
		skip = {'__pycache__', '.git'}
		if Path(folder) == inputs:
			skip.update(Path(env).name for env in environments)
		if Path(folder) == parent / 'reference':
			skip.add('checks')
		return skip

	for src, dst in [(parent.parent / 'inputs', work / 'inputs')] + [
			(parent / name, root / name) for name in ('reference', 'checks', 'harness')]:
		if src.is_dir():
			shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)

	bare = root / 'repo.git'
	commit = result['commit']
	original = autoopt.compare_base_commit(str(parent))
	git('init', '--bare', '-q', str(bare))
	git('-C', str(bare), 'fetch', '-q', '--no-tags', str(parent / 'repo.git'),
		commit + ':refs/source/winner', original + ':refs/source/original')
	(bare / 'info').mkdir(exist_ok=True)
	(bare / 'info' / 'exclude').write_text(autoopt.EXCLUDES_REPO if config.get(
		'repo') else autoopt.EXCLUDES)
	checkout(root, config, 0, commit)
	autoopt.write_skeletons(str(root))
	link = {'search': str(parent), 'id': winner, 'commit': commit,
		'reference_commit': original, 'created': autoopt.now(),
		'external_environments': [str(parent.parent / env) for env in environments],
		'reference_digest': reference_digest(root / 'reference')}
	if link['reference_digest'] != hashlib.sha256().hexdigest():
		# Only the original A0 can extend the correctness reference set.
		zero = autoopt.load_result(parent, 0) or {}
		link['reference_seeds'] = [run['seed'] for run in zero.get('runs', [])]
	if (parent / 'linked.json').is_file():
		parent_link = autoopt.linked_reference(parent)
		if parent_link['reference_digest'] != link['reference_digest']:
			fail('linked seed references changed while preparing the search')
		if 'reference_seeds' in parent_link:
			link['reference_seeds'] = parent_link['reference_seeds']
		link['external_environments'].extend(parent_link.get('external_environments', []))
	# Only the new work area has a writable shipping target.
	config['copied'] = []
	if config.get('repo'):
		local = work / 'source'
		git('clone', '-q', '--single-branch', '--branch', 'autoopt/0', str(bare), str(local))
		git('-C', str(local), 'remote', 'remove', 'origin')
		git('-C', str(local), 'branch', '-m', 'baseline')
		config['repo'] = {'path': str(local), 'branch': 'baseline', 'commit': commit,
			'remote': 'origin', 'remote_url': None, 'dirty_at_copy': False}
	after = config.get('after') or {}
	config['after'] = dict(autoopt.AFTER_DEFAULTS, ship='none')
	for name in ('budget_iterations', 'budget_stages', 'budget_hours',
			'oldest_toolchain_command', 'pair_cap_hours', 'build_outputs'):
		if name in after:
			config['after'][name] = after[name]
	if config.get('external_validation'):
		config['external_validation']['approved'] = False
		config['external_validation'].pop('approved_on', None)
	config['origin'] = {'cwd': str(work), 'session': None}
	spec = (parent / 'spec.md').read_text()
	if repeats:
		config['inner_repeats'] = repeats
		link['inner_repeats'] = repeats
		notice = ('## Linked timing search\n\nBaseline from {} at {}. '
			'Time {} calls per seed and report time per call. Keep the original '
			'correctness references. Reconfirm budgets and external validation.\n\n'
			.format(autoopt.label(str(parent), winner), commit, repeats))
		head, marker, rules = spec.partition(autoopt.SPEC_ADDED)
		head = re.sub(r'(?ms)^## Linked timing search\n\nBaseline from .*?(?=^## |\Z)', '', head)
		if not marker:
			marker = autoopt.SPEC_ADDED + '\n\n' + autoopt.SPEC_ADDED_PREAMBLE + '\n'
		spec = head.rstrip() + '\n\n' + notice + marker + rules
	elif config.get('inner_repeats'):
		link['inner_repeats'] = config['inner_repeats']
	(root / 'spec.md').write_text(spec)
	autoopt.write_json(root / 'linked.json', link)
	autoopt.check_config(config)
	autoopt.write_json(root / 'config.json', config)
	autoopt.record_harness(str(root), 'copied into isolated search')
	autoopt.save_state(str(root), {'root': 0, 'round': 1, 'roots': [{'round': 1, 'id': 0}]})
	# Builds in this process need the same environment as the child runner.
	return root, autoopt.load_config(root)


def measure(root, config, index):
	"""Use the regular runner, including every gate, the full suite and compare."""

	directory = autoopt.iteration_dir(root, index)
	command = [sys.executable, os.path.join(autoopt.SCRIPTS, 'run_iteration.py'),
		directory, '--full-tests', '--no-promote']
	if config.get('staged'):
		command.extend(['--stage', 'confirm'])
	code, stdout, stderr = autoopt._run_child_forward_termination(command)
	(root / 'runner-{}.log'.format(index)).write_text(stdout + stderr)
	result = autoopt.load_result(root, index) or {}
	if code or result.get('status') != 'ok' or result.get('stage') != 'confirmed':
		return None, (stderr or stdout or 'missing result')[-600:]
	return result, None


def seconds(config, value):
	unit = (config['objective'].get('unit') or '').strip().lower()
	if not unit and config['objective']['name'].lower() in ('seconds', 'secs'):
		unit = 's'
	if unit not in autoopt.TIME_UNITS:
		return None
	scale = (60 if unit.startswith('min') else 1e-6 if unit.startswith(('micro', 'u'))
		else 1e-3 if unit.startswith('m') else 1e-9 if unit.startswith('n') else 1)
	return value * scale


def emit(args, data, lines):
	print(json.dumps(data, indent='\t') if args.json else '\n'.join(lines))


def recalibrate(args):
	parent, config, winner, result = source(args)
	duration = seconds(config, result['objective']['median'])
	if duration is None:
		fail('recalibration needs an explicit time unit (s, ms, us, ns or min)')
	if not math.isfinite(args.target_ms) or args.target_ms <= 0 or duration <= 0:
		fail('the target and the recorded per-call time must be positive and finite')
	ratio = args.target_ms / 1000 / duration
	if not math.isfinite(ratio) or ratio > 1000000:
		fail('more than one million calls per seed; choose a smaller target')
	repeats = math.ceil(ratio)
	plan = {'source': str(parent), 'id': winner, 'commit': result['commit'],
		'seconds_per_call': duration, 'target_ms': args.target_ms,
		'inner_repeats': repeats, 'needed': repeats > config.get('inner_repeats', 1)}
	lines = ['{}: {:.4g} s per call, {} calls per seed for {:g} ms'.format(
		autoopt.label(str(parent), winner), duration, repeats, args.target_ms)]
	if not plan['needed']:
		lines.append('Already at the target. No new search needed.')
	elif args.dest:
		autoopt.hold_lease(config)
		dest = create_destination(args.dest, parent)
		root, child = prepare(parent, config, dest, winner, result, repeats)
		measured, problem = measure(root, child, 0)
		if problem:
			fail('linked baseline failed; the harness must report inner_repeats '
				'in metrics.json. See {}.\n{}'.format(root / 'runner-0.log', problem))
		plan.update(search=str(root), baseline=measured['objective'])
		lines.append('Fresh baseline in {}: {}'.format(root, measured['objective']['median']))
		lines.append('Review the new budget and complete setup in the linked search.')
	else:
		lines.append('Preview only. Use --dest NEW_DIR to run a repeat-aware baseline.')
	emit(args, plan, lines)
	return 0


PAIRS = 24


def within_margin(paired, margin, trials):
	"""A fixed-size, one-sided sign test on time B minus the allowed time.

	Ties count against removal. An unresolved difference is not evidence
	of equivalence. Split the error budget across all attempted removals.
	"""

	a, b = paired.get('a_times', []), paired.get('b_times', [])
	if len(a) != PAIRS or len(b) != PAIRS or paired.get('stopped_by') == 'deadline':
		return False
	if any(not autoopt.finite_number(t) or t <= 0 for t in a + b):
		return False
	# Compare decimal measurements exactly. A tie at the boundary is a loss.
	factor = 1 + Fraction(str(margin)) / 100
	wins = sum(Fraction(str(y)) < Fraction(str(x)) * factor for x, y in zip(a, b))
	p = sum(math.comb(PAIRS, i) for i in range(wins, PAIRS + 1)) / (2 ** PAIRS)
	paired.update(margin_pct=margin, margin_wins=wins, margin_p=p,
		margin_alpha=0.005 / trials)
	return p < 0.005 / trials


def trial_evidence(root, config, index, proposed, out, entry):
	"""Verify the candidate and retain evidence outside its disposable worktree."""

	checkout(root, config, index, proposed)
	measured, problem = measure(root, config, index)
	directory = Path(autoopt.iteration_dir(root, index))
	record = measured or autoopt.load_result(root, index) or {}
	entry['evidence'] = {k: record.get(k) for k in (
		'status', 'commit', 'n_runs', 'gates', 'objective', 'failed_check')}
	info = entry['evidence']
	info['proposed'] = proposed
	info['tree'] = git('-C', str(root / 'repo.git'), 'rev-parse', proposed + '^{tree}').strip()
	for name, block in [('tests', record.get('tests')),
			('compare', (record.get('check') or {}).get('compare')),
			('cold', (record.get('check') or {}).get('cold'))]:
		if block:
			info[name] = {key: block[key] for key in
				('commit', 'scope', 'pass', 'verdict', 'summary') if key in block}
	info['logs'] = []
	for path in [root / 'runner-{}.log'.format(index), directory / 'unit-tests/log.txt',
			directory / 'cold.json', *sorted(directory.glob('check/*.log')),
			*sorted((root / 'reference/checks').glob('*.log')),
			*sorted(directory.glob('runs/seed-*/log.txt'))]:
		if path.is_file():
			target = out / 'evidence' / path.relative_to(root)
			target.parent.mkdir(parents=True, exist_ok=True)
			shutil.copyfile(path, target)
			info['logs'].append(str(target.relative_to(out)))
	if problem:
		entry.update(outcome='check failed', reason=problem.replace(str(root), 'evidence'))
		return False
	if measured.get('commit') != proposed:
		fail('the runner measured a different version of trial {}'.format(index))
	entry['median'] = measured['objective']['median']
	return True


def pair(root, config, reference, candidate, log):
	trees = []
	for revision in (reference, candidate):
		tree = autoopt.export_tree(root, revision, str(root / 'paired' / revision))
		problem = autoopt.build_code(config, tree)
		if problem:
			result = {'verdict': 'error', 'summary': problem}
			build_log = Path(tree + '.build.log')
			if build_log.is_file():
				target = log.with_suffix('.build.log')
				shutil.copyfile(build_log, target)
				result.update(log=target.name, summary=problem.replace(str(build_log), target.name))
			return result
		trees.append(tree)
	return autoopt.run_paired(config, *trees, str(log), fixed_pairs=PAIRS)


def reduce_patch(parent, config, winner, result, steps, out, data):
	"""Try cumulative removals, always testing against the untouched winner."""

	with tempfile.TemporaryDirectory(prefix='trials-', dir=out) as work:
		root, config = prepare(parent, config, Path(work), winner, result)
		bare = str(root / 'repo.git')
		original = data['baseline']
		measured = result['commit']
		identity = autoopt.commit_identity(bare, measured)
		# Strip outputs for patch construction only. Every cumulative removal
		# must still meet the margin against the original measured winner.
		start = measured
		patterns = autoopt.build_outputs(config)
		base_tree = git('-C', bare, 'rev-parse', original + '^{tree}').strip()

		def clean(revision):
			return autoopt.strip_tree(bare, revision, patterns, base_tree)

		if patterns:
			tree = clean(start)
			if tree != git('-C', bare, 'rev-parse', start + '^{tree}').strip():
				start = autoopt.squash_commit(bare, tree, start, 'Exclude build outputs', identity)
				data['reference'] = {}
				if not trial_evidence(root, config, len(steps) + 1, start, out, data['reference']):
					data['reason'] = 'reference failed verification without build outputs'
					return
		current = start
		for i, (identifier, before, after) in enumerate(steps, 1):
			entry = {'id': identifier, 'from': current, 'against': measured}
			data['trials'].append(entry)
			try:
				tree = autoopt.apply_tree(bare, current, clean(after), clean(before))
			except autoopt.PatchConflict as error:
				entry.update(outcome='coupled', reason=str(error))
				continue
			proposed = autoopt.squash_commit(bare, tree, current,
				'Trial without step {}'.format(identifier), identity)
			if not trial_evidence(root, config, i, proposed, out, entry):
				continue
			paired = pair(root, config, measured, proposed, out / 'trial-{}.log'.format(i))
			entry['paired'] = paired
			if within_margin(paired, data['max_loss_pct'], len(steps)):
				current = proposed
				data['removed'].append(identifier)
				entry['outcome'] = 'removable'
			elif 'margin_p' not in paired:
				entry['outcome'] = 'incomplete'
			else:
				entry['outcome'] = 'keep'
		if current == start:
			return
		# Revalidate the joint result against the original baseline too.
		paired = pair(root, config, original, current, out / 'baseline.log')
		data['baseline_check'] = paired
		if not within_margin(paired, 0, 1):
			return
		patch = autoopt.binary_patch(bare, original, current)
		full = autoopt.binary_patch(bare, original, start)
		data.update(original_bytes=len(full), candidate_bytes=len(patch))
		if patch and len(patch) < len(full):
			(out / 'reduced.patch').write_bytes(patch)
			data['patch'] = str(out / 'reduced.patch')


def ablate(args):
	parent, config, winner, result = source(args)
	if not (config.get('checks') or {}).get('time'):
		fail('ablate needs a checks.time probe')
	if not config['gates'] and not config['checks'].get('compare'):
		fail('ablate needs correctness gates or a compare probe')
	if not math.isfinite(args.max_loss_pct) or args.max_loss_pct < 0 or args.max_steps < 1:
		fail('use a finite non-negative loss allowance and a positive step count')
	chain = autoopt.lineage(str(parent), winner)
	if len(chain) < 2:
		fail('the baseline has no changes to remove')
	commits = [(n, (autoopt.load_result(parent, n) or {}).get('commit')) for n in chain]
	if not all(commit for _, commit in commits):
		fail('every winning step needs a measured commit')
	bare = str(parent / 'repo.git')
	exclude = autoopt.glob_specs(autoopt.build_outputs(config), 'exclude,glob')
	steps = []
	for (prior, prev), (n, commit) in zip(commits, commits[1:]):
		ancestor = subprocess.run(['git', '-C', bare, 'merge-base', '--is-ancestor',
			prev, commit], capture_output=True, text=True)
		if ancestor.returncode == 1:
			fail('divergent history: {} was remeasured after {} branched. '
				'Choose a consistent measured path.'.format(autoopt.label(parent, prior),
					autoopt.label(parent, n)))
		if ancestor.returncode:
			fail('cannot read the measured history: ' + ancestor.stderr.strip())
		if git('-C', bare, 'diff', '--name-only', '--no-renames', '--no-ext-diff',
				'--no-textconv', prev, commit, '--', *exclude):
			steps.append((n, prev, commit))
	steps = list(reversed(steps))[:args.max_steps]
	data = {'winner': winner, 'commit': result['commit'], 'baseline': commits[0][1],
		'steps': [n for n, _, _ in steps], 'max_loss_pct': args.max_loss_pct,
		'pairs_per_test': PAIRS, 'removed': [], 'trials': [], 'patch': None}
	if not steps:
		emit(args, data, ['No repository changes to remove after excluding build outputs. '
			'0 comparisons.'])
		return 0
	lines = ['{} change(s), up to {} comparisons of {} pairs, '
		'{:g}% allowed loss vs winner'.format(len(steps), len(steps) + 1,
			PAIRS, args.max_loss_pct)]
	if args.out:
		autoopt.hold_lease(config)
		out = create_destination(args.out, parent)
		try:
			reduce_patch(parent, config, winner, result, steps, out, data)
		finally:
			autoopt.write_json(out / 'ablation.json', data)
		lines.extend('{}  {}'.format(autoopt.label(str(parent), row['id']),
			row['outcome']) for row in data['trials'])
		lines.append(data['patch'] or data.get('reason') or 'No verified smaller patch.')
	else:
		lines.append('Preview only. Use --out NEW_DIR to run the trials.')
	emit(args, data, lines)
	return 0


def run(args):
	try:
		return recalibrate(args) if args.subcommand == 'recalibrate' else ablate(args)
	except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
		fail(str(error))
