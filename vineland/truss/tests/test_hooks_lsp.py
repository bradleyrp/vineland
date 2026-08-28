#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# pylint: disable=duplicate-code

import sys
import subprocess

def test_hooks_lsp():
	"""
	Run the language server hook and handler tests in a subprocess.
	The hook tests register truss schemas, which conflict with the other
	schema tests in the same process, so they cannot coexist in one process.
	"""
	result = subprocess.run(
		[sys.executable, '-m', 'vineland.truss.tests.test_lsp_hooks'],
		capture_output=True, text=True)
	assert result.returncode == 0, \
		f"lsp hook tests failed:\n{result.stderr}\n{result.stdout}"
