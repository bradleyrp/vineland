#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Clone the ref/scaffold application, rename it, and run its tests against
this vineland, and test the rename on its own.

The clone goes in a directory with no vineland beside it, and the rename
links it to this checkout through vv truss rename-app, so its tests run
against the working tree, not a release, and the link is tested too. The
clone is renamed before it is installed, so the test also covers a renamed
project. Its tests include the editor feature checks, which fail when
vineland.truss.lspcheck.FEATURES lists a feature the scaffold does not
demonstrate, so this test also keeps the scaffold in step with the demo
project.

The branch is cloned from the repository that holds this checkout, or from
VINELAND_SCAFFOLD_REPO when that is set. The test is skipped when git, make,
or uv is missing, when the repository has no ref/scaffold branch, as in a
single-branch clone, or when VINELAND_SKIP_SCAFFOLD is set, for a machine
that cannot install the scaffold dependencies.
"""

import os
import ast
import sys
import shutil
import subprocess
from pathlib import Path

import pytest

import vineland

BRANCH = 'ref/scaffold'

def _repository():
	"""
	Return the repository to clone the scaffold from, or None when it has no
	scaffold branch.
	"""
	repo = os.environ.get('VINELAND_SCAFFOLD_REPO')
	if repo is None:
		repo = str(Path(vineland.__file__).resolve().parents[1])
	result = subprocess.run(
		['git', '-C', repo, 'rev-parse', '--verify', '--quiet',
			f'refs/heads/{BRANCH}'],
		capture_output=True, text=True)
	return repo if result.returncode == 0 else None

def _feature_spec(path):
	"""
	Return the FEATURE_SPEC literal of a scaffold test without importing it.
	"""
	for node in ast.parse(path.read_text()).body:
		if (isinstance(node, ast.Assign)
				and getattr(node.targets[0], 'id', None) == 'FEATURE_SPEC'):
			return ast.literal_eval(node.value)
	raise ValueError(f'no FEATURE_SPEC in {path}')

def test_scaffold_clone_passes_its_tests(tmp_path):
	if os.environ.get('VINELAND_SKIP_SCAFFOLD'):
		pytest.skip('VINELAND_SKIP_SCAFFOLD is set')
	for tool in ('git', 'make', 'uv'):
		if shutil.which(tool) is None:
			pytest.skip(f'{tool} is not on the PATH')
	repo = _repository()
	if repo is None:
		pytest.skip(f'no {BRANCH} branch to clone')
	app = tmp_path / 'deep' / 'er' / 'app'
	subprocess.run(
		['git', 'clone', '--quiet', '--single-branch', '--branch', BRANCH,
			repo, str(app)],
		check=True, capture_output=True, text=True, timeout=120)
	rename = subprocess.run(
		[sys.executable, '-m', 'vineland', 'truss', 'rename-app',
			'lab_notes', '-p', str(app)],
		capture_output=True, text=True, timeout=60)
	assert rename.returncode == 0, rename.stderr
	assert (app / 'lab_notes' / 'settings.py').is_file()
	# the scaffold demonstrates every feature, so it skips none
	assert _feature_spec(app / 'lab_notes' / 'tests' / 'test_editor.py').get(
		'skip', {}) == {}
	checkout = Path(vineland.__file__).resolve().parents[1]
	assert os.path.relpath(checkout, app.resolve()) in \
		(app / 'pyproject.toml').read_text()
	# the install target asks before it creates the venv. an active venv
	#   from the caller is dropped so the output names only the clone
	env = {k: v for k, v in os.environ.items() if k != 'VIRTUAL_ENV'}
	install = subprocess.run(['make', 'install'], cwd=str(app), env=env,
		input='y\n', capture_output=True, text=True, timeout=600)
	assert install.returncode == 0, install.stdout + install.stderr
	result = subprocess.run(['make', 'test'], cwd=str(app), env=env,
		capture_output=True, text=True, timeout=600)
	assert result.returncode == 0, result.stdout + result.stderr

def _placeholder_tree(root):
	"""
	Write a small project that uses the placeholder in each of its forms,
	outside git, as an unpacked copy of the scaffold would be.
	"""
	(root / 'myapp' / 'tests').mkdir(parents=True)
	(root / '.myapp').mkdir()
	(root / '.venv').mkdir()
	(root / 'myapp' / 'settings.py').write_text(
		"APP_NAME = 'myapp'\nclass MyappConfig: pass\n# MYAPP_MAX_ROWS\n")
	(root / 'myapp' / 'tests' / 'test_x.py').write_text('import myapp\n')
	(root / '.myapp' / 'settings.yaml').write_text('!myapp_config\n')
	(root / 'myapp.sublime-project').write_text('{"myapp": 1}\n')
	(root / 'notes.txt').write_text('nothing to rename\n')
	(root / '.venv' / 'myapp.pth').write_text('myapp\n')

def test_rename_app_forms_and_paths(tmp_path):
	from vineland.truss.scaffold import rename_app
	root = tmp_path / 'proj'
	_placeholder_tree(root)
	listed = rename_app(root, 'lab_notes', dry_run=True)
	assert (root / 'myapp' / 'settings.py').is_file(), 'dry run moved files'
	changes = rename_app(root, 'lab_notes')
	assert changes == listed
	assert (root / 'lab_notes' / 'settings.py').read_text() == (
		"APP_NAME = 'lab_notes'\nclass LabNotesConfig: pass\n"
		"# LAB_NOTES_MAX_ROWS\n")
	assert (root / 'lab_notes' / 'tests' / 'test_x.py').read_text() == \
		'import lab_notes\n'
	assert (root / '.lab_notes' / 'settings.yaml').read_text() == \
		'!lab_notes_config\n'
	assert (root / 'lab_notes.sublime-project').is_file()
	assert not (root / 'myapp').exists()
	# installed files are left for a new install to replace
	assert (root / '.venv' / 'myapp.pth').read_text() == 'myapp\n'
	moves = [d for kind, d in changes if kind == 'move']
	assert moves == ['.myapp -> .lab_notes', 'myapp -> lab_notes',
		'myapp.sublime-project -> lab_notes.sublime-project']

def test_rename_app_refusals(tmp_path):
	import pytest
	from vineland.truss.scaffold import rename_app
	root = tmp_path / 'proj'
	_placeholder_tree(root)
	for bad in ('Lab', 'lab-notes', '1lab', 'class', 'vineland', 'myapp'):
		with pytest.raises(ValueError):
			rename_app(root, bad)
	(root / 'lab').mkdir()
	with pytest.raises(ValueError, match='already exists'):
		rename_app(root, 'lab')
	assert (root / 'myapp' / 'settings.py').is_file()
	empty = tmp_path / 'empty'
	empty.mkdir()
	with pytest.raises(ValueError, match='no path'):
		rename_app(empty, 'lab')

_PYPROJECT = """\
[tool.uv.sources]
vineland = { path = "../vineland", editable = true }

[tool.pyright]
extraPaths = ["../vineland"]

[tool.mypy]
mypy_path = "$MYPY_CONFIG_FILE_DIR/../vineland"
"""

def test_link_vineland_writes_three_paths(tmp_path):
	import pytest
	from vineland.truss.scaffold import link_vineland
	checkout = tmp_path / 'src' / 'vineland'
	checkout.mkdir(parents=True)
	(checkout / 'pyproject.toml').write_text('')
	app = tmp_path / 'a' / 'b' / 'app'
	app.mkdir(parents=True)
	(app / 'pyproject.toml').write_text(_PYPROJECT)
	listed = link_vineland(app, checkout, dry_run=True)
	assert (app / 'pyproject.toml').read_text() == _PYPROJECT
	assert link_vineland(app, checkout) == listed
	rel = '../../../src/vineland'
	assert [new for _, _, new in listed] == [rel] * 3
	assert (app / 'pyproject.toml').read_text() == _PYPROJECT.replace(
		'../vineland', rel)
	link_vineland(app, checkout, absolute=True)
	assert (app / 'pyproject.toml').read_text().count(
		str(checkout.resolve())) == 3
	# the running vineland is used without a path, from its checkout
	running = link_vineland(app, dry_run=True)
	assert (Path(running[0][2]) if Path(running[0][2]).is_absolute()
		else (app / running[0][2]).resolve()) == \
		Path(vineland.__file__).resolve().parents[1]
	with pytest.raises(ValueError, match='no pyproject.toml'):
		link_vineland(app, tmp_path)
	(app / 'pyproject.toml').write_text(_PYPROJECT.replace(
		'extraPaths', 'otherPaths'))
	with pytest.raises(ValueError, match='pyright extraPaths'):
		link_vineland(app, checkout)
