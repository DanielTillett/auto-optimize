#!/usr/bin/env python3
"""Tests for optional Vera code-index integration in autoopt.py."""

import os
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)

import autoopt
import test_runner as tr


def make_fake_vera(directory):
	log = Path(directory) / 'vera_calls.log'
	script = Path(directory) / 'vera'
	script.write_text(
		'#!/usr/bin/env python3\n'
		'import os, sys\n'
		'with open({log!r}, "a") as h:\n'
		'    h.write(repr(sys.argv[1:]) + "\\n")\n'
		'if sys.argv[1] == "index":\n'
		'    target = sys.argv[2]\n'
		'    os.makedirs(os.path.join(target, ".vera"), exist_ok=True)\n'
		'    open(os.path.join(target, ".vera", "index.db"), "w").write("ok")\n'.format(
			log=str(log))
	)
	script.chmod(0o755)
	return str(script), log


def main():
	suite = tr.Suite()
	with tempfile.TemporaryDirectory(prefix='autoopt vera ') as base:
		base_path = Path(base)
		fake_vera, call_log = make_fake_vera(base_path)
		src = base_path / 'src'
		src.mkdir()
		(src / 'bench.py').write_text('def work(x):\n    return x + 1\n')

		work = base_path / 'my search'
		subprocess.run([
			sys.executable, os.path.join(SCRIPTS, 'autoopt.py'), 'init',
			str(work), '--task', 'speed up', '--command',
			'python3 bench.py --seed {seed} --out {out}', '--objective', 'ms',
			'--direction', 'min', '--no-gpu', '--copy', str(src / 'bench.py')
		], check=True, capture_output=True, text=True)
		root = str(work / 'autooptimize')
		zero = work / 'autooptimize' / 'iterations' / '0'

		# 1. Existing search missing .vera/ in repo.git/info/exclude is upgraded
		exclude = work / 'autooptimize' / 'repo.git' / 'info' / 'exclude'
		old_lines = [l for l in exclude.read_text().splitlines() if '.vera' not in l]
		exclude.write_text('\n'.join(old_lines) + '\n')
		suite.check('pre-existing exclude has no .vera',
			'.vera/' not in exclude.read_text())

		with patch.object(autoopt.shutil, 'which', side_effect=lambda c:
				fake_vera if c == 'vera' else None):
			args = autoopt.build_parser().parse_args(['vera-index', str(work),
				'--full-text-only'])
			rc = autoopt.vera_index(args)
		suite.equal('vera-index succeeds and creates .vera/', rc, 0)
		suite.check('vera-index retrofits .vera/ into existing exclude',
			'.vera/' in exclude.read_text())
		st = subprocess.run(['git', '-C', str(zero), 'status', '--porcelain'],
			capture_output=True, text=True, check=True)
		suite.check('git status stays clean after indexing existing search',
			'.vera' not in st.stdout, st.stdout)

		# 2. baseline_tree and tree_changes ignore .vera/
		copy_dir = base_path / 'proof_copy'
		copy_dir2 = base_path / 'proof_copy2'
		autoopt.baseline_tree(root, autoopt.load_config(root), str(copy_dir))
		autoopt.baseline_tree(root, autoopt.load_config(root), str(copy_dir2))
		suite.check('baseline_tree excludes .vera/',
			not (copy_dir / '.vera').exists())
		(copy_dir / '.vera').mkdir()
		(copy_dir / '.vera' / 'different.db').write_text('changed')
		suite.equal('tree_changes ignores .vera/ differences',
			autoopt.tree_changes(str(copy_dir2), str(copy_dir)), 0)

		# 3. --full-text-only without --replace is refused on existing index
		with patch.object(autoopt.shutil, 'which', side_effect=lambda c:
				fake_vera if c == 'vera' else None):
			try:
				autoopt.vera_index(autoopt.build_parser().parse_args([
					'vera-index', str(work), '--full-text-only']))
				refused = False
			except SystemExit:
				refused = True
		suite.check('--full-text-only without --replace refused on existing index',
			refused)

		# 4. Subsequent vera-index calls `vera update <checkout>`
		with patch.object(autoopt.shutil, 'which', side_effect=lambda c:
				fake_vera if c == 'vera' else None):
			rc2 = autoopt.vera_index(autoopt.build_parser().parse_args([
				'vera-index', str(work)]))
		calls = call_log.read_text().splitlines()
		suite.check('second vera-index runs vera update <checkout>',
			rc2 == 0 and "'update'" in calls[-1], calls)

		# 5. --id best resolves cleanly instead of literal iterations/best
		import json
		(zero / 'result.json').write_text(json.dumps({
			'id': 0, 'status': 'ok', 'objective': {'median': 1.0}}))
		with patch.object(autoopt.shutil, 'which', side_effect=lambda c:
				fake_vera if c == 'vera' else None):
			rc_best = autoopt.vera_index(autoopt.build_parser().parse_args([
				'vera-index', str(work), '--id', 'best']))
		suite.equal('--id best resolves and updates A0', rc_best, 0)

		# 6. Pruned plain-mode iteration (no .git marker) is refused
		pruned = work / 'autooptimize' / 'iterations' / '99'
		pruned.mkdir()
		with patch.object(autoopt.shutil, 'which', side_effect=lambda c:
				fake_vera if c == 'vera' else None):
			try:
				autoopt.vera_index(autoopt.build_parser().parse_args([
					'vera-index', str(work), '--id', '99']))
				pruned_refused = False
			except SystemExit:
				pruned_refused = True
		suite.check('pruned iteration without .git marker is refused',
			pruned_refused)

		# 7. Empty .vera/ directory is not treated as a valid index
		empty_dir = base_path / 'empty_proj'
		(empty_dir / '.vera').mkdir(parents=True)
		suite.check('empty .vera/ directory is rejected by has_vera_index',
			not autoopt.has_vera_index(str(empty_dir)))

		# 8. shlex.quote handles space in path
		quoted = shlex.quote(str(zero))
		suite.check('path with spaces is shell-quoted',
			quoted.startswith("'") and 'my search' in quoted, quoted)

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))
	for line in suite.failed:
		print('  - ' + line)
	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
