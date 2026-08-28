#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import re
import json
import subprocess
import click
import logging
from pathlib import Path
from typing import Any

from vineland.interact import debugger_click
from vineland.cli import cli_parent
from vineland.truss.lsp import lsp_start
from vineland.truss.lsp import lsp_validate
from vineland.truss.lsp import lsp_demo
from vineland.truss.lsp import make_sandbox
from vineland.truss.config import truss_finder
from vineland.truss.config import truss_store_init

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
	Create a self-contained demo of the truss LSP for Sublime Text.
	"""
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
@debugger_click
def init_cli(path,*,name):
	"""
	Initialize a truss store via command line.
	"""
	return truss_store_init(path=path,name=name)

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
	Current demo of LSP features.
	"""
	path_dn = truss_finder(name=name,path=path)
	make_sandbox(path=path_dn)
