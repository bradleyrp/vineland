#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: layered application settings.

Defines a settings table for an application named "demo" and resolves it
from four layers, from low to high precedence: hardcoded defaults, the file
.demo/settings.yaml under the project root, DEMO_* environment variables,
and command line values. The project-local .demo/ directory replaces the
global ~/.config/demo/ when it exists, so a project carries its own settings
during development without touching the home directory.

Run: python -m vineland.truss.examples.mwe_settings
"""

from typing import Annotated
from vineland.truss.schema import TrussBase, Desc

### SCHEMA

APP_NAME = 'demo'

class Base(TrussBase):
	pass

class DemoConfig(Base):
	"""
	Settings for the demo application. Every field is optional so that each
	layer may supply any subset of them.
	"""
	__tablename__ = 'demo_config'
	workspace: Annotated[str | None,
		Desc('directory of data products, relative to the project root')] = None
	author: Annotated[str | None,
		Desc('name recorded on new entries')] = None
	max_rows: Annotated[int | None,
		Desc('rows shown by list commands')] = None
	verbose: Annotated[bool | None,
		Desc('print each layer while resolving')] = None

# the lowest layer, used when no other layer supplies a field
DEFAULTS = {'workspace': 'data', 'max_rows': 20, 'verbose': False}

### EXAMPLE DATA

yaml_text = """\
!demo_config
workspace: data
author: Ada
max_rows: 50
"""

### MAIN

if __name__ == '__main__':

	from vineland.truss.examples import parse_sandbox_arg, make_example_sandbox
	sandbox_path = parse_sandbox_arg()
	if sandbox_path:
		make_example_sandbox(__file__, yaml_text, sandbox_path)
		raise SystemExit(0)

	import os
	import tempfile
	from pathlib import Path
	from vineland.truss.settings import (
		resolve_settings, config_dir, get_config_path)

	def show(label, inst):
		fields = ('workspace', 'author', 'max_rows', 'verbose')
		values = ', '.join(f'{k}={getattr(inst, k)!r}' for k in fields)
		print(f'{label}: {values}')

	with tempfile.TemporaryDirectory() as root:
		# the global home is redirected so the demo never reads or writes
		#   the real ~/.config/demo
		os.environ['HOME'] = str(Path(root) / 'home')
		os.environ.pop('DEMO_AUTHOR', None)
		project = Path(root) / 'project'
		project.mkdir()

		print('status: no local directory, so the global one applies')
		print(f'  {config_dir(APP_NAME, local_root=project)}')
		show('defaults only', resolve_settings(
			APP_NAME, Base, DemoConfig, defaults=DEFAULTS,
			local_root=project))

		# the local directory must exist before it takes effect
		(project / f'.{APP_NAME}').mkdir()
		get_config_path(APP_NAME, local_root=project).write_text(yaml_text)
		print('\nstatus: the local directory now exists and replaces it')
		print(f'  {config_dir(APP_NAME, local_root=project)}')
		show('defaults + file', resolve_settings(
			APP_NAME, Base, DemoConfig, defaults=DEFAULTS,
			local_root=project))

		os.environ['DEMO_AUTHOR'] = 'Grace'
		show('+ DEMO_AUTHOR=Grace', resolve_settings(
			APP_NAME, Base, DemoConfig, defaults=DEFAULTS,
			local_root=project))

		# a None value from an unset command line option is skipped
		show('+ cli max_rows=5', resolve_settings(
			APP_NAME, Base, DemoConfig, defaults=DEFAULTS,
			cli={'max_rows': 5, 'verbose': None}, local_root=project))
		os.environ.pop('DEMO_AUTHOR')
