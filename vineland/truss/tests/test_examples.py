#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Run each minimum working example in demo mode and one in sandbox mode.

Each example defines a schema at import time and runs its demo under
__main__, so every example runs in its own interpreter to keep the schemas
apart.
"""

import os
import sys
import subprocess
import pkgutil
import pytest
from vineland.truss import examples

_EXAMPLES = sorted(
	name for _, name, _ in pkgutil.iter_modules(examples.__path__)
	if name.startswith('mwe_'))

def _run(module, *args):
	return subprocess.run(
		[sys.executable, '-m', f'vineland.truss.examples.{module}', *args],
		capture_output=True, text=True, timeout=120)

def test_examples_discovered():
	assert _EXAMPLES, 'no mwe_* modules found in vineland.truss.examples'

@pytest.mark.parametrize('module', _EXAMPLES)
def test_example_demo_runs(module):
	result = _run(module)
	assert result.returncode == 0, \
		f'{module} failed:\n{result.stderr}\n{result.stdout}'
	assert result.stdout.strip(), f'{module} printed nothing'

def test_example_sandbox_generates_editor_files(tmp_path):
	result = _run('mwe_schema_yaml', '--sandbox', str(tmp_path))
	assert result.returncode == 0, \
		f'sandbox failed:\n{result.stderr}\n{result.stdout}'
	for name in ('schema.py', 'data.yaml', 'makefile',
			'.truss-schema.json', 'nvim-lsp.lua'):
		assert os.path.exists(tmp_path / name), f'missing {name}'
