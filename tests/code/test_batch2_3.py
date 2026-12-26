#!/usr/bin/env python3
"""Regression tests for Batch 2 & Batch 3 safeguards and features:
1. Low-run keep guard in keep_verdict (< 3 runs without keep.min_gain_pct).
2. `end` refusal on `B worse` for time objectives, and `--accept-worse` override.
3. `ship.py` inputs_digest binding to GitHub repo slug and winner commit SHA.
4. `--prompt-only` suppressing Agent-tool spawn line on stderr.
5. `keep.confirm=paired` config + promote_on_keep gating.
6. `control_every` config + automatic control brief scheduling.
7. `autoopt.py rebase --id` clean cherry-pick and conflict handling in repo mode.
8. `stages.py next --json` and `--explain`.
"""

import io
import os
import sys
import json
import contextlib
import tempfile
import subprocess
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)

import autoopt
import run_iteration
import ship
import test_runner as tr


def git(cwd, *args):
	return subprocess.run(['git', '-C', cwd] + list(args), check=True,
		capture_output=True, text=True)


def make_repo_search(base):
	"""Create a minimal repo-mode search with A0 committed and measured."""

	origin = os.path.join(base, 'origin.git')
	git(base, 'init', '--bare', origin)

	src = os.path.join(base, 'src')
	os.makedirs(src)
	git(src, 'init')
	git(src, 'config', 'user.email', 'test@example.com')
	git(src, 'config', 'user.name', 'Test')
	with open(os.path.join(src, 'work.py'), 'w') as out:
		out.write('VALUE = 1\n')
	git(src, 'add', 'work.py')
	git(src, 'commit', '-m', 'initial')
	git(src, 'remote', 'add', 'origin', origin)
	branch = git(src, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()
	git(src, 'push', '-u', 'origin', branch)

	work = os.path.join(base, 'work')
	os.makedirs(work)
	subprocess.run([
		sys.executable, os.path.join(SCRIPTS, 'autoopt.py'), 'init', work,
		'--task', 'batch23 test',
		'--repo', src, '--no-gpu',
		'--command', '{} -c "import sys; print(1.0)" {{seed}} {{out}}'.format(
			sys.executable),
		'--objective', 'seconds', '--direction', 'min', '--unit', 's',
	], check=True, capture_output=True, text=True)

	root = os.path.join(work, 'autooptimize')
	with open(os.path.join(root, 'spec.md'), 'w') as out:
		out.write('# Spec\n\n- Keep rule: default\n- Off limits: none\n'
			'- Benchmark: toy\n- Thread counts timed, tracking inputs: none\n')

	# Record A0 commit + result
	a0_dir = autoopt.checkout_dir(root, 0, autoopt.load_config(root))
	a0_commit = git(a0_dir, 'rev-parse', 'HEAD').stdout.strip()
	autoopt.write_json(os.path.join(autoopt.iteration_dir(root, 0),
		'result.json'), {
		'id': 0, 'status': 'ok', 'stage': 'confirmed', 'n_runs': 5,
		'commit': a0_commit, 'noise_band': 0.05,
		'objective': {'median': 2.0, 'mean': 2.0, 'std': 0.01,
			'min': 1.99, 'max': 2.01},
		'gates': {}, 'observers': {}, 'failures': [], 'runs': [],
	})
	return work, root, src


def main():
	suite = tr.Suite()

	# 1. Low-run keep guard
	cfg = {'objective': {'direction': 'min'}}
	parent = {'objective': {'median': 2.0}}
	low_res = {'status': 'ok', 'stage': 'confirmed', 'n_runs': 2,
		'noise_band': 0.0, 'objective': {'median': 1.5}}
	ok, why = autoopt.keep_verdict(cfg, low_res, parent)
	suite.check('keep_verdict refuses n_runs < 3 without min_gain_pct',
		not ok and 'only 2 run(s)' in why, why)

	ok3, _ = autoopt.keep_verdict(cfg, dict(low_res, n_runs=3), parent)
	suite.check('keep_verdict allows n_runs == 3', ok3)

	ok_min, _ = autoopt.keep_verdict(
		dict(cfg, keep={'min_gain_pct': 10.0}), low_res, parent)
	suite.check('keep_verdict allows n_runs < 3 when min_gain_pct is set',
		ok_min)

	for value in (float('nan'), float('inf'), 10 ** 400):
		try:
			with contextlib.redirect_stderr(io.StringIO()):
				autoopt.check_keep({'min_gain_pct': value})
			refused = False
		except SystemExit:
			refused = True
		suite.check('a keep.min_gain_pct of {:.8} in config.json is refused'
			.format(str(value)), refused)

	with tempfile.TemporaryDirectory(prefix='batch23-') as base:
		work, root, src = make_repo_search(base)

		# 5. keep.confirm & 6. control_every config validation
		for setting, expect_ok in (
			('keep.confirm=paired', True),
			('keep.confirm=none', True),
			('keep.confirm=bogus', False),
			('keep.min_gain_pct=nan', False),
			('keep.min_gain_pct=inf', False),
			('keep.band_k=nan', False),
			('after.pair_cap_hours=nan', False),
			('control_every=2', True),
			('control_every=0', True),
			('control_every=-1', False),
		):
			done = subprocess.run([
				sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
				'config', work, '--set', setting, '--reason', 'test',
			], capture_output=True, text=True)
			suite.check('config --set {} {}'.format(
				setting, 'accepted' if expect_ok else 'refused'),
				(done.returncode == 0) == expect_ok,
				done.stderr or done.stdout)

		# 6. control_every triggers automatic control brief after N settled iterations
		subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'config', work, '--set', 'control_every=2', '--reason', 'test',
		], check=True, capture_output=True, text=True)

		# Create iterations 1 and 2, settle both
		for idx, val in ((1, 1.5), (2, 1.2)):
			subprocess.run([
				sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
				'new', work, '--id', str(idx), '--parent', '0',
				'--title', 'iter {}'.format(idx), '--category', 'MICRO',
			], check=True, capture_output=True, text=True)
			cdir = autoopt.checkout_dir(root, idx, autoopt.load_config(root))
			with open(os.path.join(cdir, 'work.py'), 'w') as out:
				out.write('VALUE = {}\n'.format(idx + 1))
			git(cdir, 'add', 'work.py')
			git(cdir, 'commit', '-m', 'iter {}'.format(idx))
			commit = git(cdir, 'rev-parse', 'HEAD').stdout.strip()
			autoopt.write_json(os.path.join(autoopt.iteration_dir(root, idx),
				'result.json'), {
				'id': idx, 'status': 'ok', 'stage': 'confirmed', 'n_runs': 5,
				'commit': commit, 'noise_band': 0.05,
				'objective': {'median': val, 'mean': val, 'std': 0.01,
					'min': val, 'max': val},
				'gates': {}, 'observers': {}, 'failures': [], 'runs': [],
				'keep': {'verdict': 'pass', 'why': 'better'},
			})
			with open(os.path.join(autoopt.iteration_dir(root, idx),
					'README.md'), 'w') as out:
				out.write('# iter {}\n'.format(idx))

		cfg_live = autoopt.load_config(root)
		suite.check('needs_control True after 2 settled non-control iterations',
			autoopt.needs_control(root, cfg_live))

		# 4. --prompt-only suppresses stderr spawn line on brief --next
		done_brief = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'brief', work, '--next', '--prompt-only',
		], capture_output=True, text=True)
		suite.equal('brief --next --prompt-only exits 0',
			done_brief.returncode, 0)
		suite.check('--prompt-only suppresses Agent spawn line on stderr',
			'spawn with the Agent tool' not in done_brief.stderr,
			done_brief.stderr)
		# Verify the auto-scheduled brief (id 3) is a control
		b3 = autoopt.read_json(os.path.join(root, 'briefs', '3.json'))
		suite.check('control_every auto-scheduled brief 3 is control',
			b3.get('control') is True, str(b3))
		# With a pending control brief, needs_control becomes False
		suite.check('needs_control False while control brief is pending',
			not autoopt.needs_control(root, cfg_live))

		# 5. keep.confirm=paired in promote_on_keep
		cfg_paired = dict(cfg_live, promote='auto',
			keep={'band_k': 1.0, 'min_gain_pct': 0.0, 'confirm': 'paired'},
			checks={'time': 'echo 1.0'})
		meta1 = autoopt.load_meta(root, 1)
		res1 = autoopt.load_result(root, 1)

		# Interrupted paired confirmation leaves pending-confirm (never eligible for best_id)
		res1_pending = dict(res1, keep={'verdict': 'pending-confirm',
			'screen_verdict': 'pass', 'why': 'better'})
		autoopt.write_json(os.path.join(autoopt.iteration_dir(root, 1),
			'result.json'), res1_pending)
		with mock.patch.object(autoopt, 'export_tree',
				side_effect=RuntimeError('simulated export crash')):
			try:
				run_iteration.promote_on_keep(root, cfg_paired, meta1,
					res1_pending)
			except RuntimeError:
				pass
		suite.equal('interrupted paired confirmation stays pending-confirm',
			autoopt.load_result(root, 1)['keep']['verdict'], 'pending-confirm')
		suite.equal('best_id ignores pending-confirm candidate',
			autoopt.best_id(root, cfg_paired), 2)

		with mock.patch.object(autoopt, 'run_paired', return_value={
			'verdict': 'no difference resolved', 'median': 0.0,
			'pairs': 24, 'wins': 12, 'p': 1.0,
		}) as mocked_paired:
			lines = run_iteration.promote_on_keep(root, cfg_paired, meta1,
				autoopt.load_result(root, 1))
			# Reconstruct re-aggregation with pending-confirm + cached paired record
			reagg = autoopt.load_result(root, 1)
			reagg['keep'] = {'verdict': 'pending-confirm',
				'screen_verdict': 'pass', 'why': 'better',
				'paired': reagg['keep']['paired']}
			run_iteration.promote_on_keep(root, cfg_paired, meta1, reagg)
			# Changing build_env invalidates cached paired confirmation
			cfg_paired_env2 = dict(cfg_paired, build_env={'CC': 'clang'})
			reagg2 = autoopt.load_result(root, 1)
			reagg2['keep'] = {'verdict': 'pending-confirm',
				'screen_verdict': 'pass', 'why': 'better',
				'paired': reagg2['keep']['paired']}
			run_iteration.promote_on_keep(root, cfg_paired_env2, meta1, reagg2)
		suite.check('keep.confirm=paired blocks promotion on inconclusive',
			any('not promoted' in ln for ln in lines)
			and autoopt.load_state(root)['root'] == 0,
			str(lines))
		suite.equal('failed paired confirmation sets keep.verdict=fail',
			autoopt.load_result(root, 1)['keep']['verdict'], 'fail')
		suite.equal('best_id does not select iteration that failed paired confirm',
			autoopt.best_id(root, cfg_paired), 2)
		suite.equal('paired cache reused on same env and invalidated on build_env change',
			mocked_paired.call_count, 2)

		# A comparison that was never made is no verdict to reuse.
		for verdict in ('over cap', 'timed out', 'deadline', 'error'):
			with mock.patch.object(autoopt, 'run_paired', return_value={
					'verdict': verdict, 'summary': 'not made'}) as again:
				for _ in range(2):
					pending = autoopt.load_result(root, 1)
					pending['keep'] = dict(pending['keep'],
						verdict='pending-confirm', screen_verdict='pass')
					run_iteration.promote_on_keep(root, cfg_paired, meta1, pending)
			suite.equal('a paired confirmation that ended `{}` is made again'
				.format(verdict), again.call_count, 2)
		suite.check('paired confirmation exports under check/confirm, not confirm_paired',
			os.path.isdir(os.path.join(autoopt.iteration_dir(root, 1), 'check', 'confirm'))
			and not os.path.exists(os.path.join(autoopt.iteration_dir(root, 1), 'confirm_paired')))

		# Restore iter 1 keep verdict to pass so rerun=True can confirm & promote
		res1_reset = autoopt.load_result(root, 1)
		res1_reset['keep'] = {'verdict': 'pass', 'why': 'better'}
		autoopt.write_json(os.path.join(autoopt.iteration_dir(root, 1),
			'result.json'), res1_reset)

		# Missing checks.time fails closed instead of silently promoting
		cfg_no_probe = dict(cfg_paired, checks={})
		lines_unavail = run_iteration.promote_on_keep(root, cfg_no_probe,
			meta1, dict(res1_reset, keep={'verdict': 'pass', 'why': 'better'}))
		suite.check('keep.confirm=paired fails closed when checks.time is missing',
			any('unavailable' in ln for ln in lines_unavail)
			and autoopt.load_state(root)['root'] == 0,
			str(lines_unavail))

		res1_reset['keep'] = {'verdict': 'pass', 'why': 'better'}
		autoopt.write_json(os.path.join(autoopt.iteration_dir(root, 1),
			'result.json'), res1_reset)
		with mock.patch.object(autoopt, 'run_paired', return_value={
			'verdict': 'B better', 'median': -0.5,
			'pairs': 11, 'wins': 11, 'p': 0.0009,
		}):
			lines = run_iteration.promote_on_keep(root, cfg_paired, meta1,
				res1_reset, rerun=True)
		suite.check('keep.confirm=paired promotes when B better',
			autoopt.load_state(root)['root'] == 1, str(lines))

		# 7. autoopt.py rebase --id (iter 2 was forked from A0; root is now A1!)
		# Refuses --new-id reserved by pending brief 3
		done_reserved = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'rebase', work, '--id', '2', '--new-id', '3',
		], capture_output=True, text=True)
		suite.check('rebase refuses --new-id reserved by pending brief',
			done_reserved.returncode != 0 and 'reserved' in done_reserved.stderr,
			done_reserved.stderr)

		# Both A1 and A2 edited work.py, so rebasing A2 onto A1 produces a conflict!
		done_conflict = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'rebase', work, '--id', '2',
		], capture_output=True, text=True)
		suite.equal('rebase with conflict exits 0 and leaves conflict markers',
			done_conflict.returncode, 0)
		suite.check('rebase reports conflict on work.py',
			'conflicts to resolve' in done_conflict.stdout
			and 'work.py' in done_conflict.stdout,
			done_conflict.stdout)
		meta4 = autoopt.load_meta(root, 4)
		suite.equal('rebase records rebased_from=2 and parent=1',
			(meta4.get('rebased_from'), meta4.get('parent')), (2, 1))

		# commit_worktree must refuse unresolved cherry-pick conflicts
		c4 = autoopt.checkout_dir(root, 4, autoopt.load_config(root))
		conflict_refused = False
		try:
			run_iteration.commit_worktree(c4, meta4)
		except RuntimeError as exc:
			conflict_refused = 'unresolved' in str(exc)
		suite.check('commit_worktree refuses unresolved cherry-pick conflicts',
			conflict_refused)

		# Multi-commit clean rebase: iter 5 off A0 with 2 commits (h1.py, h2.py)
		subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'new', work, '--id', '5', '--parent', '0',
			'--title', 'multi-commit helper', '--category', 'MICRO',
		], check=True, capture_output=True, text=True)
		c5 = autoopt.checkout_dir(root, 5, autoopt.load_config(root))
		with open(os.path.join(c5, 'h1.py'), 'w') as out:
			out.write('H1 = True\n')
		git(c5, 'add', 'h1.py')
		git(c5, 'commit', '-m', 'add h1')
		with open(os.path.join(c5, 'h2.py'), 'w') as out:
			out.write('H2 = True\n')
		git(c5, 'add', 'h2.py')
		git(c5, 'commit', '-m', 'add h2')

		done_clean = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'rebase', work, '--id', '5',
		], capture_output=True, text=True)
		suite.equal('multi-commit clean rebase exits 0',
			done_clean.returncode, 0)
		suite.check('multi-commit clean rebase reports success',
			'cherry-pick succeeded cleanly' in done_clean.stdout,
			done_clean.stdout)
		c6 = autoopt.checkout_dir(root, 6, autoopt.load_config(root))
		suite.check('multi-commit rebased worktree has work.py (A1), h1.py, and h2.py',
			os.path.exists(os.path.join(c6, 'h1.py'))
			and os.path.exists(os.path.join(c6, 'h2.py'))
			and 'VALUE = 2' in open(os.path.join(c6, 'work.py')).read())

		# 8. stages.py next --json, --explain, and --json --run refusal
		done_json = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'stages.py'),
			'next', work, '--json',
		], capture_output=True, text=True)
		suite.equal('stages.py next --json exits 0', done_json.returncode, 0)
		info = json.loads(done_json.stdout)
		suite.check('stages.py next --json has expected keys',
			all(k in info for k in ('stage', 'kind', 'text', 'argv',
				'reason', 'prerequisites', 'blocking')),
			str(info))

		done_json_run = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'stages.py'),
			'next', work, '--json', '--run',
		], capture_output=True, text=True)
		suite.check('stages.py next --json --run is refused',
			done_json_run.returncode != 0, done_json_run.stderr)

		# is_time_objective unit & whole-word matching
		suite.check('is_time_objective matches msec latency',
			autoopt.is_time_objective({'objective': {'name': 'latency',
				'direction': 'min', 'unit': 'msec'}}))
		suite.check('is_time_objective does not match sentiment',
			not autoopt.is_time_objective({'objective': {'name': 'sentiment',
				'direction': 'min', 'unit': 'score'}}))

		done_exp = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'stages.py'),
			'next', work, '--explain',
		], capture_output=True, text=True)
		suite.equal('stages.py next --explain exits 0', done_exp.returncode, 0)
		suite.check('stages.py next --explain prints reason and blocking',
			'reason:' in done_exp.stdout and 'blocking:' in done_exp.stdout,
			done_exp.stdout)

		# 3. ship.py inputs_digest changes when repo slug or winner commit changes
		os.makedirs(os.path.join(work, 'ship', 'optimization'), exist_ok=True)
		autoopt.write_json(os.path.join(root, 'ended.json'), {
			'winner': {'id': 1, 'commit': 'aaaa1111'},
		})
		d1 = ship.inputs_digest(work, ['optimization'], {})
		autoopt.write_json(os.path.join(root, 'ended.json'), {
			'winner': {'id': 1, 'commit': 'bbbb2222'},
		})
		d2 = ship.inputs_digest(work, ['optimization'], {})
		suite.check('ship inputs_digest changes when winner commit changes',
			d1 != d2, '{} vs {}'.format(d1, d2))

		with mock.patch.object(autoopt, 'github_slug', return_value='org/repo-a'):
			ds1 = ship.inputs_digest(work, ['optimization'], {})
		with mock.patch.object(autoopt, 'github_slug', return_value='org/repo-b'):
			ds2 = ship.inputs_digest(work, ['optimization'], {})
		suite.check('ship inputs_digest changes when GitHub repo slug changes',
			ds1 != ds2, '{} vs {}'.format(ds1, ds2))

		# A step whose branch cannot be read hides no later step's change.
		tips = {0: 'a', 1: None, 2: 'c', 3: 'd'}

		def branch_tip(*args):
			tip = tips[int(args[-1].rsplit('/', 1)[-1])]
			if tip is None:
				raise RuntimeError('unknown revision')
			if tip == 'unusable':
				raise TypeError('meta.json has no usable branch')
			return tip + '\n'

		autoopt.write_json(os.path.join(root, 'ended.json'), {
			'winner': {'id': 3, 'commit': 'd'}})
		with mock.patch.object(autoopt, 'known_lineage',
				return_value=[0, 1, 2, 3]), mock.patch.object(autoopt, 'git',
				branch_tip):
			before = ship.inputs_digest(work, ['optimization'], {})
			suite.equal('ship inputs_digest is stable with a missing branch',
				ship.inputs_digest(work, ['optimization'], {}), before)
			tips[2] = 'moved'
			suite.check('ship inputs_digest sees a step moved after a missing one',
				ship.inputs_digest(work, ['optimization'], {}) != before)
			tips[1] = 'unusable'
			suite.check('nor does a branch name git cannot take stop it',
				ship.inputs_digest(work, ['optimization'], {}))

		# 2. `end` safeguard on `B worse` for time objectives
		os.remove(os.path.join(root, 'ended.json'))
		# Clear unsettled iterations 3,4,5,6 so `end` can run
		for stale in (3, 4, 5, 6):
			bp = os.path.join(root, 'briefs', '{}.json'.format(stale))
			if os.path.exists(bp):
				os.remove(bp)
			bm = os.path.join(root, 'briefs', '{}.md'.format(stale))
			if os.path.exists(bm):
				os.remove(bm)
			idir = autoopt.iteration_dir(root, stale)
			if os.path.isdir(idir):
				subprocess.run(['git', '-C', os.path.join(root, 'repo.git'),
					'worktree', 'remove', '--force',
					autoopt.checkout_dir(root, stale, cfg_live)],
					capture_output=True)
				import shutil
				shutil.rmtree(idir, ignore_errors=True)

		# Configure a timing probe that always makes B worse than A
		cfg_end = autoopt.load_config(root)
		cfg_end['checks'] = {'time': '{} -c "import sys; print(1.0 if sys.argv[1]==\'a\' else 2.0)" {{side}}'.format(sys.executable)}
		autoopt.write_json(os.path.join(root, 'config.json'), cfg_end)

		done_end_refuse = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'end', work, '--id', '1', '--reason', 'test',
		], capture_output=True, text=True)
		suite.check('end refuses B worse on time objective without --accept-worse',
			done_end_refuse.returncode != 0
			and 'worse than A0' in done_end_refuse.stderr
			and not os.path.exists(os.path.join(root, 'ended.json')),
			done_end_refuse.stderr)

		done_end_accept = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'end', work, '--id', '1', '--reason', 'test', '--accept-worse',
		], capture_output=True, text=True)
		suite.equal('end succeeds on B worse with --accept-worse',
			done_end_accept.returncode, 0)
		suite.check('end with --accept-worse prints warning and writes ended.json',
			'WARNING:' in done_end_accept.stderr
			and os.path.exists(os.path.join(root, 'ended.json')),
			done_end_accept.stderr)

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))
	for failure in suite.failed:
		print('  - {}'.format(failure))
	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
