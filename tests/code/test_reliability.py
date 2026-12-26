#!/usr/bin/env python3
"""Regression tests for measurement & process reliability fixes:
1. SIGTERM to paired.py kills its probe child process group (no orphans).
2. probe_run.py uses clean_env (strips exported CFLAGS) while honoring extra=.
3. run_iteration.py holds a per-iteration flock so concurrent runners refuse.
4. stages.py preserves paths containing spaces in argv for `next --run`.
5. run_iteration.py leases a GPU for runs past `runs_per_iteration`.
6. `autoopt.py check --id` leases a GPU.
7. So does code run on saved runs: A0's cached outputs, a compare, the tests.
8. `init` refuses `nan` and `inf`.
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

import autoopt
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

		# 5. A run past the configured count is a run: it needs the lease too.
		search = tr.make_search(os.path.join(base, 'extra'), runs=1)
		config = autoopt.load_config(search)
		autoopt.write_json(os.path.join(search, 'config.json'),
			dict(config, gpu=True))
		runner = ('import sys\nsys.path.insert(0, {!r})\nimport autoopt\n'
			'import run_iteration\n'
			'autoopt.macos_gpu_guard = lambda config: None\n'
			'sys.exit(run_iteration.main(sys.argv[1:]))\n').format(SCRIPTS)
		baseline = autoopt.iteration_dir(search, 0)

		def run(count, device=None):
			env = {key: value for key, value in os.environ.items()
				if key != 'CUDA_VISIBLE_DEVICES'}
			if device:
				env['CUDA_VISIBLE_DEVICES'] = device
			done = subprocess.run([sys.executable, '-c', runner, baseline,
				'--runs', str(count)], capture_output=True, text=True, env=env)
			return (done.returncode, (autoopt.load_result(search, 0) or
				{}).get('n_runs'), done.stdout + done.stderr)

		code, runs, out = run(1, '0')
		suite.check('a leased GPU run is measured', (code, runs) == (0, 1), out)
		code, runs, out = run(1)
		suite.check('reading saved runs again needs no lease',
			(code, runs) == (0, 1), out)
		code, runs, out = run(2)
		suite.check('a run past runs_per_iteration is refused without a lease',
			code != 0 and runs == 1 and 'gpu_command' in out, out)
		code, runs, out = run(2, '0')
		suite.check('and made with one', (code, runs) == (0, 2), out)
		code, runs, out = run(2)
		suite.check('after which it is read again without one',
			(code, runs) == (0, 2), out)
		code, runs, out = run(-1)
		suite.check('a run count below one is refused', code != 0
			and 'at least 1' in out, out)
		config = autoopt.load_config(search)
		autoopt.write_json(os.path.join(search, 'config.json'), dict(config,
			checks=dict(config.get('checks') or {}, first_call='echo 0.01')))
		code, runs, out = run(2)
		suite.check('a first-call check not yet made needs the lease', code != 0
			and 'gpu_command' in out, out)
		code, runs, out = run(2, '0')
		suite.check('and is made with one', code == 0 and 'cold' in out, out)
		code, runs, out = run(2)
		suite.check('and read again without one', code == 0, out)

		# 6. `check --id` runs the iteration's code, so it is leased as well.
		config = autoopt.load_config(search)
		autoopt.write_json(os.path.join(search, 'config.json'), dict(config,
			checks=dict(config['checks'], compare='touch {reference}/saved '
				'&& echo devices $CUDA_VISIBLE_DEVICES')))
		checker = runner.replace('run_iteration', 'autoopt')

		def check(*flags, device=None):
			env = {key: value for key, value in os.environ.items()
				if key != 'CUDA_VISIBLE_DEVICES'}
			if device:
				env['CUDA_VISIBLE_DEVICES'] = device
			done = subprocess.run([sys.executable, '-c', checker, 'check',
				search, *flags], capture_output=True, text=True, env=env)
			return done.returncode, done.stdout + done.stderr

		code, out = check('--id', '0')
		suite.check('check --id is refused without a lease', code != 0
			and 'gpu_command' in out and 'devices' not in out.replace(
			'CUDA_VISIBLE_DEVICES', ''), out)
		code, out = check('--id', '0', device='0')
		suite.check('and runs both checks with one', code == 0
			and 'devices 0' in out and 'cold first call' in out, out)
		code, out = check('--id', '9')
		suite.check('an iteration with no result is refused before the lease',
			code != 0 and 'needs a result.json' in out, out)

		# 7. The runs are saved, and code runs for another reason. Each command
		# writes down the devices it saw. The runner starts again under
		# gpu_command, so it must release its locks first.
		seen = os.path.join(base, 'seen')
		record = 'echo "{}[$CUDA_VISIBLE_DEVICES]" >> "' + seen + '"'
		scripts = {}
		for name in ('run_iteration', 'autoopt'):
			scripts[name] = os.path.join(base, 'lease_{}.py'.format(name))
			with open(scripts[name], 'w') as out:
				out.write(runner.replace('run_iteration', name))

		def configure(**changes):
			config = autoopt.read_json(os.path.join(search, 'config.json'))
			autoopt.write_json(os.path.join(search, 'config.json'),
				dict(config, **changes))

		def compare(word):
			return {'compare': record.format(word) + '; touch {reference}/saved'}

		def devices(name, *arguments):
			"""The exit code, what ran on which devices, and the output."""

			open(seen, 'w').close()
			env = {key: value for key, value in os.environ.items()
				if key != 'CUDA_VISIBLE_DEVICES'}
			done = subprocess.run([sys.executable, scripts[name], *arguments],
				capture_output=True, text=True, env=env, timeout=300)
			with open(seen) as infile:
				return (done.returncode, sorted(set(infile.read().split())),
					done.stdout + done.stderr)

		configure(checks=compare('none'))
		got = devices('run_iteration', baseline)
		suite.check('A0\'s compare outputs are not cached without a lease',
			got[0] != 0 and got[1] == [] and 'gpu_command' in got[2], got)
		configure(gpu_command='env CUDA_VISIBLE_DEVICES=7',
			checks=compare('one'))
		got = devices('run_iteration', baseline)
		suite.check('the runner caches them under one', got[:2] == (0,
			['one[7]']), got)
		configure(checks=compare('two'))
		got = devices('autoopt', 'check', search, '--reference')
		suite.check('so does check --reference', got[:2] == (0, ['two[7]']), got)
		got = devices('autoopt', 'check', search, '--reference')
		suite.check('which leases nothing when they are cached', got[:2] == (0,
			[]) and 'no GPU lease held' not in got[2], got)
		got = devices('run_iteration', baseline)
		suite.check('a compare on saved runs is leased', got[:2] == (0,
			['two[7]']), got)
		configure(tests={'command': record.format('tests'),
			'timeout_seconds': 60})
		got = devices('run_iteration', baseline, '--full-tests')
		suite.check('so are the unit tests', got[:2] == (0, ['tests[7]']), got)
		got = devices('run_iteration', baseline, '--full-tests')
		suite.check('and both are read again without a lease', got[:2] == (0,
			[]) and 'no GPU lease held' not in got[2], got)

		# 8. A number that is not one is refused before the search is made.
		for flag, value in (('--floor', 'nan'), ('--after',
				'{"pair_cap_hours": NaN}'), ('--after',
				'{"budget_hours": 1e999}')):
			done = subprocess.run([sys.executable, os.path.join(SCRIPTS,
				'autoopt.py'), 'init', os.path.join(base, 'refused'), '--task',
				't', '--command', 'true {seed} {out}', '--objective', 'score',
				'--direction', 'min', '--no-gpu', flag, value],
				capture_output=True, text=True)
			suite.check('init {} {} is refused'.format(flag, value),
				done.returncode != 0 and 'finite' in done.stderr,
				done.stderr[-300:])

	print('\n{} passed, {} failed'.format(len(suite.passed), len(suite.failed)))
	for line in suite.failed:
		print('  - ' + line)
	return 1 if suite.failed else 0


if __name__ == '__main__':
	sys.exit(main())
