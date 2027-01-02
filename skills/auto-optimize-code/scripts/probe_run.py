"""One timed run of a probe command, shared by `paired.py` and `cold.py`.

The command prints its seconds as the last number on its last line of
stdout and exits non-zero when its output is wrong.
"""

import os
import re
import sys
import math
import shlex
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
	sys.path.insert(0, HERE)

import autoopt

NUMBER = re.compile(r'[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?')


def _kill_group(process):
	"""Kill a probe's whole process group and reap it."""

	autoopt.stop_group(process)
	try:
		process.communicate(timeout=5)
	except (OSError, subprocess.TimeoutExpired) as error:
		print('warning: could not reap probe {}: {}'.format(process.pid, error),
			file=sys.stderr)


def run_probe(template, directory, side, cache, extra=(), pattern=None,
		timeout=autoopt.DEFAULT_COMMAND_TIMEOUT):
	"""The seconds one run of `template` printed, or exit with why it did not.

	`{src}` is `directory` and `{side}` the side's name, both shell-quoted.
	`cache` is the compiler cache the run gets for numba, Triton and
	Inductor; `extra` is `KEY=VALUE` items for the environment. `pattern` is
	a regex whose first group is the seconds on the last line, for output
	like `t=1.2s on GPU0` where the last number is not the time. A run past
	`timeout` seconds is killed with everything it started, and exits 4.
	"""

	if timeout is None:
		timeout = autoopt.DEFAULT_COMMAND_TIMEOUT
	env = autoopt.clean_env(os.environ)
	env.update(NUMBA_CACHE_DIR=cache,
		TRITON_CACHE_DIR=os.path.join(cache, 'triton'),
		TORCHINDUCTOR_CACHE_DIR=os.path.join(cache, 'inductor'))

	for item in extra:
		key, _, value = item.partition('=')
		env[key] = value

	command = template.format(src=shlex.quote(directory),
		side=shlex.quote(side))
	process = autoopt.start_session(command, env=env, text=True,
		stdout=subprocess.PIPE, stderr=subprocess.PIPE)

	try:
		out, err = process.communicate(timeout=timeout or None)
	except subprocess.TimeoutExpired:
		# The shell's children too: a hung tool outlives a killed shell.
		_kill_group(process)
		print('side {} timed out after {:.0f} s: {}'.format(side,
			timeout, command), file=sys.stderr)
		sys.exit(4)
	except BaseException:
		_kill_group(process)
		raise
	finally:
		autoopt.LIVE.discard(process)

	if process.returncode != 0:
		sys.exit('side {} failed (exit {}): {}\n{}'.format(side,
			process.returncode, command, (err or out)[-2000:]))

	lines = [line for line in out.splitlines() if line.strip()]
	last = lines[-1] if lines else ''
	numbers = NUMBER.findall(last)

	if pattern:
		found = re.search(pattern, last)
		numbers = [found.group(1)] if found else []

	if not numbers:
		sys.exit('side {} printed no number on its last line: {!r}'.format(
			side, lines[-1] if lines else ''))

	seconds = float(numbers[-1])
	if not math.isfinite(seconds):
		sys.exit('side {} printed a non-finite timing: {!r}'.format(side,
			numbers[-1]))

	return seconds
