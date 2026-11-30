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

_WRITE_SPEC = '''
import sys
from vineland.truss.editor import EditorSpec, SchemaSpec, write_editor_configs
root, schema, base, update, data = sys.argv[1:6]
spec = EditorSpec(name='proj', root=root, editors=['sublime'],
	schemas=[SchemaSpec(target=schema, files=['**/one.yaml'])],
	folders=[data] if data else [],
	sublime_base=base or None, sublime_update=update or None)
write_editor_configs(spec)
'''

def _write_spec(root, schema, *, base='', update='', data=''):
	result = subprocess.run(
		[sys.executable, '-c', _WRITE_SPEC, str(root), str(schema),
			str(base), str(update), str(data)],
		capture_output=True, text=True, timeout=120)
	assert result.returncode == 0, result.stderr

def _resolved_schemas(project_fn):
	"""
	Resolve each yaml.schemas key of a Sublime project the way
	yaml-language-server does: a file URI is absolute, and a relative path
	is joined onto the workspace root, which Sublime sets to the first
	project folder.
	"""
	from urllib.parse import urlparse, unquote
	project = json5.loads(project_fn.read_text())
	first = Path(project['folders'][0]['path']).expanduser()
	workspace_dn = project_fn.parent / first
	schemas = project['settings']['LSP']['LSP-yaml']['settings'][
		'yaml.schemas']
	resolved = []
	for key in schemas:
		if key.startswith('file://'):
			resolved.append(Path(unquote(urlparse(key).path)))
		else:
			resolved.append(workspace_dn / key)
	return resolved

def test_sublime_schemas_resolve_outside_store(tmp_path):
	# the store lives in a configuration directory while the project's
	#   first folder is a source tree elsewhere, as in a consumer whose data
	#   files are spread over several directories
	store = tmp_path / 'config'
	store.mkdir()
	repo = tmp_path / 'repo'
	repo.mkdir()
	(repo / 'dev.sublime-project').write_text(_DEV_PROJECT)
	data = _project(tmp_path, 'data') / 'data'
	_write_spec(store, tmp_path / 'data' / 'schema.py',
		base=repo / 'dev.sublime-project', data=data)
	project_fn = store / 'proj.sublime-project'
	folders = json5.loads(project_fn.read_text())['folders']
	assert folders[0]['path'] == str(repo)
	resolved = _resolved_schemas(project_fn)
	assert resolved and all(fn.is_file() for fn in resolved), resolved

def test_sublime_update_schemas_resolve_outside_store(tmp_path):
	root = _project(tmp_path)
	elsewhere = tmp_path / 'elsewhere'
	elsewhere.mkdir()
	project_fn = tmp_path / 'dev.sublime-project'
	project_fn.write_text(_DEV_PROJECT.replace(
		'"path": "."', f'"path": "{elsewhere}"'))
	_write_spec(root, root / 'schema.py', update=project_fn)
	resolved = _resolved_schemas(project_fn)
	assert resolved and all(fn.is_file() for fn in resolved), resolved

def test_sublime_schemas_stay_relative_inside_store(tmp_path):
	root = _project(tmp_path)
	_write_spec(root, root / 'schema.py')
	project_fn = root / 'proj.sublime-project'
	schemas = json5.loads(project_fn.read_text())['settings']['LSP'][
		'LSP-yaml']['settings']['yaml.schemas']
	assert list(schemas) == ['./.truss-schema.json']
	assert all(fn.is_file() for fn in _resolved_schemas(project_fn))

@pytest.mark.parametrize('bad', ['vim'])
def test_unknown_editor_rejected(tmp_path, bad):
	from vineland.truss.editor import spec_from_store
	from vineland.truss.config import TrussStore, TrussSchema
	store = TrussStore(name='x', path=str(tmp_path), editors=[bad],
		schema=[TrussSchema(target='schema.py')])
	with pytest.raises(ValueError, match='unknown editors'):
		spec_from_store(store)

def test_sandbox_command_without_registry(tmp_path):
	# a sandbox from demo or --sandbox is never registered, so the command
	#   must regenerate it from its directory alone
	root = tmp_path / 'box'
	root.mkdir()
	shutil.copy2(_SCHEMA, root / 'schema.py')
	from vineland.truss.tests.settings import yaml_document_example
	(root / 'data.yaml').write_text(yaml_document_example)
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(tmp_path, home, 'lsp', 'sandbox', '-p', str(root))
	assert result.returncode == 0, result.stderr
	for name in ('.truss-schema.json', 'nvim-lsp.lua', 'makefile'):
		assert (root / name).exists(), f'missing {name}'
	assert (root / 'data.yaml').read_text() == yaml_document_example
	# the working directory is the default
	(root / 'nvim-lsp.lua').unlink()
	result = _vv(root, home, 'lsp', 'sandbox')
	assert result.returncode == 0, result.stderr
	assert (root / 'nvim-lsp.lua').exists()
	# a directory without schema.py is rejected
	empty = tmp_path / 'empty'
	empty.mkdir()
	result = _vv(tmp_path, home, 'lsp', 'sandbox', '-p', str(empty))
	assert result.returncode != 0
	assert 'no schema.py' in result.stderr

def test_demo_project(tmp_path):
	# the demo writes a project with a local registry and three schema
	#   targets, and its documents validate against their schemas
	root = tmp_path / 'demo'
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(tmp_path, home, 'lsp', 'demo', '-p', str(root))
	assert result.returncode == 0, result.stderr
	for name in ('library.py', 'timesheet.py', 'config.py',
			'data/library.yaml', 'data/timesheet.yaml',
			'.demo/settings.yaml', '.vineland/settings.yaml',
			'.truss-schema.json', 'demo.sublime-project',
			'nvim-lsp.lua', 'makefile'):
		assert (root / name).exists(), f'missing {name}'
	# the makefile opens the project file the writer named after the store,
	#   not after the directory
	result = subprocess.run(['make', '-n', 'subl'], cwd=str(root),
		capture_output=True, text=True, timeout=60)
	assert result.returncode == 0, result.stderr
	assert 'subl -n demo.sublime-project' in result.stdout
	# the neovim targets open the primary document with the init directly
	#   and through vv truss nvim
	for target, expect in (('nvim', 'nvim -u nvim-lsp.lua data/library.yaml'),
			('vv-nvim', 'truss nvim data/library.yaml')):
		result = subprocess.run(['make', '-n', target], cwd=str(root),
			capture_output=True, text=True, timeout=60)
		assert result.returncode == 0, result.stderr
		assert expect in result.stdout, result.stdout
	nvim = (root / 'nvim-lsp.lua').read_text()
	for target in ('library.py', 'timesheet.py', 'config.py'):
		assert target in nvim
	for target, doc in (('library.py', 'data/library.yaml'),
			('config.py', '.demo/settings.yaml')):
		result = _vv(root, home, 'lsp', 'validate',
			'-t', str(root / target), '-f', str(root / doc))
		assert result.returncode == 0, result.stderr
		assert 'no errors' in result.stdout
	# the registry regenerates the same files, and the single-schema
	#   sandbox command points to it
	(root / 'nvim-lsp.lua').unlink()
	result = _vv(root, home, 'editor')
	assert result.returncode == 0, result.stderr
	assert (root / 'nvim-lsp.lua').exists()
	result = _vv(root, home, 'lsp', 'sandbox')
	assert result.returncode != 0
	assert 'vv truss editor' in result.stderr
	# nothing is written to the home directory
	assert not (home / '.config').exists()

def _feature_results(tmp_path, spec, root):
	"""
	Run vineland.truss.lspcheck over a project in a subprocess, since the
	language server registers the project schemas in its process, and return
	the results keyed by feature.
	"""
	spec_fn = tmp_path / 'spec.json'
	spec_fn.write_text(json.dumps(spec))
	result = subprocess.run(
		[sys.executable, '-m', 'vineland.truss.lspcheck',
			str(spec_fn), str(root)],
		capture_output=True, text=True, timeout=120)
	assert result.returncode == 0, result.stderr
	return json.loads(result.stdout)

def test_demo_exercises_every_feature(tmp_path):
	# each feature in lspcheck.FEATURES has a check against the demo files,
	#   and the edit in each check produces the expected server response
	from vineland.truss.lsp import DEMO_FEATURE_SPEC
	from vineland.truss.lspcheck import FEATURES, format_failures
	root = tmp_path / 'demo'
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(tmp_path, home, 'lsp', 'demo', '-p', str(root))
	assert result.returncode == 0, result.stderr
	results = _feature_results(tmp_path, DEMO_FEATURE_SPEC, root)
	assert set(results) == set(FEATURES)
	assert not format_failures(results), format_failures(results)
	# a missing check, a name outside the list, and an edit whose message
	#   was already present each fail
	spec = json.loads(json.dumps(DEMO_FEATURE_SPEC))
	del spec['checks']['hover']
	spec['checks']['not_a_feature'] = spec['checks']['definition']
	spec['checks']['hook_diagnostic']['append'] = '\n'
	results = _feature_results(tmp_path, spec, root)
	failed = {name for name, (ok, _) in results.items() if not ok}
	assert failed == {'hover', 'not_a_feature', 'hook_diagnostic'}, results
	# the demo demonstrates every feature, so it skips none
	assert 'skip' not in DEMO_FEATURE_SPEC
	# a feature skipped with a reason holds. a skip without a reason, beside
	#   a check, or for a name outside the list fails
	spec = json.loads(json.dumps(DEMO_FEATURE_SPEC))
	for name in ('reference_diagnostic', 'value_completion', 'definition'):
		del spec['checks'][name]
	spec['skip'] = {
		'reference_diagnostic': 'the schema has no join tables',
		'value_completion': 'the schema has no join tables',
		'definition': ' ',
		'hover': 'this one has a check',
		'not_a_feature': 'not in the list'}
	results = _feature_results(tmp_path, spec, root)
	failed = {name for name, (ok, _) in results.items() if not ok}
	assert failed == {'definition', 'hover', 'not_a_feature'}, results
	assert results['reference_diagnostic'][1] == (
		'skipped: the schema has no join tables')

def test_nvim_command_finds_project_init(tmp_path):
	# the init is found upward from the file, so the command works from any
	#   working directory, and the file may not exist yet
	from vineland.truss.editor import nvim_command
	project = tmp_path / 'proj'
	(project / 'data' / 'deep').mkdir(parents=True)
	init = project / 'nvim-lsp.lua'
	init.write_text('-- init')
	doc = project / 'data' / 'deep' / 'new.yaml'
	assert nvim_command([doc]) == ['nvim', '-u', str(init.resolve()),
		str(doc)]
	assert nvim_command([], cwd=project / 'data') == [
		'nvim', '-u', str(init.resolve())]
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(tmp_path, home, 'nvim', '-n', str(doc))
	assert result.returncode == 0, result.stderr
	assert result.stdout.strip() == \
		f'nvim -u {init.resolve()} {doc}'

def test_nvim_command_errors(tmp_path):
	# a missing init names the command that writes it, and files from two
	#   projects are refused
	from vineland.truss.editor import nvim_command
	registry = tmp_path / 'store'
	(registry / '.vineland').mkdir(parents=True)
	(registry / '.vineland' / 'settings.yaml').write_text('!truss_config\n')
	with pytest.raises(ValueError, match='vv truss editor -p'):
		nvim_command([registry / 'a.yaml'])
	sandbox = tmp_path / 'sandbox'
	sandbox.mkdir()
	(sandbox / 'schema.py').write_text('')
	with pytest.raises(ValueError, match='vv truss lsp sandbox -p'):
		nvim_command([sandbox / 'a.yaml'])
	for name in ('one', 'two'):
		(tmp_path / name).mkdir()
		(tmp_path / name / 'nvim-lsp.lua').write_text('')
	with pytest.raises(ValueError, match='different'):
		nvim_command([tmp_path / 'one' / 'a.yaml', tmp_path / 'two' / 'b.yaml'])
	home = tmp_path / 'home'
	home.mkdir()
	result = _vv(tmp_path, home, 'nvim', '-n', str(registry / 'a.yaml'))
	assert result.returncode != 0
	assert 'vv truss editor -p' in result.stderr

def test_sublime_command_relative_to_project(tmp_path):
	# a vv inside the project directory is written with ${project_path},
	#   which Sublime LSP expands, so the tracked file names no machine path
	from vineland.truss.editor import _sublime_command
	project = tmp_path / 'proj'
	(project / '.venv' / 'bin').mkdir(parents=True)
	args = ['truss', 'lsp', 'start', '-t', 'pkg.models.Base']
	inside = [str(project / '.venv' / 'bin' / 'vv')] + args
	assert _sublime_command(inside, project) == \
		['${project_path}/.venv/bin/vv'] + args
	outside = [str(tmp_path / 'elsewhere' / 'vv')] + args
	assert _sublime_command(outside, project) == outside

def test_json5_conflict_names_the_remedy(tmp_path, monkeypatch):
	import types
	from vineland.truss.editor import EditorSpec
	from vineland.truss.editor import _update_sublime
	# the json5 package leaves the loader of json-five in place and replaces
	#   the parser that it imports, so the loader fails with ImportError
	monkeypatch.delitem(sys.modules, 'json5.loader', raising=False)
	monkeypatch.setitem(
		sys.modules, 'json5.parser', types.ModuleType('json5.parser'))
	project = tmp_path / 'dev.sublime-project'
	project.write_text(_DEV_PROJECT)
	with pytest.raises(ImportError, match='reinstall json-five'):
		truss_update_sublime_project(['!author mapping'], project)
	spec = EditorSpec(name='proj', root=tmp_path, schemas=[],
		sublime_update=str(project))
	with pytest.raises(ImportError, match='reinstall json-five'):
		_update_sublime(spec, tmp_path, ['!author mapping'], {}, ['vv'])
	assert project.read_text() == _DEV_PROJECT
