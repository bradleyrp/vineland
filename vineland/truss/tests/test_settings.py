#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Tests for the layered settings: environment variable coercion and config path
side effects.
"""

import pytest
from vineland.truss.schema import TrussBase
from vineland.truss.settings import resolve_settings, get_config_path
from vineland.truss.settings import save_settings, load_settings, scan_env

class SBase(TrussBase):
	pass

class SConfig(SBase):
	port: int | None = None
	ratio: float | None = None
	verbose: bool | None = None
	label: str | None = None

def test_env_values_are_coerced(monkeypatch, tmp_path):
	monkeypatch.setenv('HOME', str(tmp_path))
	monkeypatch.setenv('SAPP_PORT', '8080')
	monkeypatch.setenv('SAPP_RATIO', '0.5')
	monkeypatch.setenv('SAPP_VERBOSE', 'false')
	monkeypatch.setenv('SAPP_LABEL', 'x')
	inst = resolve_settings('sapp', SBase, SConfig)
	assert inst.port == 8080 and isinstance(inst.port, int)
	assert inst.ratio == 0.5
	assert inst.verbose is False
	assert inst.label == 'x'

def test_bad_env_value_raises(monkeypatch):
	monkeypatch.setenv('SAPP_PORT', 'eighty')
	with pytest.raises(ValueError, match='SAPP_PORT'):
		scan_env('sapp', SConfig)

def test_reading_does_not_create_config_dir(monkeypatch, tmp_path):
	monkeypatch.setenv('HOME', str(tmp_path))
	path = get_config_path('sapp')
	assert load_settings('sapp', SBase) is None
	assert not path.parent.exists()
	save_settings('sapp', SBase, SConfig(port=1))
	assert path.exists()
	loaded = load_settings('sapp', SBase)
	assert loaded is not None and loaded.port == 1

def test_config_dir_prefers_local_and_replaces_global(monkeypatch, tmp_path):
	from vineland.truss.settings import config_dir
	monkeypatch.setenv('HOME', str(tmp_path / 'home'))
	project = tmp_path / 'project'
	project.mkdir()
	# without a local directory every path is global
	assert config_dir('sapp', local_root=project) == \
		tmp_path / 'home' / '.config' / 'sapp'
	save_settings('sapp', SBase, SConfig(port=1, label='global'))
	# a local directory takes over entirely, so the global label is not
	#   merged into the local result
	(project / '.sapp').mkdir()
	assert config_dir('sapp', local_root=project) == project / '.sapp'
	save_settings('sapp', SBase, SConfig(port=2), local_root=project)
	inst = resolve_settings('sapp', SBase, SConfig, local_root=project)
	assert inst.port == 2
	assert inst.label is None
	assert get_config_path('sapp', local_root=project).parent == \
		project / '.sapp'

_FRESH_ENV_SCRIPT = '''
from typing import Annotated
from vineland.truss.schema import TrussBase, Desc
from vineland.truss.settings import resolve_settings
class FBase(TrussBase):
	pass
class FConfig(FBase):
	__tablename__ = 'f_config'
	port: Annotated[int | None, Desc('a port')] = None
	ratio: float | None = None
	verbose: Annotated[bool | None, Desc('a flag')] = None
inst = resolve_settings('fapp', FBase, FConfig)
assert inst.port == 8080 and isinstance(inst.port, int), repr(inst.port)
assert inst.ratio == 0.5, repr(inst.ratio)
assert inst.verbose is True, repr(inst.verbose)
'''

def test_env_coerced_before_finalization(tmp_path):
	# in a fresh interpreter the model is not finalized when the environment
	#   is scanned, so the types come from optional and Annotated annotations
	import os
	import sys
	import subprocess
	env = dict(os.environ, HOME=str(tmp_path), FAPP_PORT='8080',
		FAPP_RATIO='0.5', FAPP_VERBOSE='yes')
	result = subprocess.run([sys.executable, '-c', _FRESH_ENV_SCRIPT],
		env=env, capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr

class NBase(TrussBase):
	pass

class NConfig(NBase):
	__tablename__ = 'n_config'
	label: str | None = None
	n_page: list["NPage"]

class NPage(NBase):
	__tablename__ = 'n_page'
	notebook: str
	page: str

def _nested(tmp_path, text, **kwargs):
	(tmp_path / '.napp').mkdir()
	(tmp_path / '.napp' / 'settings.yaml').write_text(text)
	inst = resolve_settings('napp', NBase, NConfig, local_root=tmp_path,
		**kwargs)
	return inst, [(row.notebook, row.page) for row in inst.n_page]

def test_nested_rows_survive_layering(monkeypatch, tmp_path):
	monkeypatch.setenv('NAPP_LABEL', 'env')
	inst, rows = _nested(tmp_path, """\
!n_config
label: file
n_page:
- !n_page
  notebook: a.md
  page: a.html
- !n_page
  notebook: b.md
  page: b.html
""")
	assert rows == [('a.md', 'a.html'), ('b.md', 'b.html')]
	# the column layers still apply over a file with nested rows
	assert inst.label == 'env'

def test_nested_rows_absent_keep_defaults(tmp_path):
	_, rows = _nested(tmp_path, '!n_config\nlabel: file\n',
		defaults={'n_page': [NPage(notebook='d.md', page='d.html')]})
	assert rows == [('d.md', 'd.html')]
