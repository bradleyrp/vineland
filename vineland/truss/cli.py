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
from vineland.interact import debugger_click_auto
from vineland.cli import cli_parent
from vineland.truss.lsp import lsp_start
from vineland.truss.lsp import lsp_test
from vineland.truss.lsp import make_sandbox
from vineland.truss.config import truss_finder
from vineland.truss.config import truss_store_init

logging.basicConfig()
logger = logging.getLogger(__name__)

@cli_parent.group('truss')
@click.help_option('-h','--help')
@click.option('--debug','-D',is_flag=True,default=False)
@click.pass_context
def cli_group(ctx,debug,statefile=None):
	"""
	Parent command for the truss module.
	"""
	ctx.ensure_object(dict)
	ctx.obj['DEBUG'] = debug


@cli_group.group('lsp')
@click.help_option('-h','--help')
@click.option('--debug','-D',is_flag=True,default=False)
@click.pass_context
def cli(ctx,debug,statefile=None):
	"""
	Language server protocol (LSP) features.
	"""
	ctx.ensure_object(dict)
	ctx.obj['DEBUG'] = debug

@cli.command('start')
@click.option('--target','-t','target_ask',type=str,required=True)
@click.option('--file','-f','filename',type=str,default=None)
@click.option('--debug','-D','debug_mode',is_flag=True,default=False)
def start_cli(*,target_ask,filename,debug_mode=False):
	"""
	Entrypoint for starting an LSP instance.
	"""
	return lsp_start(
		target_ask=target_ask,
		filename=filename,
		debug_mode=debug_mode,)

@cli.command('test')
@click.option('--target','-t','target_ask',type=str,required=False,default=None)
@click.option('--file','-f','target_fn',type=str,required=False,default=None)
@click.option('--debug','-D','debug_mode',is_flag=True,default=False)
def test_cli(*,target_ask,target_fn,debug_mode):
	"""
	Test our LSP protocol on the sandbox.
	"""
	return lsp_test(
		target_ask=target_ask,
		target_fn=target_fn,
		debug_mode=debug_mode)

@cli.command('monitor')
@click.pass_context
@debugger_click_auto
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
	type=click.Path(exists=False, path_type=Path))
@click.option('-c','--conf',default=None,
	type=click.Path(exists=False, path_type=Path))
@click.option('-n','--name', default=None, type=str)
@click.pass_context
@debugger_click_auto
def init_cli(path,*,conf,name,use_lock=False):
	"""
	Initialize a truss store via command line.
	"""
	return truss_store_init(path=path,name=name,conf=conf,use_lock=use_lock)

@cli.command('sandbox')
@click.option('--path','-p',
	type=click.Path(exists=True,dir_okay=True),
	required=False)
@click.option('--name','-n',
	type=str,
	required=False)
@click.pass_context
@debugger_click_auto
def sandbox_cli(*,path,name) -> None:
	"""
	Current demo of LSP features.
	"""
	path_dn = truss_finder(name=name,path=path)
	make_sandbox(path=path_dn)
