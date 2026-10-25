#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Tests for the application helpers in vineland.truss.app: the project root
search, the layered settings with their source, and the workspace loader.
"""

from pathlib import Path
from typing import Annotated

import pytest

from vineland.truss.app import AppSettings, ensure_truss_document
from vineland.truss.app import find_app_root, load_app_settings
from vineland.truss.app import load_workspace
from vineland.truss.schema import TrussBase, Desc, Unique, MaxLen

class AppCfgBase(TrussBase):
	pass

class AppCfgConfig(AppCfgBase):
	__tablename__ = 'appcfg_config'
	workspace: Annotated[str | None, Desc('data directory')] = None
	max_rows: Annotated[int | None, Desc('rows to show')] = None

class AppWsBase(TrussBase):
	_table_order = ['app_genre', 'app_shelf', 'app_genre_app_shelf']

class AppGenre(AppWsBase):
	name: Annotated[str, Unique, MaxLen(80)]
	app_shelf: list["AppShelf"]

class AppShelf(AppWsBase):
	_natural_key = 'label'
	label: Annotated[str, Unique, MaxLen(80)]
	app_book: list["AppBook"]
	app_genre: list["AppGenre"]

class AppBook(AppWsBase):
	title: Annotated[str, MaxLen(80)]
	app_shelf: "AppShelf | None" = None

_DEFAULTS = {'workspace': 'data', 'max_rows': 20}

def _project(tmp_path, settings_text=None):
	"""
	Make a project directory with a .appcfg directory and a subdirectory to
	start the root search from.
	"""
	root = tmp_path / 'project'
	(root / '.appcfg').mkdir(parents=True)
	(root / 'sub' / 'deeper').mkdir(parents=True)
	if settings_text is not None:
		(root / '.appcfg' / 'settings.yaml').write_text(settings_text)
	return root

def test_find_app_root_searches_upward(tmp_path):
	root = _project(tmp_path)
	assert find_app_root('appcfg', root / 'sub' / 'deeper') == root.resolve()
	assert find_app_root('appcfg', root) == root.resolve()
	assert find_app_root('appcfg', tmp_path) is None

def test_find_app_root_defaults_to_cwd(tmp_path, monkeypatch):
	root = _project(tmp_path)
	monkeypatch.chdir(root / 'sub')
	assert find_app_root('appcfg') == root.resolve()

def test_load_app_settings_layers_and_source(tmp_path, monkeypatch):
	monkeypatch.setenv('HOME', str(tmp_path / 'home'))
	monkeypatch.delenv('APPCFG_MAX_ROWS', raising=False)
	root = _project(tmp_path,
		'!appcfg_config\nworkspace: products\nmax_rows: 50\n')
	start = root / 'sub'
	app = load_app_settings('appcfg', AppCfgBase, AppCfgConfig,
		defaults=_DEFAULTS, start=start)
	assert isinstance(app, AppSettings)
	assert app.root == root.resolve()
	assert app.path == root.resolve() / '.appcfg' / 'settings.yaml'
	assert (app.settings.workspace, app.settings.max_rows) == (
		'products', 50)
	monkeypatch.setenv('APPCFG_MAX_ROWS', '3')
	app = load_app_settings('appcfg', AppCfgBase, AppCfgConfig,
		defaults=_DEFAULTS, start=start)
	assert app.settings.max_rows == 3
	# an unset command line option passes through as None and is skipped
	app = load_app_settings('appcfg', AppCfgBase, AppCfgConfig,
		defaults=_DEFAULTS, cli={'max_rows': None}, start=start)
	assert app.settings.max_rows == 3
	app = load_app_settings('appcfg', AppCfgBase, AppCfgConfig,
		defaults=_DEFAULTS, cli={'max_rows': 7}, start=start)
	assert app.settings.max_rows == 7

def test_load_app_settings_outside_a_project(tmp_path, monkeypatch):
	monkeypatch.setenv('HOME', str(tmp_path / 'home'))
	monkeypatch.delenv('APPCFG_MAX_ROWS', raising=False)
	app = load_app_settings('appcfg', AppCfgBase, AppCfgConfig,
		defaults=_DEFAULTS, start=tmp_path)
	assert app.root is None
	assert app.path == tmp_path / 'home' / '.config' / 'appcfg' / \
		'settings.yaml'
	assert not app.path.exists()
	assert app.settings.max_rows == 20

def test_resolve_path(tmp_path, monkeypatch):
	app = AppSettings(app_name='appcfg', settings=None, root=tmp_path,
		path=tmp_path / '.appcfg' / 'settings.yaml')
	assert app.resolve_path('data') == tmp_path / 'data'
	assert app.resolve_path('/abs/data') == Path('/abs/data')
	monkeypatch.chdir(tmp_path)
	outside = AppSettings(app_name='appcfg', settings=None, root=None,
		path=tmp_path)
	assert outside.resolve_path('data') == tmp_path / 'data'

_SHELF_A = """\
!document
app_genre:
- !app_genre
  name: novel
app_shelf:
- !app_shelf
  label: fiction
  app_book:
  - !app_book
    title: Emma
app_genre_app_shelf:
- !app_genre_app_shelf
  app_genre: novel
  app_shelf: fiction
"""

_SHELF_B = """\
!document
app_shelf:
- !app_shelf
  label: history
  app_book: []
"""

def test_load_workspace_reads_every_document(tmp_path):
	(tmp_path / 'b.yaml').write_text(_SHELF_B)
	(tmp_path / 'a.yaml').write_text(_SHELF_A)
	(tmp_path / 'notes.txt').write_text('not a document')
	workspace = load_workspace(AppWsBase, tmp_path)
	assert [fn.name for fn, _ in workspace.documents] == ['a.yaml', 'b.yaml']
	labels = [shelf.label for shelf in workspace.rows('app_shelf')]
	assert labels == ['fiction', 'history']
	assert workspace.rows('missing_table') == []
	# a join row names the rows it links, which resolve only in a database
	assert workspace.links('app_genre_app_shelf') == [
		{'app_genre': 'novel', 'app_shelf': 'fiction'}]
	# the document wrapper is made once, so a second load also works
	ensure_truss_document(AppWsBase)
	assert len(load_workspace(AppWsBase, tmp_path).documents) == 2

def test_load_workspace_errors_name_the_file(tmp_path):
	(tmp_path / 'bad.yaml').write_text(_SHELF_A.replace('label:', 'lable:'))
	with pytest.raises(ValueError) as info:
		load_workspace(AppWsBase, tmp_path)
	message = str(info.value)
	assert str(tmp_path / 'bad.yaml') in message
	assert 'label' in message
	with pytest.raises(FileNotFoundError):
		load_workspace(AppWsBase, tmp_path / 'absent')
