#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import subprocess
import sys
import logging
from threading import Thread
logger = logging.getLogger(__name__)

def basher(cmd, *, cwd=None, text=True, check=False, env=None):
	"""
	Run a BASH command while streaming and capturing the output.
	"""
	proc = subprocess.Popen(
		cmd,
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		cwd=cwd,
		text=text,
		env=env)

	stdout_lines = []
	stderr_lines = []

	def read_stderr():
		for line in proc.stderr:  # pyright: ignore[reportOptionalIterable]
			logger.warning(f"[stderr] {line.rstrip()}")
			stderr_lines.append(line)

	t = Thread(target=read_stderr)
	t.start()

	for line in proc.stdout:  # pyright: ignore[reportOptionalIterable]
		sys.stdout.write(line)
		stdout_lines.append(line)

	t.join()
	proc.wait()

	result = subprocess.CompletedProcess(
		cmd,
		returncode=proc.returncode,
		stdout=''.join(stdout_lines),
		stderr=''.join(stderr_lines))

	if check and result.returncode != 0:
		raise subprocess.CalledProcessError(
		result.returncode, cmd,
		output=result.stdout,
		stderr=result.stderr)

	return result
