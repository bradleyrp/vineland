#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import re
import os
import sys
import ast
import code
import click
import inspect
import readline
import rlcompleter
from warnings import deprecated  # pyright: ignore[reportAttributeAccessIssue]
from ast import AST
from types import TracebackType
from typing import Callable, Any, Generator
import logging

logger = logging.getLogger(__name__)

def interact(*,
	script: str | None = None,
	fetch: Callable | None = None,
	do_reexec: bool = True,
	**kwargs: dict) -> None | dict:
	"""
	Supervised execution of a code that deposits the user in an interactive
	session at the end otherwise starts an interactive debugger on exception.
	"""
	fetch_f: Callable
	script_s: str | None = None
	if fetch is None and script is None:
		raise Exception(
			'interact requires a script (filename) or a function to fetch a '
			'the code using the script as an argument')
	elif fetch is not None and script is None:
		script_s = '<script>'
		fetch_f = fetch
	elif script is not None and fetch is None:
		script_s = script
		def fetch_f_(script_s: str) -> str:
			return fetch_script(script_s)
		fetch_f = fetch_f_
	else:
		raise Exception('incompatible fetch, script: '
			f'fetch = {fetch}, script = {script}')
	do_test = kwargs.pop('do_test',False)
	if kwargs:
		raise Exception(f'unprocessed kwargs: {kwargs}')
	# attach the interactive debugger to exceptions
	sys.excepthook = debugger_interactive
	# augment locals before execution
	# create a namespace that passes by reference to the Completer and eval
	file_out = os.path.join(os.getcwd(),script_s)
	ns = {
		'__name__':'__main__',
		'__file__':file_out}
	attach_autocomplete(namespace=ns)
	# attach tools for reexecution
	text: str
	if do_reexec:
		# save preloaded modules
		from sys import modules
		preloaded_mods = set([i for i in modules.values()])
		executor: ReExec = interactive_tools_attach(
			namespace=ns,
			fetch=fetch_f,
			script=script_s,
			preloaded_mods=preloaded_mods)
		# the text is already collected by our ReExec instance
		text = executor.text
	else:
		# collect the text directly
		text = fetch_f(script_s)
	# execute the code
	eval(compile(source=text,filename=script_s,mode='exec'),ns,ns)
	if do_test:
		return ns
	# errors divert to debugger_attachable otherwise we go to interact
	code.interact(local=ns,banner='status: interactive session')
	return None

def fetch_script(script: str) -> str:
	"""
	Default script reader for ReExec.
	We make this modular so it could be replaced with another source of code
	for repeated or changed execution.
	"""
	with open(script,'r') as fp:
		return fp.read()

def debugger_interactive(
	typ: Any,
	value: Any,
	tb: TracebackType | None) -> None:
	"""
	Interactive debugger attachable to `sys.__excepthook__` which starts an
	interactive session.
	"""
	# via https://stackoverflow.com/a/242531
	# via https://stackoverflow.com/a/242514
	# if we are in interactive mode or lack a tty device, call the default hook
	if hasattr(sys, 'ps1') or not sys.stderr.isatty():
		sys.__excepthook__(typ, value, tb)
	else:
		import traceback  # noqa: E401
		# print the exception
		traceback.print_exception(typ, value, tb, colorize=True)  # pyright: ignore[reportCallIssue] # noqa: E501
		# we call an interact session equivalent to pdb.post_mortem(tb) followed
		#   by an interact command
		def last_frame(tb: TracebackType | None = tb) -> TracebackType | None:
			if tb is not None:
				return last_frame(tb.tb_next) if tb.tb_next else tb
			else:
				raise Exception('traceback is None')
		frame_last = last_frame()
		if frame_last is None:
			raise Exception('frame is None')
		else:
			frame = frame_last.tb_frame
			ns = dict(frame.f_globals)
			ns.update(frame.f_locals)
			attach_autocomplete(namespace=ns)
			code.interact(local=ns,banner="status: interactive debugging")
	return None

@deprecated('trace is obsolete. use pdb.set_trace instead')
def trace() -> None:
	"""
	Start an interactive session.
	Recent-vintage Python will give you autocomplete in `pdb.set_trace`, so this
	might be obsolete.
	"""
	frame = inspect.currentframe()
	if frame is not None:
		ns = dict(frame.f_globals)
		ns.update(frame.f_locals)
		attach_autocomplete(namespace=ns)
		code.interact(local=ns,banner='status: interactive session')
	else:
		raise Exception('missing frame')

def attach_autocomplete(*,namespace: dict) -> None:
	"""
	Enable the autocomplete feature in a `code.interact` session.
	"""
	# execute the code below
	readline.set_completer(rlcompleter.Completer(namespace).complete)
	# adding redundant completer for MacOS and linux, see comment elsewhere
	if 'libedit' in str(readline.__doc__):
		readline.parse_and_bind("bind ^I rl_complete")
	else:
		readline.parse_and_bind("tab: complete")

class CodeChunk:
	"""
	Reduce an `ast` node to a hashable object.
	"""
	def __init__(self,code: Any,index: int | None = None) -> None:
		self.i = index
		self.this: Any
		if isinstance(code,str):
			self.this = ast.parse(code)
		else:
			self.this = code
	@property
	def dump(self) -> Any:
		return ast.dump(self.this)
	def __eq__(self,other: Any) -> bool:
		# DEV the dump works well, but why are we not comparing hashes instead?
		return self.dump == other.dump
	def __hash__(self) -> int:
		type(hash(self.dump))
		return hash(self.dump)
	def __repr__(self) -> Any:
		return self.dump

class ReExec:
	"""
	Supervise interactive execution.

	This class provides "commands" inside the terminal to iteratively reexecute
	pieces of code without expensive loading operations. This function is
	part of a simple tool for streamlining development with minimal
	dependencies specifically on systems where it can be tedious to install
	lots of different tools.
	"""
	# "reimport" will reimport all modules
	# DEV if you use `reimport`, you must also use `go` in order
	#   to actually reuse the code. we are not sure why this happens,
	#   however, `reimport;go` with `pdb.set_trace` in the reimported
	#   modules works perfectly and is a major help during development
	# DEV document the critical note above and investigate the root cause
	# the "go" function runs the entire script again, however this can be
	#   very useful when using the `if 'variable' in globals():` method
	#   to avoid rerunning blocks of code in a script. the `redo` function
	#   is somewhat more tempermental because it attempts to identify novel
	#   code in your script using the abstract syntax trees
	# the "changes" function will compute changed parts of the script

	def __init__(self,*,
		fetch: Callable,
		script: str = '<script>',
		namespace: dict | None = None,
		preloaded_mods: Any = None) -> None:
		self.preloaded_mods = preloaded_mods
		self.namespace = {} if namespace is None else namespace
		self.text: str = ''
		self.script = script
		self.fetch = fetch
		self.get_text()
		# use log level INFO whenever doing reexecution
		logger.setLevel(logging.INFO)

	def get_text(self) -> None:
		self.text_before = self.text
		# we always collect new text by sending the script argument to fetch
		self.text = self.fetch(self.script)

	def get_changes(self,debug: bool = False) -> None:
		"""
		Compute and execute the diff between two pieces of code.
		"""
		diff_code(
			code_before=self.text_before,
			code_after=self.text,
			namespace=self.namespace)

	def command_changes(self) -> None:
		"""
		A function which reruns the changed parts of a script.
		Exported to an interactive script.
		"""
		self.get_text()
		self.get_changes()

	def command_go(self) -> None:
		"""
		Reexecute the script from the top.
		"""
		logger.info('rerunning the script')
		self.get_text()
		eval(compile(
			self.text,filename=self.script,mode='exec'),
			self.namespace,
			self.namespace,)

	def command_reimport(self) -> None:
		preloaded_names: list = []
		if self.preloaded_mods is not None:
			preloaded_names = [i.__name__ for i in self.preloaded_mods]
		# DEV hardcoded excludes due to numpy errors
		# numpy does not like to be reimported. when we use `reimport;go` inside
		#   of an interactive session, we see "ValueError: Only callable can be
		#   used as callback" coming from `numpy/core/_ufunc_config.py` whenever
		#   we try to look at numpy objects in the debugger. we prevent
		#   reimports here
		excludes = ['^numpy']
		import importlib
		mods_loaded = list(sys.modules.values())
		failures = []
		reloaded = []
		skips = []
		for module in mods_loaded:
			if module.__name__ in preloaded_names:
				skips.append(module.__name__)
				continue
			# DEV see above. temporarily removed
			if any(re.match(regex,module.__name__)
				for regex in excludes):
				continue
			try:
				importlib.reload(module)
				reloaded.append(module.__name__)
			except Exception:
				failures.append(module.__name__)
		if failures:
			logger.warning('failed to reload: '+', '.join(failures))
		return None

def diff_code(*,
	code_before: str,
	code_after: str,
	filename: str = '<script>',
	namespace: dict | None = None,
	debug: bool = False) -> dict:
	# pylint: disable=R0912, R0915 (for Pylint)
	"""
	Compute and execute the diff between two pieces of code.
	"""
	if namespace is None:
		namespace = {}
	tree_before = ast.parse(code_before)
	tree = ast.parse(code_after)

	# maintain a table of contents for review
	tree_review: dict = {}
	# basic syntax tree map using linenumbers to indentify nesting
	tree_syntax: dict = {}

	if ast.dump(tree) == ast.dump(tree_before):
		logger.info('no changes to the script')
		if debug:
			return dict(linenos=[])
		else:
			return {}

	def syntax_tree_review(*,node: Any,addr: list = []) -> Generator:
		"""
		Recurse the syntax tree to store a map of nested code.
		"""
		name = getattr(node,'name',node.__class__.__name__)
		addr_this = addr + [name]
		lineno_this = getattr(node,'lineno',-1)
		if lineno_this in tree_review:
			raise AssertionError(f'lineno collision on {lineno_this}')
		tree_review[lineno_this] = {
			'kind':node.__class__.__name__,
			'node':node}
		if hasattr(node,'body'):
			body = []
			tree_syntax[lineno_this] = []
			for item in node.body:
				lineno_child = getattr(item,'lineno',None)
				if lineno_child:
					tree_syntax[lineno_this].append(lineno_child)
				body.append(list(
					syntax_tree_review(node=item,addr=addr_this)))
			if not tree_syntax[lineno_this]:
				tree_syntax.pop(lineno_this)
			yield {name:{'lineno':lineno_this,'body':body}}
		else:
			yield {name:ast.dump(node),'lineno':node.lineno}

	logger.info('executing changes to %s' % filename)
	# identify changed nodes in the tree and execute
	# note that this feature reruns any changed child of script parent
	# DEV track line numbers and report to the user?
	tree_before_out,tree_out = [[CodeChunk(i,index=ii) for ii,i in
		enumerate(ast.iter_child_nodes(ast.parse(t)))]
		for t in [code_before,code_after]]
	intersect = set.intersection(set(tree_out),set(tree_before_out))
	novel = list(set.difference(set(tree_out),intersect))
	novel_linenos = set([i.this.lineno for i in novel])

	class CodeSurgery(ast.NodeTransformer):
		def visit(self, node: AST) -> AST:
			if (hasattr(node,'lineno') and
				node.lineno not in novel_linenos):  # pyright: ignore[reportAttributeAccessIssue]  # noqa: E501
				return ast.parse('last_lineno = %d' % node.lineno).body[0]  # pyright: ignore[reportAttributeAccessIssue]  # noqa: E501
			else:
				return ast.NodeTransformer.generic_visit(self,node)

	# perform the syntax tree review
	list(syntax_tree_review(node=ast.parse(code_after)))

	# filter the novel linenos for function definitions
	try:
		funcs_changed_lines = set([i for i in novel_linenos
			if tree_review[i].get('kind') == ast.FunctionDef.__name__])
	except Exception:
		raise Exception(dict(
			before=code_before,after=code_after,
			review=[(i,ast.dump(j['node'])) for i,j in tree_review.items()],
			rev2=tree_review,
			novel_linenos=novel_linenos))
	funcs_changed = [tree_review[lineno]['node'].name
		for lineno in funcs_changed_lines]
	if any(funcs_changed_lines):
		logger.warning('detected changes in functions but these may '
			'not be propagated to calls! changed functions: '
			', '.join(funcs_changed))

	# for all lines that define changed functions, mark all body nodes
	#   as also changed, so the function is updated. note that if you
	#   fail to do this, it appears that our code below will only rerun
	#   the function definition, leaving a function that does nothing
	#   and returns None. I find it interesting that changing a line
	#   *within* a function marks the line for the parent, the
	#   FunctionDef as changed. perhaps this follows from the fact that
	#   functions are first class objects in Python?
	# this code will also run the entire parent block for any changed
	#   code. as with the functions, our algorithm only identifies the
	#   parent block as changed whenever a body node is changed. this
	#   means that if you changed a line inside an "if" conditional, it
	#   would mark the "if" statement as changed. if it only runs that
	#   line, however, it would skip the body. hence a change in the
	#   body marks the parent as changed, and we insist that all body
	#   elements are reexecuted. this means that end-users who want to
	#   use this feature to build up a script incrementally should add
	#   new lines to global scope. perhaps this is not very useful? in
	#   any case it is a nice exercise
	for i in list(novel_linenos):
		if i in tree_syntax:
			for j in tree_syntax[i]:
				novel_linenos.add(j)

	# we have to cast the module back to str or we have a problem in which
	#   compile expects source to be one of several types:
	#     str | ReadableBuffer | Module | Expression | Interactive
	#   however we cannot cast the node from fix_missing_locations into any of
	#   these types without further problems. thankfully unparse takes us back
	#   to a str
	code_ready = ast.unparse(ast.fix_missing_locations(
		CodeSurgery().visit(ast.parse(code_after))))
	# run the remainder
	out = namespace
	if debug:
		return dict(linenos=novel_linenos,code=code_ready)
	logger.info(f'detected changes on lines: {list(novel_linenos)}')
	# recall that we originalled used eval this way for compatibility
	#   with Python <2.7.15 however there may be other differences
	# note that you cannot use an interactive debugger to drop into an Exception
	#   on this line because we are using eval below and you end up in the
	#   target for the interactive function. use set_trace insead
	compiled = compile(source=code_ready,filename='<ast>',mode='exec')
	eval(compiled,out,out)
	return out

class InteractiveCommand:
	"""
	Run functions from the repr hence without parentheses.
	Useful for reexecution commands.
	"""
	def __init__(self,
		func: Callable,
		prelim: Any = None,
		namespace: dict | None = None) -> None:
		self.namespace = {} if not namespace else namespace
		self.func = func
		self.prelim = prelim
	def __repr__(self) -> str:
		# briefly considered doing this with @property but this works fine
		# currently the prelim feature is deprecated by a subclassed ReExec
		#   but we retain it here as an option
		if self.prelim:
			# DEV exec to eval for python <2.7.15. see note above
			eval(
				compile(self.prelim,'<string>',mode='exec'),
				self.namespace,
				self.namespace)
		self.func()
		# return empty string but we always get a newline
		# use ANSI escape codes to suppress newlines
		return "\033[A"

def interactive_tools_attach(*,
	script: str,
	namespace: dict,
	fetch: Callable,
	preloaded_mods: Any,
	do_prelim: Any = None) -> ReExec:
	"""
	Attach interactive tools into a namespace for delivery into an interact
	session.
	"""
	executor = ReExec(
		script=script,
		fetch=fetch,
		namespace=namespace,
		preloaded_mods=preloaded_mods)
	cmd_go = InteractiveCommand(
		func=executor.command_go,
		# code to run before reexecuting a script from the top with do
		prelim=do_prelim)
	cmd_changes = InteractiveCommand(
		func=executor.command_changes,)
	cmd_reimport = InteractiveCommand(
		func=executor.command_reimport,)
	namespace.update({
		'go':cmd_go,
		'changes':cmd_changes,
		'reimport':cmd_reimport})
	return executor

def debugger_click(func: Callable, with_ctx: bool = False,
	debug_default: bool = False) -> Callable:
	"""
	Decorator which sends the user to an interactive session whenever an
	exception is encountered as long as the click context which is sent as the
	first argument includes a DEBUG boolean.

	Make sure to decorate with `@click.pass_context` beforehand.
	"""
	# DEV could we eliminate the need to pass the context? as it stands, we
	#   must always remember to pass the context before using this decorator,
	#   and this is hard to remember
	# DEV if you use decorate_redirect and a custom name for args then this
	#   fails because it sends the renamed args to kwargs thanks to the
	#   definition of the wrapper below. recall we removed a bunch of code that
	#   tried to change the signature in a past version of ortho
	def wrapper(ctx: Any,*args: Any,**kwargs: Any) -> Callable:
		"""
		Wrap a CLI function with the debugger so that a flag can trigger
		in-place interactive debugging.
		"""
		# catch log level
		if ctx.obj.get('LOGLEVEL',None) is not None:
			level = ctx.obj.get('LOGLEVEL',None)
			if isinstance(level,str):
				level = level.upper()
		# we mollify pyright by defining this as a callable instead of None
		result = func
		# run the function and pass the context if necessary
		try:
			if with_ctx:
				result = func(ctx,*args,**kwargs)
			else:
				result = func(*args,**kwargs)
		# option to use the debugger
		# note that we could just as easily set sys.__excepthook__ to the
		#   debugger_interactive function, but we want to control things with
		#   a CLI flag instead
		except Exception:
			if ctx.obj.get('DEBUG',None) or debug_default:
				typ, value, tb = sys.exc_info()
				debugger_interactive(typ, value, tb)
			else:
				raise
		return result
	wrapper.__name__ = func.__name__
	wrapper.__doc__ = func.__doc__
	return click.pass_context(wrapper)

def debugger_click_auto(func: Callable, with_ctx: bool = False) -> Callable:
	"""
	Alternate decorator that always debugs on Exception.
	"""
	return debugger_click(func=func,with_ctx=with_ctx,debug_default=True)

def debugger_make_parent(name):
	@click.help_option('-h','--help')
	@click.option('--debug','-D',is_flag=True,default=False)
	@click.option('--loglevel','-L',default=None)
	@click.pass_context
	def cli_parent(ctx,debug,loglevel):
		"""
		Vineland router. Sends commands to subcommands.
		"""
		# via https://click.palletsprojects.com/en/8.0.x/commands/#nested-handling-and-contexts  # noqa
		ctx.ensure_object(dict)
		# pass the debug flag through
		ctx.obj['DEBUG'] = debug
		ctx.obj['LOGLEVEL'] = loglevel
	cli_parent = click.group(name)(cli_parent)
	return cli_parent
