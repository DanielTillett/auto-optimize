#!/usr/bin/env python3
"""Regression tests for Batch 4 features:
1. Measurement environment fingerprinting in run_iteration.py.
2. Read-only `autoopt.py doctor <work> [--json]` diagnostic.
3. Dashboard iteration comparison view markup & JS hooks.
4. CI dashboard browser test auto-trigger wiring.
"""

import os
import sys
import json
import shutil
import tempfile
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir))
SCRIPTS = os.path.join(REPO, 'skills', 'auto-optimize-code', 'scripts')
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)

import autoopt
import run_iteration
import test_runner as tr


def git(cwd, *args):
	return subprocess.run(['git', '-C', cwd] + list(args), check=True,
		capture_output=True, text=True)


def main():
	suite = tr.Suite()

	# 1. Measurement environment fingerprinting
	cfg_a = {'command': 'python3 bench.py {seed} {out}', 'gpu': False,
		'build_env': {'CC': 'gcc'},
		'objective': {'name': 'seconds', 'direction': 'min'},
		'gates': [], 'observers': []}
	cfg_b = dict(cfg_a, build_env={'CC': 'clang'})
	fp_a = run_iteration.env_fingerprint(cfg_a)
	fp_b = run_iteration.env_fingerprint(cfg_b)
	suite.check('env_fingerprint changes when build_env changes',
		fp_a != fp_b and len(fp_a) == 16)

	with tempfile.TemporaryDirectory(prefix='batch4-fp-') as folder:
		commit = 'deadbeef1234'
		with open(os.path.join(folder, 'commit'), 'w') as out:
			out.write(commit + '\n')
		with open(os.path.join(folder, 'metrics.json'), 'w') as out:
			json.dump({'objective': 1.23}, out)

		# Legacy run (no env_fingerprint file) remains reusable
		legacy = run_iteration.reusable(folder, cfg_a, commit)
		suite.check('legacy run without env_fingerprint stays reusable',
			legacy is not None and legacy['objective'] == 1.23)

		# Matching fingerprint is reusable
		with open(os.path.join(folder, 'env_fingerprint'), 'w') as out:
			out.write(fp_a + '\n')
		matched = run_iteration.reusable(folder, cfg_a, commit)
		suite.check('run with matching env_fingerprint is reusable',
			matched is not None and matched.get('env_fingerprint') == fp_a)

		# Mismatched fingerprint invalidates reuse
		mismatched = run_iteration.reusable(folder, cfg_b, commit)
		suite.check('run with mismatched env_fingerprint is invalidated',
			mismatched is None)

	# 2. autoopt.py doctor <work> [--json]
	with tempfile.TemporaryDirectory(prefix='batch4-doc-') as base:
		origin = os.path.join(base, 'origin.git')
		git(base, 'init', '--bare', origin)
		src = os.path.join(base, 'src')
		os.makedirs(src)
		git(src, 'init')
		git(src, 'config', 'user.email', 'test@example.com')
		git(src, 'config', 'user.name', 'Test')
		with open(os.path.join(src, 'work.py'), 'w') as out:
			out.write('X = 1\n')
		git(src, 'add', 'work.py')
		git(src, 'commit', '-m', 'init')
		git(src, 'remote', 'add', 'origin', origin)
		branch = git(src, 'rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()
		git(src, 'push', '-u', 'origin', branch)

		work = os.path.join(base, 'work')
		os.makedirs(work)
		subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'), 'init', work,
			'--task', 'doctor test', '--repo', src, '--no-gpu',
			'--command', '{} -c "print(1.0)" {{seed}} {{out}}'.format(
				sys.executable),
			'--objective', 'seconds', '--direction', 'min', '--unit', 's',
		], check=True, capture_output=True, text=True)
		root = os.path.join(work, 'autooptimize')
		with open(os.path.join(root, 'spec.md'), 'w') as out:
			out.write('# Spec\n\n- Keep rule: default\n')

		done_ok = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'doctor', work, '--json',
		], capture_output=True, text=True)
		suite.equal('doctor on healthy search exits 0', done_ok.returncode, 0)
		rep_ok = json.loads(done_ok.stdout)
		suite.check('doctor reports ok=True on healthy search',
			rep_ok['ok'] is True and rep_ok['summary']['iterations'] == 1,
			str(rep_ok))

		# Corrupt result.json -> doctor exits 1 and names recovery
		with open(os.path.join(autoopt.iteration_dir(root, 0), 'result.json'),
				'w') as out:
			out.write('{corrupt json')
		done_bad = subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'),
			'doctor', work, '--json',
		], capture_output=True, text=True)
		suite.equal('doctor on corrupt result.json exits 1',
			done_bad.returncode, 1)
		rep_bad = json.loads(done_bad.stdout)
		suite.check('doctor flags corrupt result.json with recovery advice',
			rep_bad['ok'] is False
			and any('corrupt result.json' in i['message'] and i['recovery']
				for i in rep_bad['issues']),
			str(rep_bad))

	# 3. Dashboard iteration comparison view markup & JS syntax
	static_dir = os.path.join(SCRIPTS, 'dashboard', 'static')
	html = open(os.path.join(static_dir, 'index.html')).read()
	js = open(os.path.join(static_dir, 'dashboard.js')).read()
	suite.check('dashboard index.html includes compare-card controls',
		all(token in html for token in (
			'id="compare-card"', 'id="compare-a"', 'id="compare-b"',
			'id="compare-body"')))
	suite.check('dashboard.js defines and exposes renderCompare',
		'function renderCompare()' in js and 'renderCompare,' in js)

	if shutil.which('node'):
		js_check = subprocess.run(
			['node', '--check', os.path.join(static_dir, 'dashboard.js')],
			capture_output=True, text=True)
		suite.equal('dashboard.js passes node --check', js_check.returncode, 0)

	# 4. CI workflow wiring
	ci_text = open(os.path.join(REPO, '.github', 'workflows', 'ci.yml')).read()
	suite.check('ci.yml wires dashboard-changes into dashboard job',
		'dashboard-changes:' in ci_text
		and 'needs: dashboard-changes' in ci_text)

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))
	for failure in suite.failed:
		print('  - {}'.format(failure))
	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
