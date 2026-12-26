"""Answer what-if questions using the recorded runs, without changing a search."""

from fractions import Fraction
import json
import os

import autoopt


def evidence(config, result):
	"""Share eligibility and exact per-run extrema with the rounded dashboard."""

	if (result.get('status') != 'ok' or result.get('control')
			or result.get('split')):
		return None

	median = (result.get('objective') or {}).get('median')
	if not autoopt.finite_number(median):
		return None
	runs = result.get('runs') or []
	reasons = []
	if result.get('stage') != 'confirmed':
		reasons.append('screen only')
	depth = config['runs_per_iteration']
	first = config.get('seed_base', 0)
	if (len(runs) < depth or len(runs) != result.get('n_runs')
			or {r.get('seed') for r in runs} != set(range(first, first + len(runs)))):
		reasons.append('incomplete seeds')
	if (config.get('checks') or {}).get('compare') and (
			((result.get('check') or {}).get('compare') or {}).get('verdict') != 'pass'):
		reasons.append('fresh compare required')

	for gate in config['gates']:
		for run in runs:
			value = (run.get('gates') or {}).get(gate['name'])
			if not autoopt.finite_number(value):
				reasons.append('missing gate ' + gate['name'])
				continue
			if not autoopt.OPS[gate['op']](value, gate['threshold'], gate.get('tol')):
				return None

	tests = result.get('tests') or {}
	if config.get('tests') and (not tests.get('pass') or tests.get('scope') != 'full'
			or tests.get('settings') != config['tests']
			or tests.get('commit') != result.get('commit')):
		reasons.append('full tests required')
	keep = result.get('keep') or {}
	if keep.get('verdict') == 'pending-confirm' or (keep.get('screen_verdict')
			== 'pass' and keep.get('verdict') != 'pass'):
		reasons.append('paired confirmation required')

	metrics = {}
	for observer in config['observers']:
		name = observer['name']
		values = [(run.get('observers') or {}).get(name) for run in runs]
		valid = [v for v in values if autoopt.finite_number(v)]
		metrics[name] = {'min': str(min(valid)) if valid else None,
			'max': str(max(valid)) if valid else None,
			'complete': bool(valid) and len(valid) == len(values)}

	return {'median': str(median), 'metrics': metrics,
		'retest': list(dict.fromkeys(reasons))}


class CurrentEvidence:
	"""Use the same live checks for a CLI query and a dashboard snapshot."""

	def __init__(self, root, config):
		self.root, self.config = root, config
		files = autoopt.harness_files(root)
		self.harness_changed = bool(autoopt.harness_problem(root, files))
		self.harness = autoopt.harness_fingerprint(files)
		self.fingerprint = None
		if (config.get('checks') or {}).get('compare'):
			self.fingerprint = autoopt.checks_fingerprint(root, config)
		repo = os.path.join(root, 'repo.git')
		self.heads = {}
		self.has_repo = os.path.isdir(repo)
		if self.has_repo:
			try:
				refs = autoopt.git('-C', repo, 'for-each-ref',
					'--format=%(refname:strip=2) %(objectname)', 'refs/heads/')
				self.heads = dict(line.split(' ', 1) for line in refs.splitlines())
			except (OSError, RuntimeError):
				# An unavailable ref cannot confirm the measured revision.
				pass

	def assess(self, result):
		entry = evidence(self.config, result)
		if not entry:
			return None
		reasons = entry['retest']
		if self.harness_changed or self.harness != result.get('harness_fingerprint'):
			reasons.append('benchmark harness changed')
		if self.has_repo or result.get('commit'):
			branch = result.get('branch') or autoopt.branch_of(self.root, result['id'])
			if not result.get('commit') or self.heads.get(branch) != result['commit']:
				reasons.append('measured commit no longer matches branch')
		if (self.fingerprint and 'fresh compare required' not in reasons
				and autoopt.compare_problem(self.root, self.config, result, self.fingerprint)):
			reasons.append('fresh compare required')
		if autoopt.unfinished_measurement(self.root, result['id'], result):
			reasons.append('measurement not finished')
		return entry


def limits(config, args):
	names = {obs['name'] for obs in config['observers']}
	for kind in ('max', 'min'):
		for setting in getattr(args, kind):
			name, _, raw = setting.partition('=')
			try:
				value = float(raw)
			except ValueError:
				value = None
			if name not in names or not autoopt.finite_number(value):
				autoopt.fail('--{} needs observer=value, with a finite value '
					'and an observer from {}'.format(kind, sorted(names)))
			yield kind, name, value


def tradeoffs(args):
	root = autoopt.resolve(args.root)
	config = autoopt.load_config(root)
	caps = list(limits(config, args))
	if not autoopt.finite_number(args.within_pct) or args.within_pct < 0:
		autoopt.fail('--within-pct needs a finite, non-negative percentage')
	anchor = autoopt.resolve_id(root, config, args.id)
	current = CurrentEvidence(root, config)
	base = current.assess(autoopt.load_result(root, anchor) or {})
	if base is None:
		autoopt.fail('choose a passing, measured reference with --id')
	value = Fraction(base['median'])
	allowance = abs(value) * Fraction(str(args.within_pct)) / 100
	direction = 1 if config['objective']['direction'] == 'min' else -1
	rows = []

	for result in autoopt.all_results(root):
		entry = current.assess(result)
		if entry is None:
			continue
		reasons = list(entry['retest'])
		excluded = []
		median = float(entry['median'])
		if direction * (Fraction(entry['median']) - value) > allowance:
			excluded.append('outside objective allowance')
		for kind, name, limit in caps:
			stats = entry['metrics'][name]
			if not stats['complete']:
				reasons.append('missing ' + name)
			actual = stats[kind]
			if actual is not None and (float(actual) > limit if kind == 'max'
					else float(actual) < limit):
				excluded.append('{} {} {}'.format(name, kind, actual))
		rows.append({'id': autoopt.label(root, result['id']), 'median': median,
			'outcome': 'exclude' if excluded else 'retest' if reasons else 'shortlist',
			'reasons': list(dict.fromkeys(excluded or reasons)),
			'metrics': {name: {k: float(v) if v is not None and k != 'complete'
				else v for k, v in stats.items()} for name, stats in entry['metrics'].items()}})

	rows.sort(key=lambda r: direction * r['median'])
	reference = autoopt.label(root, anchor)
	if args.json:
		print(json.dumps({'reference': reference, 'within_pct': args.within_pct,
			'reference_retest': base['retest'], 'rows': rows}, indent='\t'))
	else:
		print('Recorded medians vs {} ({}% allowance). Retest before switching.'
			.format(reference, args.within_pct))
		if base['retest']:
			print('Retest reference {} ({})'.format(reference, ', '.join(base['retest'])))
		for row in rows:
			values = ['{} {} {}'.format(name, kind, row['metrics'][name][kind])
				for kind, name, _ in caps]
			print('{}  {}  {}  {}'.format(row['id'], autoopt.fmt(row['median']),
				row['outcome'], ', '.join(row['reasons'] or values)))
	return 0
