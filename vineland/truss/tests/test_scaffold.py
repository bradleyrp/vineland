#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Clone the ref/scaffold application and run its tests against this vineland.

The scaffold installs vineland as an editable package from ../vineland, so
the clone goes next to a link to this checkout and its tests run against
the working tree, not a release. Its tests include the editor feature
checks, which fail when vineland.truss.lspcheck.FEATURES lists a feature
the scaffold does not demonstrate, so this test also keeps the scaffold in
step with the demo project.

The branch is cloned from the repository that holds this checkout, or from
VINELAND_SCAFFOLD_REPO when that is set. The test is skipped when git, make,
or uv is missing, when the repository has no ref/scaffold branch, as in a
single-branch clone, or when VINELAND_SKIP_SCAFFOLD is set, for a machine
that cannot install the scaffold dependencies.
"""

import os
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

def test_scaffold_clone_passes_its_tests(tmp_path):
	if os.environ.get('VINELAND_SKIP_SCAFFOLD'):
		pytest.skip('VINELAND_SKIP_SCAFFOLD is set')
	for tool in ('git', 'make', 'uv'):
		if shutil.which(tool) is None:
			pytest.skip(f'{tool} is not on the PATH')
	repo = _repository()
	if repo is None:
		pytest.skip(f'no {BRANCH} branch to clone')
	checkout = Path(vineland.__file__).resolve().parents[1]
	(tmp_path / 'vineland').symlink_to(checkout)
	app = tmp_path / 'app'
	subprocess.run(
		['git', 'clone', '--quiet', '--single-branch', '--branch', BRANCH,
			repo, str(app)],
		check=True, capture_output=True, text=True, timeout=120)
	# the install target asks before it creates the venv. an active venv
	#   from the caller is dropped so the output names only the clone
	env = {k: v for k, v in os.environ.items() if k != 'VIRTUAL_ENV'}
	install = subprocess.run(['make', 'install'], cwd=str(app), env=env,
		input='y\n', capture_output=True, text=True, timeout=600)
	assert install.returncode == 0, install.stdout + install.stderr
	result = subprocess.run(['make', 'test'], cwd=str(app), env=env,
		capture_output=True, text=True, timeout=600)
	assert result.returncode == 0, result.stdout + result.stderr
