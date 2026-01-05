#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import logging
import click
from typing import Any
from vineland import debugger_click
from vineland import interact

logging.basicConfig()
logger = logging.getLogger(__name__)

def cli_hook():
	"""
	Expose the CLI to __main__ and/or console_scripts.
	"""
	cli_parent(obj={})

LOG_LEVELS = {
	'CRITICAL': logging.CRITICAL,
	'ERROR': logging.ERROR,
	'WARNING': logging.WARNING,
	'INFO': logging.INFO,
	'DEBUG': logging.DEBUG,}

@click.group('vv')
@click.help_option('-h','--help')
@click.option(
	'--debug','-D',
	is_flag=True,
	default=False,
	help='Enable automatic debugging at the site of unhandled exceptions.')
@click.option(
	'--log-level',
	type=click.Choice(
		LOG_LEVELS.keys(),
		case_sensitive=False),
	default='warning',
	help='Set the global logging level',
	show_default=True,)
@click.pass_context
def cli_parent(ctx: Any,debug: bool, log_level: str) -> Any:
	"""
	Vineland router. Sends commands to subcommands.
	"""
	ctx.ensure_object(dict)
	# pass the debug flag through
	ctx.obj['DEBUG'] = debug
	# set global log levels here
	numeric_log_level = getattr(logging, log_level.upper(), logging.WARNING)
	logging.getLogger().setLevel(numeric_log_level)
	ctx.obj['LOG_LEVEL'] = numeric_log_level

@cli_parent.command('interact')
@click.argument('script',required=False,default='dev.py')
@click.help_option('-h','--help')
@debugger_click
def interact_cli(script: str = 'dev.py') -> None:
	"""
	This is an example subcommand.
	"""
	interact(script=script)

# note that the precise order of the imports matters here. we must wait to
#   define cli_parent above or you get a circular import
from vineland.truss import cli as truss_cli  # noqa: E402, F401
