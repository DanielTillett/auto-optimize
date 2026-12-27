#!/usr/bin/env python3
"""The process whose pid a background command prints (`autoopt.start_detached`).

	python3 detached.py LINE LOG

Runs the shell line LINE with its output in LOG, then adds `exit <code>`.

A shell in its place would die of a SIGTERM and pass it to nothing. This one
passes it on to all that LINE started, waits for them to clean up, and still
writes the code. It is started with SIGTERM blocked, so that one sent before
it is ready waits for it.
"""

import os
import signal
import subprocess
import sys
import time

# What is left this long after a SIGTERM is killed.
CLEAN_UP_SECONDS = 60


class Stopped(BaseException):
	pass


def stop(number, frame):
	# The group is this process's own, so the signal comes back here.
	signal.signal(signal.SIGTERM, signal.SIG_IGN)
	os.killpg(os.getpgrp(), signal.SIGTERM)
	raise Stopped


def others():
	"""The other processes of this group that still run."""

	found = []

	for name in os.listdir('/proc'):
		if name.isdigit() and int(name) != os.getpid():
			try:
				# In bytes: a process may have any name.
				with open('/proc/{}/stat'.format(name), 'rb') as handle:
					state, _, group = handle.read().rpartition(b')')[2]\
						.split()[:3]
			except OSError:
				continue
			if int(group) == os.getpgrp() and state != b'Z':
				found.append(int(name))

	return found


def main(line, log):
	job = None
	code = 128 + signal.SIGTERM

	try:
		signal.signal(signal.SIGTERM, stop)
		signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGTERM])
		with open(log, 'ab') as out:
			job = subprocess.Popen(line, shell=True, stdout=out,
				stderr=subprocess.STDOUT)
		code = job.wait()
		signal.signal(signal.SIGTERM, signal.SIG_IGN)
	except Stopped:
		end = time.monotonic() + CLEAN_UP_SECONDS
		left = others()

		while left:
			if time.monotonic() > end:
				for pid in left:
					try:
						os.kill(pid, signal.SIGKILL)
					except OSError:
						pass
			time.sleep(0.05)
			left = others()

		if job is not None:
			code = job.wait()

	with open(log, 'ab+') as out:
		# On a line of its own: the output may end inside one.
		if out.tell():
			out.seek(-1, os.SEEK_END)
			if out.read() != b'\n':
				out.write(b'\n')
		# As a shell counts a signal.
		out.write('exit {}\n'.format(code if code >= 0 else 128 - code)
			.encode())

	return 0


if __name__ == '__main__':
	sys.exit(main(*sys.argv[1:]))
