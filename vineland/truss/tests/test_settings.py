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
