#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# ATTRIBUTION: via anthropic claude code opus 4.6

import sys
import subprocess

def test_hooks_schema():
	"""
	Run the schema hooks tests in a subprocess.
	The hooks tests register YAML tags that conflict with the other schema
	tests, so they cannot coexist in one process.
	"""
	result = subprocess.run(
		[sys.executable, '-m', 'vineland.truss.tests.test_schema_hooks'],
		capture_output=True, text=True)
	assert result.returncode == 0, \
		f"hooks schema tests failed:\n{result.stderr}\n{result.stdout}"
