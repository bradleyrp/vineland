#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import re
import json
import subprocess
import click
import logging
from pathlib import Path
from typing import Any

from vineland.interact import debugger_click
from vineland.cli import cli_parent
from vineland.truss.config import truss_finder
from vineland.truss.config import truss_store_init

# the language server module imports pygls, which only the lsp extra
#   installs, so the commands that need it import it when they run and the
#   registry and editor commands work from a truss-only install

logger = logging.getLogger(__name__)

@cli_parent.group('truss')
@click.help_option('-h','--help')
@click.option('--debug','-D',is_flag=True,default=False)
@click.pass_context
def cli_group(ctx,debug):
	"""
	Parent command for the truss module.
	"""
	ctx.ensure_object(dict)
	ctx.obj['DEBUG'] = debug

@cli_group.command('test')
@click.option('--verbose','-v',is_flag=True,default=False)
def pytest_cli(verbose):
	"""
	Run truss tests. Requires the test extra, installed with
	pip install "vineland[test]".
	"""
	try:
		import pytest
	except ImportError:
		raise SystemExit(
			'pytest is not installed. install the test extra with '
			'pip install "vineland[test]"')
	# resolve the tests relative to this package so the command works from
	#   any working directory
	args = [str(Path(__file__).parent / 'tests')]
	if verbose:
		args.append('-v')
	raise SystemExit(pytest.main(args))

@cli_group.group('lsp')
@click.help_option('-h','--help')
@click.option('--debug','-D',is_flag=True,default=False)
@click.pass_context
def cli(ctx,debug):
	"""
	Language server protocol (LSP) features.
	"""
	ctx.ensure_object(dict)
	ctx.obj['DEBUG'] = debug

@cli.command('start')
@click.option('--target','-t','target_ask',type=str,required=True)
@click.option('--extra','-e','extras',type=str,multiple=True)
@click.option('--debug','-D','debug_mode',is_flag=True,default=False)
@click.option('--schema-keys/--no-schema-keys','report_schema_keys',
	default=True,
	help='Report missing-key and invalid-key diagnostics. Disable with '
		'--no-schema-keys when an LSP-yaml peer already reports them, for '
		'example the Sublime setup, to avoid duplicate diagnostics.')
def start_cli(*,target_ask,extras,report_schema_keys,debug_mode=False):
	"""
	Start the language server over stdio. Use "vv truss lsp validate" to
	check a single file from the command line.
	"""
	from vineland.truss.lsp import lsp_start
	return lsp_start(
		target_ask=target_ask,
		extras=extras,
		report_schema_keys=report_schema_keys,
		debug_mode=debug_mode,)

@cli.command('validate')
@click.option('--target','-t','target',type=str,required=True,
	help='Path to schema.py or import string for the Base class.')
@click.option('--file','-f','filename',type=str,required=True,
	help='Path to the YAML file to validate.')
@click.option('--debug','-D','debug_mode',is_flag=True,default=False)
def validate_cli(*,target,filename,debug_mode):
	"""
	Validate a YAML file against a truss schema from the command line.
	"""
	from vineland.truss.lsp import lsp_validate
	return lsp_validate(
		target=target,
		filename=filename,
		debug_mode=debug_mode)

@cli.command('demo')
@click.option('--path','-p',
	type=click.Path(path_type=Path),
	required=False, default=None,
	help='Directory for the demo. Uses a temp directory if omitted.')
def demo_cli(*,path):
	"""
	Create a self-contained demo project for the truss language server and
	layered settings, with editor files for Sublime Text, Helix, and Neovim.
	"""
	from vineland.truss.lsp import lsp_demo
	return lsp_demo(path=path)

@cli.command('monitor')
@debugger_click
def lspmon_cli() -> None:
	"""
	Monitor websockets on a port and format the JSON from Sublime LSP.
	"""
	proc: Any = subprocess.Popen(
		'websocat --jsonrpc ws://localhost:9981'.split(),
		stdout=subprocess.PIPE,
		stderr=subprocess.PIPE,
		text=True)
	for line in proc.stdout:
		line = line.strip()
		try:
			parsed = json.loads(line)
			params = parsed.get('params',None)
			if params and isinstance(params,str):
				header = r'^INFO:pygls\.protocol\.json_rpc\:Sending data\: '
				match = re.match(header+'(.*?)$',params)
				if match:
					try:
						text = match.group(1)
						# text = re.sub('\"',"\'",text)
						parsed['params'] = json.loads(text)
					except Exception:
						pass
				else:
					try:
						parsed['params'] = json.loads(params)
					except Exception:
						pass
			# only watch our custom-lsp server
			if not re.match('^custom-lsp',parsed.get('server','')):
				continue
			print(json.dumps(parsed,indent=4))
		except json.JSONDecodeError:
			print(f"status: invalid json: {line}")

@cli.command('init')
@click.help_option('-h','--help')
@click.option('-p','--path',
	type=click.Path(exists=False, path_type=Path),
	required=True)
@click.option('-n','--name', default=None, type=str)
@click.option('-t','--target','targets', multiple=True,
	help='Schema target, a schema.py path or an import string such as '
		'package.models.Base. Repeat for extra targets; the first is the '
		'primary.')
@click.option('-f','--files', multiple=True,
	help='Glob for the YAML files the targets validate, relative to the '
		'store. Repeatable. Every YAML file when omitted.')
@click.option('-e','--editor','editors', multiple=True,
	type=click.Choice(['sublime','helix','nvim']),
	help='Editor configuration to write. Repeatable. All when omitted.')
@click.option('--sublime-update', default=None, type=str,
	help='An existing sublime project to update in place instead of '
		'writing a new one.')
@click.option('--local', is_flag=True, default=False,
	help='Write the registry to <path>/.vineland/settings.yaml so it can be '
		'committed with the project, instead of the global registry.')
@debugger_click
def init_cli(path,*,name,targets,files,editors,sublime_update,local):
	"""
	Register a truss store. Records the directory, its schema targets, and
	how its editor configuration is written, then "vv truss editor" writes
	the files.
	"""
	if name is None:
		name = Path(path).expanduser().resolve().name
	return truss_store_init(path=path,name=name,targets=targets,
		files=files or None,editors=editors or None,
		sublime_update=sublime_update,local=local)

@cli.command('sandbox')
@click.option('--path','-p',
	type=click.Path(exists=True,dir_okay=True),
	required=False)
@click.option('--name','-n',
	type=str,
	required=False)
@debugger_click
def sandbox_cli(*,path,name) -> None:
	"""
	Regenerate the editor configuration of a single-schema sandbox whose
	schema.py sits in its directory. The directory is the path, or the
	working directory when omitted, and needs no registration. A name looks
	the directory up in the store registry instead. Use "vv truss editor"
	for a registered store with several targets.
	"""
	from vineland.truss.lsp import make_sandbox
	if name is not None:
		store = truss_finder(name=name,local_root=path or os.getcwd())
		root = Path(store._truss_root)
	else:
		root = Path(path or os.getcwd()).expanduser().resolve()
	if not (root / 'schema.py').is_file():
		hint = ''
		if (root / '.vineland' / 'settings.yaml').is_file():
			hint = f'; {root} has a local registry, use "vv truss editor"'
		raise click.UsageError(f'no schema.py in {root}{hint}')
	make_sandbox(path=str(root))

@cli_group.command('nvim')
@click.help_option('-h','--help')
@click.argument('files', nargs=-1, type=click.Path(path_type=Path))
@click.option('--dry-run','-n', is_flag=True, default=False,
	help='Print the nvim command instead of running it.')
def nvim_cli(*,files,dry_run) -> None:
	"""
	Open YAML files in Neovim with the truss language server. Uses the
	nvim-lsp.lua of the nearest project at or above the first file, or the
	working directory when no file is given, as written by "vv truss editor"
	or "vv truss lsp sandbox".
	"""
	import shlex
	import shutil
	from vineland.truss.editor import nvim_command
	try:
		cmd = nvim_command(files)
	except ValueError as exc:
		raise click.UsageError(str(exc)) from None
	if dry_run:
		click.echo(shlex.join(cmd))
		return
	nvim = shutil.which('nvim')
	if nvim is None:
		raise click.ClickException('nvim is not on the PATH')
	# replace this process so nvim owns the terminal
	os.execv(nvim, cmd)

_LINK_OPTIONS = [
	click.option('--vineland','vineland_path',
		type=click.Path(exists=True,file_okay=False,path_type=Path),
		default=None,
		help='The vineland checkout to link. The checkout of the running vv '
			'when omitted.'),
	click.option('--absolute', is_flag=True, default=False,
		help='Write an absolute path instead of one relative to the '
			'project.'),
]

def _link_options(func):
	for option in reversed(_LINK_OPTIONS):
		func = option(func)
	return func

def _echo_link(changes, verb):
	for name, old, new in changes:
		click.echo(f'status: {verb} link {name}: {old} -> {new}')

@cli_group.command('rename-app')
@click.help_option('-h','--help')
@click.argument('new_name')
@click.option('--path','-p',
	type=click.Path(exists=True,file_okay=False,path_type=Path),
	default='.',
	help='Project directory. The working directory when omitted.')
@click.option('--old','old_name', default='myapp', show_default=True,
	help='The name to replace.')
@click.option('--no-link', is_flag=True, default=False,
	help='Leave the vineland paths in pyproject.toml unchanged.')
@_link_options
@click.option('--dry-run','-n', is_flag=True, default=False,
	help='List the changes without making them.')
def rename_app_cli(*,new_name,path,old_name,no_link,vineland_path,absolute,
		dry_run) -> None:
	"""
	Rename a project cloned from the ref/scaffold branch and link it to a
	vineland checkout. Replaces the placeholder in its lower case,
	capitalized, and upper case forms, such as myapp, MyappConfig, and
	MYAPP_, in file contents and paths. In a git checkout only tracked files
	and untracked files that git does not ignore are edited. Then writes the
	path to vineland into pyproject.toml as "vv truss link-vineland" does,
	unless --no-link is given.
	"""
	from vineland.truss.scaffold import rename_app, link_vineland
	verb = 'would' if dry_run else 'did'
	try:
		linked = [] if no_link else link_vineland(path, vineland_path,
			absolute=absolute, dry_run=True)
		changes = rename_app(path, new_name, old=old_name, dry_run=dry_run)
		if linked and not dry_run:
			linked = link_vineland(path, vineland_path, absolute=absolute)
	except ValueError as exc:
		raise click.UsageError(str(exc)) from None
	for kind, detail in changes:
		click.echo(f'status: {verb} {kind} {detail}')
	_echo_link(linked, verb)
	if dry_run:
		return
	# an existing venv holds the package under its old name, so it is rebuilt
	#   rather than updated
	if (Path(path) / '.venv').exists():
		click.echo('status: the venv and editor files still use the old '
			'names. rebuild them with:')
		click.echo('  rm -rf .venv && make install && make editor')
	else:
		click.echo('status: install the renamed project with: make install')

@cli_group.command('link-vineland')
@click.help_option('-h','--help')
@click.option('--path','-p',
	type=click.Path(exists=True,file_okay=False,path_type=Path),
	default='.',
	help='Project directory. The working directory when omitted.')
@_link_options
@click.option('--dry-run','-n', is_flag=True, default=False,
	help='List the changes without making them.')
def link_vineland_cli(*,path,vineland_path,absolute,dry_run) -> None:
	"""
	Point a project cloned from the ref/scaffold branch at a vineland
	checkout. Writes the path into the uv source that installs vineland as
	an editable package and into the pyright and mypy settings that let the
	type checkers read it, relative to the project unless --absolute is
	given. Run "make install" afterwards to install from the new path.
	"""
	from vineland.truss.scaffold import link_vineland
	try:
		changes = link_vineland(path, vineland_path, absolute=absolute,
			dry_run=dry_run)
	except ValueError as exc:
		raise click.UsageError(str(exc)) from None
	_echo_link(changes, 'would' if dry_run else 'did')
	if not dry_run:
		click.echo('status: install from the new path with: make install')

@cli_group.command('editor')
@click.help_option('-h','--help')
@click.option('--path','-p',
	type=click.Path(exists=True,file_okay=False),
	required=False,
	help='Store directory. The working directory when omitted.')
@click.option('--name','-n',
	type=str,
	required=False,
	help='Store name in the registry, as an alternative to the path.')
@debugger_click
def editor_cli(*,path,name) -> None:
	"""
	Write the editor configuration for a registered store: JSON Schemas for
	LSP-yaml, a Sublime Text project, a Helix config, a Neovim init, and a
	makefile. The store is read from <path>/.vineland/settings.yaml when that
	exists, otherwise from ~/.config/vineland/settings.yaml.
	"""
	from vineland.truss.editor import spec_from_store
	from vineland.truss.editor import write_editor_configs
	local_root = path or os.getcwd()
	if name is None and path is None:
		path = local_root
	store = truss_finder(name=name,path=path,local_root=local_root)
	written = write_editor_configs(spec_from_store(store))
	for label, fn in written.items():
		click.echo(f'status: wrote {fn}')
