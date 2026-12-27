"""Profile a representative Python command before creating a search."""

import hashlib
import json
import os
import pstats
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time

import autoopt


SKIP = {'.git', '.venv', '__pycache__', '.vera', '.pytest_cache', '.ruff_cache'}


def ignored(folder, entries):
	return {item for item in entries if item in SKIP
		or os.path.islink(os.path.join(folder, item))}


def project_environment(source, work):
	"""Import the copied project ahead of an editable installation."""

	env = autoopt.clean_env()
	paths = []
	value = env.get('PYTHONPATH')
	for item in value.split(os.pathsep) if value else ():
		# The benchmark runs with cwd=work. Resolve relative paths as if the
		# original command had been run from the project, not the caller.
		path = os.path.realpath(os.path.join(source, item))
		if os.path.commonpath([source, path]) == source:
			path = os.path.join(work, os.path.relpath(path, source))
		paths.append(path)
	# An editable src layout should not import same-named root scripts.
	src = os.path.join(work, 'src')
	paths.append(src if os.path.isdir(src) else work)
	env['PYTHONPATH'] = os.pathsep.join(dict.fromkeys(paths))
	return env


def measure(folder, argv, timeout, env, profile=None):
	command = [sys.executable, '-B']
	if profile:
		# -m would put cwd ahead of the copied src package. Let cProfile
		# add the script's directory, as in the unprofiled runs. Python 3.15
		# moved its main() to profiling.tracing.
		command.extend(['-c', "import sys\nif sys.path[:1] == ['']: sys.path.pop(0)\n"
			"import cProfile\nif not hasattr(cProfile, 'main'):\n"
			"\timport profiling.tracing as cProfile\ncProfile.main()", '-o', profile])
	with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
		start = time.monotonic()
		process = None
		try:
			with autoopt.stop_held():
				process = subprocess.Popen(command + argv, cwd=folder,
					stdout=out, stderr=err, stdin=subprocess.DEVNULL, env=env,
					start_new_session=True)
			# Popen.wait(timeout=...) polls with a growing sleep on older
			# Python versions. That rounds short measurements up to the next poll.
			waiter = threading.Thread(target=process.wait, daemon=True)
			waiter.start()
			waiter.join(timeout)
		except BaseException:
			if process is not None:
				autoopt.kill_group(process)
			raise
		elapsed = time.monotonic() - start
		if waiter.is_alive():
			autoopt.kill_group(process)
			waiter.join(timeout=1)
			autoopt.fail('scout timed out after {:g} seconds'.format(timeout))
		# A script can exit normally while a worker still uses the checkout.
		# Stop that group before measuring another run or releasing the copy.
		stopped = autoopt.stop_group(process)
		if stopped is None:
			autoopt.fail('scout could not stop remaining workers')
		if stopped:
			# Give signalled workers time to exit before releasing their copy.
			for _ in range(20):
				try:
					os.killpg(process.pid, 0)
				except OSError:
					break
				time.sleep(0.01)
			autoopt.fail('scout stopped unfinished child processes. Make the script '
				'wait for its workers before it exits.')
		if process.returncode:
			err.seek(max(0, err.tell() - 1500))
			autoopt.fail('scout command exited {}: {}'.format(process.returncode,
				err.read().decode(errors='replace').strip()))
		length = out.tell()
		digest = hashlib.sha256()
		out.seek(0)
		for chunk in iter(lambda: out.read(65536), b''):
			digest.update(chunk)
		return elapsed, digest.digest() if length else None


def hotspots(profile, folder, source):
	"""Rank project functions by self time. Cumulative costs overlap."""

	stats = pstats.Stats(profile)
	rows = []
	outside = set()
	for (path, line, name), (_, calls, seconds, _, _) in stats.stats.items():
		if name == '<module>' or path.startswith(('<', '~')) or not stats.total_tt:
			continue
		path = os.path.realpath(os.path.join(folder, path))
		if not os.path.isfile(path):
			continue
		if os.path.commonpath([folder, path]) == folder:
			file = os.path.relpath(path, folder)
		elif os.path.commonpath([source, path]) == source:
			file = os.path.relpath(path, source)
			outside.add(file)
		else:
			continue
		share = seconds / stats.total_tt
		rows.append({'file': file, 'line': line,
			'function': name, 'calls': calls, 'self_share': share,
			'ceiling': 1 / (1 - share) if share < 1 else None})
	return sorted(rows, key=lambda row: -row['self_share'])[:3], sorted(outside)


def scout(args):
	argv = args.command[:]
	if argv[:1] == ['--']:
		argv.pop(0)
	if argv and re.fullmatch(r'python(?:3(?:\.\d+)?)?', argv[0]):
		argv.pop(0)
	folder = os.path.realpath(os.path.expanduser(args.repo))
	if not argv or argv[0].startswith('-') or os.path.isabs(argv[0]) or \
			'..' in argv[0].split(os.sep) or not os.path.isfile(os.path.join(folder, argv[0])):
		autoopt.fail('give a Python script relative to --repo after --')
	parent = folder
	for part in os.path.normpath(argv[0]).split(os.sep):
		if ignored(parent, [part]):
			autoopt.fail('scout cannot copy {}. Choose a script outside symlinks '
				'and excluded directories.'.format(argv[0]))
		parent = os.path.join(parent, part)
	if not 2 <= args.runs <= 20 or not autoopt.finite_number(args.timeout) \
			or args.timeout <= 0:
		autoopt.fail('scout needs 2 to 20 runs and a positive finite timeout')

	times, startup, outputs = [], [], set()
	with tempfile.TemporaryDirectory(prefix='scout-') as tmp:
		tmp = os.path.realpath(tmp)
		if os.path.commonpath([folder, tmp]) == folder:
			autoopt.fail('choose an AUTOOPT_TMPDIR outside the project')
		profile = os.path.join(tmp, 'call.prof')
		try:
			for index in range(args.runs + 1):
				with tempfile.TemporaryDirectory(dir=tmp) as run:
					work = os.path.join(run, 'project')
					shutil.copytree(folder, work, ignore=ignored)
					env = project_environment(folder, work)
					if index == args.runs:
						measure(work, argv, args.timeout, env, profile)
						rows, outside = hotspots(profile, work, folder)
					else:
						startup.append(measure(work, ['-c', 'pass'], args.timeout, env)[0])
						seconds, digest = measure(work, argv, args.timeout, env)
						times.append(seconds)
						outputs.add(digest)
		except (OSError, ValueError, EOFError) as error:
			autoopt.fail('cannot profile this project: {}'.format(error))

	median = statistics.median(times)
	spread = (max(times) - min(times)) / median if median else 1
	stdout = 'empty' if outputs == {None} else 'stable' if len(outputs) == 1 else 'varies'
	overhead = statistics.median(startup)
	workload = max(0, median - overhead)
	if outside or stdout == 'varies' or spread > 0.2 or workload < 0.01:
		advice = 'check benchmark'
	elif not rows or rows[0]['self_share'] < 0.05:
		advice = 'no clear Python target'
	else:
		advice = 'investigate'
	report = {'advice': advice, 'median_seconds': median, 'runs_seconds': times,
		'relative_range': spread, 'stdout': stdout, 'hotspots': rows,
		'startup_seconds': overhead, 'estimated_workload_seconds': workload,
		'imports_from_source': outside}
	if args.json:
		print(json.dumps(report, indent='\t'))
	else:
		print('{}: {:.4g} s median, {:.1%} range, stdout {}'.format(
			advice, median, spread, stdout))
		print('Interpreter start-up {:.4g} s, estimated workload {:.4g} s'.format(
			overhead, workload))
		if outside:
			print('Warning: imported from the original project: ' + ', '.join(outside))
		for row in rows:
			ceiling = '{:.2f}x'.format(row['ceiling']) if row['ceiling'] else 'unbounded'
			print('  {}:{} {}  {:.1%} self time, profiled workload ceiling {}'.format(
				row['file'], row['line'], row['function'], row['self_share'], ceiling))
		print('Profile estimates only. Confirm the workload and correctness gates before init.')
	return 0
