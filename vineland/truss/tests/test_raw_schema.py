#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# pylint: disable=duplicate-code

import sys
import subprocess

def test_raw_schema():
	"""
	Run the raw schema tests in a subprocess.
	The raw and DSL test schemas register classes into the same global
	__tables__ dict on TrussBaseRaw, so they cannot coexist in one process.
	"""
	result = subprocess.run(
		[sys.executable, '-m', 'vineland.truss.tests.test_schema'],
		capture_output=True, text=True)
	assert result.returncode == 0, \
		f"raw schema tests failed:\n{result.stderr}\n{result.stdout}"
