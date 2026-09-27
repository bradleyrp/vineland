#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Tests for the registry and the editor writer. The writer imports schema
targets, so the end-to-end cases run the command line in a subprocess with
HOME pointed at a temporary directory to keep the global registry untouched.
"""

import os
import sys
import json
import shutil
import subprocess
from pathlib import Path

import json5
import pytest

from vineland.truss.config import truss_update_sublime_project

_SCHEMA = Path(__file__).parent / 'test_schema_dsl.py'

_DEV_PROJECT = '''{
	// a hand-written project that must keep this comment
	"folders": [{"path": "."}],
	"settings": {
		"LSP": {
			"LSP-pylsp": {"enabled": true},
			"LSP-yaml": {
				"enabled": true,
				"settings": {
					"yaml.validate": true,
					"yaml.customTags": [
						"!stale mapping",
					],
				},
				"selector": "source.yaml",
			},
		},
	},
}
'''

def _vv(cwd, home, *args):
	env = dict(os.environ, HOME=str(home))
	return subprocess.run(
		[sys.executable, '-m', 'vineland', 'truss', *args],
		cwd=str(cwd), env=env, capture_output=True, text=True, timeout=120)

def _project(tmp_path, name='proj'):
	root = tmp_path / name
	(root / 'data').mkdir(parents=True)
	shutil.copy2(_SCHEMA, root / 'schema.py')
	from vineland.truss.tests.settings import yaml_document_example
	(root / 'data' / 'one.yaml').write_text(yaml_document_example)
	return root

def test_update_sublime_project_preserves_comments(tmp_path):
	project = tmp_path / 'dev.sublime-project'
	project.write_text(_DEV_PROJECT)
	truss_update_sublime_project(
		['!author mapping', '!tag mapping'], project,
		schemas={'./.truss-schema.json': ['data/*.yaml']},
		lsp_command=['vv', 'truss', 'lsp', 'start', '-t', 'schema.py'])
	text = project.read_text()
	assert 'must keep this comment' in text
	parsed = json5.loads(text)
	lsp = parsed['settings']['LSP']
	assert lsp['LSP-yaml']['settings']['yaml.customTags'] == [
		'!author mapping', '!tag mapping']
	assert lsp['LSP-yaml']['settings']['yaml.schemas'] == {
		'./.truss-schema.json': ['data/*.yaml']}
	assert lsp['custom-lsp']['command'][-1] == 'schema.py'
	assert lsp['LSP-pylsp'] == {'enabled': True}
	# a second update with the same inputs leaves the file unchanged
	truss_update_sublime_project(
		['!author mapping', '!tag mapping'], project,
		schemas={'./.truss-schema.json': ['data/*.yaml']},
		lsp_command=['vv', 'truss', 'lsp', 'start', '-t', 'schema.py'])
	assert project.read_text() == text

def test_local_registry_and_editor_command(tmp_path):
	root = _project(tmp_path)
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(root, home, 'lsp', 'init', '-p', '.', '-n', 'proj',
		'-t', 'schema.py', '-f', 'data/*.yaml', '--local')
	assert result.returncode == 0, result.stderr
	registry = root / '.vineland' / 'settings.yaml'
	assert registry.exists()
	assert 'schema.py' in registry.read_text()
	# the global registry is untouched by a local init
	assert not (home / '.config' / 'vineland').exists()
	result = _vv(root, home, 'editor')
	assert result.returncode == 0, result.stderr
	for name in ('.truss-schema.json', 'proj.sublime-project',
			'.helix/languages.toml', 'nvim-lsp.lua', 'makefile'):
		assert (root / name).exists(), f'missing {name}'
	project = json.loads((root / 'proj.sublime-project').read_text())
	yaml_settings = project['settings']['LSP']['LSP-yaml']['settings']
	assert '!author mapping' in yaml_settings['yaml.customTags']
	assert yaml_settings['yaml.schemas'] == {
		'./.truss-schema.json': 'data/*.yaml'}
	command = project['settings']['LSP']['custom-lsp']['command']
	assert command[1:] == ['truss', 'lsp', 'start', '--no-schema-keys',
		'-t', './schema.py']
	helix = (root / '.helix' / 'languages.toml').read_text()
	if shutil.which('yaml-language-server'):
		# paired with yaml-language-server, which reports keys
		assert '"./.truss-schema.json" = "data/*.yaml"' in helix
		assert '--no-schema-keys' in helix
		assert '"!author mapping"' in helix
	else:
		# alone, so the truss server keeps reporting keys
		assert 'language-servers = ["truss-lsp"]' in helix
		assert '--no-schema-keys' not in helix
	# neovim runs the truss server alone, so it must keep reporting keys
	nvim = (root / 'nvim-lsp.lua').read_text()
	assert '--no-schema-keys' not in nvim
	# a store registered locally is not visible from another directory
	result = _vv(tmp_path, home, 'editor', '-n', 'proj')
	assert result.returncode != 0

def test_global_registry_by_name(tmp_path):
	root = _project(tmp_path)
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(tmp_path, home, 'lsp', 'init', '-p', str(root),
		'-n', 'glob', '-t', 'schema.py', '-e', 'helix')
	assert result.returncode == 0, result.stderr
	registry = home / '.config' / 'vineland' / 'settings.yaml'
	assert registry.exists()
	result = _vv(tmp_path, home, 'editor', '-n', 'glob')
	assert result.returncode == 0, result.stderr
	assert (root / '.helix' / 'languages.toml').exists()
	assert not (root / 'glob.sublime-project').exists()
	assert not (root / 'nvim-lsp.lua').exists()

def test_sublime_update_mode(tmp_path):
	root = _project(tmp_path)
	home = tmp_path / 'home'
	home.mkdir()
	(root / 'dev.sublime-project').write_text(_DEV_PROJECT)
	result = _vv(root, home, 'lsp', 'init', '-p', '.', '-n', 'proj',
		'-t', 'schema.py', '-e', 'sublime',
		'--sublime-update', 'dev.sublime-project', '--local')
	assert result.returncode == 0, result.stderr
	result = _vv(root, home, 'editor')
	assert result.returncode == 0, result.stderr
	text = (root / 'dev.sublime-project').read_text()
	assert 'must keep this comment' in text
	tags = json5.loads(text)['settings']['LSP']['LSP-yaml']['settings'][
		'yaml.customTags']
	assert '!stale mapping' not in tags and '!author mapping' in tags
	assert not (root / 'proj.sublime-project').exists()
	assert not (root / 'makefile').exists()

@pytest.mark.parametrize('bad', ['vim'])
def test_unknown_editor_rejected(tmp_path, bad):
	from vineland.truss.editor import spec_from_store
	from vineland.truss.config import TrussStore, TrussSchema
	store = TrussStore(name='x', path=str(tmp_path), editors=[bad],
		schema=[TrussSchema(target='schema.py')])
	with pytest.raises(ValueError, match='unknown editors'):
		spec_from_store(store)
