#!/usr/bin/env python3
"""The process whose pid a background command prints (`autoopt.start_detached`).

	python3 detached.py LINE LOG

Runs the shell line LINE with its output in LOG, then adds `exit <code>`. A
SIGTERM goes on to all that LINE started; a shell in this one's place would
die of it and leave them running.
"""

import os
import signal
import subprocess
import sys


def stop(number, frame):
	# The group is this process's own, so the signal comes back here.
	signal.signal(signal.SIGTERM, signal.SIG_IGN)
	os.killpg(0, signal.SIGTERM)


def main(line, log):
	signal.signal(signal.SIGTERM, stop)

	with open(log, 'w') as out:
		code = subprocess.Popen(line, shell=True, stdout=out,
			stderr=subprocess.STDOUT).wait()

	with open(log, 'a') as out:
		# As a shell counts a signal.
		out.write('exit {}\n'.format(code if code >= 0 else 128 - code))


if __name__ == '__main__':
	main(*sys.argv[1:])
