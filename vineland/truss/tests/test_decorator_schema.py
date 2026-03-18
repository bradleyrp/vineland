#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import sys
import subprocess

def test_decorator_schema():
	"""
	Run the decorator schema tests in a subprocess.
	The decorator tests register YAML tags that conflict with the DSL tests, so
	they cannot coexist in one process.
	"""
	result = subprocess.run(
		[sys.executable, '-m', 'vineland.truss.tests.test_schema_decorator'],
		capture_output=True, text=True)
	assert result.returncode == 0, \
		f"decorator schema tests failed:\n{result.stderr}\n{result.stdout}"
