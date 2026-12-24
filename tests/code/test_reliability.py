#!/usr/bin/env python3
"""Regression tests for measurement & process reliability fixes:
1. SIGTERM to paired.py kills its probe child process group (no orphans).
2. probe_run.py uses clean_env (strips exported CFLAGS) while honoring extra=.
3. run_iteration.py holds a per-iteration flock so concurrent runners refuse.
4. stages.py preserves paths containing spaces in argv for `next --run`.
"""

import json
import os
import shlex
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.normpath(os.path.join(HERE, os.pardir, os.pardir, 'skills',
	'auto-optimize-code', 'scripts'))
sys.path.insert(0, HERE)
sys.path.insert(0, SCRIPTS)

import probe_run
import stages
import test_runner as tr


def pid_alive(pid):
	try:
		os.kill(pid, 0)
		return True
	except ProcessLookupError:
		return False
	except PermissionError:
		return True


def main():
	suite = tr.Suite()

	with tempfile.TemporaryDirectory(prefix='autoopt reliability ') as base:
		base_path = Path(base)

		# 1. SIGTERM to paired.py kills probe child process group
		side_a = base_path / 'a'
		side_b = base_path / 'b'
		side_a.mkdir()
		side_b.mkdir()
		pid_file = base_path / 'child.pid'
		probe_script = base_path / 'hang_probe.py'
		probe_script.write_text(
			'import os, subprocess, sys, time\n'
			'child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\n'
			'with open({pid_file!r}, "w") as h:\n'
			'    h.write(str(child.pid))\n'
			'time.sleep(60)\n'.format(pid_file=str(pid_file))
		)
		proc = subprocess.Popen(
			[sys.executable, os.path.join(SCRIPTS, 'paired.py'),
			 '--a', str(side_a), '--b', str(side_b),
			 '--cmd', '{} {}'.format(shlex.quote(sys.executable),
				shlex.quote(str(probe_script)))],
			stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
		)
		deadline = time.monotonic() + 10
		while not pid_file.exists() and time.monotonic() < deadline:
			time.sleep(0.05)
		child_pid = int(pid_file.read_text().strip()) if pid_file.exists() else None
		proc.terminate()
		try:
			proc.wait(timeout=10)
		except subprocess.TimeoutExpired:
			proc.kill()
			proc.wait()
		time.sleep(0.2)
		suite.check('SIGTERM to paired.py kills probe grandchild process',
			child_pid is not None and not pid_alive(child_pid),
			(child_pid, pid_alive(child_pid) if child_pid else None))
		if child_pid and pid_alive(child_pid):
			try:
				os.kill(child_pid, signal.SIGKILL)
			except ProcessLookupError:
				pass

		# 2. probe_run strips exported CFLAGS via clean_env, allows explicit extra=
		out_env = base_path / 'env.txt'
		env_probe = base_path / 'env_probe.py'
		env_probe.write_text(
			'import os\n'
			'with open({out!r}, "w") as h:\n'
			'    h.write(os.environ.get("CFLAGS", "UNSET"))\n'
			'print("0.123")\n'.format(out=str(out_env))
		)
		saved_cflags = os.environ.get('CFLAGS')
		os.environ['CFLAGS'] = '-Ofast'
		try:
			sec = probe_run.run_probe(
				'{} {}'.format(shlex.quote(sys.executable),
					shlex.quote(str(env_probe))),
				str(side_a), 'a', str(base_path / 'cache'))
			stripped = out_env.read_text().strip()
			probe_run.run_probe(
				'{} {}'.format(shlex.quote(sys.executable),
					shlex.quote(str(env_probe))),
				str(side_a), 'a', str(base_path / 'cache'),
				extra=('CFLAGS=-O2',))
			explicit = out_env.read_text().strip()
		finally:
			if saved_cflags is None:
				os.environ.pop('CFLAGS', None)
			else:
				os.environ['CFLAGS'] = saved_cflags
		suite.check('probe_run strips exported CFLAGS via clean_env',
			abs(sec - 0.123) < 1e-6 and stripped == 'UNSET', (sec, stripped))
		suite.equal('probe_run still honors explicit extra= overrides',
			explicit, '-O2')

		# 3. Per-iteration flock refuses concurrent run_iteration.py on same iteration
		work = base_path / 'my search dir'
		src = base_path / 'src'
		src.mkdir()
		started_flag = base_path / 'started.flag'
		(src / 'bench.py').write_text(
			'import argparse, json, os, time\n'
			'p = argparse.ArgumentParser()\n'
			'p.add_argument("--seed", type=int)\n'
			'p.add_argument("--out")\n'
			'a = p.parse_args()\n'
			'os.makedirs(a.out, exist_ok=True)\n'
			'open({flag!r}, "w").write("1")\n'
			'time.sleep(1.2)\n'
			'json.dump({{"objective": 1.0}}, open(os.path.join(a.out, "metrics.json"), "w"))\n'.format(
				flag=str(started_flag))
		)
		subprocess.run(
			[sys.executable, os.path.join(SCRIPTS, 'autoopt.py'), 'init',
			 str(work), '--task', 't', '--command',
			 '{} bench.py --seed {{seed}} --out {{out}}'.format(sys.executable),
			 '--objective', 'ms', '--direction', 'min', '--no-gpu',
			 '--runs', '1', '--copy', str(src / 'bench.py')],
			check=True, capture_output=True, text=True
		)
		zero = work / 'autooptimize' / 'iterations' / '0'
		env_run = dict(os.environ, AUTOOPT_SKIP_SPEC_CHECK='1',
			AUTOOPT_SKIP_QUIET_CHECK='1')
		first = subprocess.Popen(
			[sys.executable, os.path.join(SCRIPTS, 'run_iteration.py'),
			 str(zero)],
			stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
			env=env_run
		)
		deadline = time.monotonic() + 10
		while not started_flag.exists() and time.monotonic() < deadline:
			time.sleep(0.05)
		second = subprocess.run(
			[sys.executable, os.path.join(SCRIPTS, 'run_iteration.py'),
			 str(zero)],
			capture_output=True, text=True, env=env_run
		)
		first_out, first_err = first.communicate(timeout=30)
		suite.check('second concurrent runner is refused by iteration flock',
			second.returncode != 0
			and 'another runner is already active' in second.stderr,
			(second.returncode, second.stderr))
		suite.equal('first runner still finishes cleanly',
			first.returncode, 0)

		# 4. stages.py preserves workspace paths with spaces in argv
		root = work / 'autooptimize'
		(root / 'spec.md').write_text('# Spec\n\nAll filled.\n')
		st_data = json.loads((root / 'state.json').read_text())
		st_data['setup'] = {'status': 'done'}
		(root / 'state.json').write_text(json.dumps(st_data))
		(root / 'ended.json').write_text(json.dumps({
			'winner': {'id': 0}, 'reason': 'budget'
		}))
		cfg = json.loads((root / 'config.json').read_text())
		cfg['after'] = {'ship': 'none'}
		(root / 'config.json').write_text(json.dumps(cfg))
		rows = stages.collect(str(work))
		stage, kind, text, argv = stages.next_action_spec(str(work), rows)
		suite.check('stages.next_action_spec keeps space-containing path intact in argv',
			kind == 'run' and argv is not None and str(work) in argv,
			(stage, kind, text, argv))

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))
	for line in suite.failed:
		print('  - ' + line)
	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
