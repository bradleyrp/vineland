#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# pylint: disable=duplicate-code

import sys
import subprocess

def test_parse_lsp():
	"""
	Run the language server parse-boundary tests in a subprocess.
	The parse tests register a truss schema, which conflicts with the other
	schema tests in the same process, so they cannot coexist in one process.
	"""
	result = subprocess.run(
		[sys.executable, '-m', 'vineland.truss.tests.test_lsp_parse'],
		capture_output=True, text=True)
	assert result.returncode == 0, \
		f"lsp parse tests failed:\n{result.stderr}\n{result.stdout}"
