#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Load a truss base from a schema target. A target is a path to a schema.py or
an import string of the form package.module.Base. This lives apart from the
language server so that the editor writer and the registry can resolve
targets without importing pygls.
"""

import importlib
from pathlib import Path
from vineland import import_remote
from vineland.utils import module_name_for_path

def get_truss_target(target):
	"""
	Load a DelcarativeBase module for a truss from a path or import statement.
	"""
	if isinstance(target,str) and target.endswith('.py'):
		target = Path(target).expanduser().absolute()
	if isinstance(target,Path):
		if target.exists():
			module = import_remote(
				name=module_name_for_path(target),path=str(target))
			return module.Base
		else:
			raise Exception(f'path {target} does not exist')
	elif isinstance(target,str):
		# an import string such as 'package.models.Base' names a module and an
		#   attribute in that module
		module_name, _, attr = target.rpartition('.')
		if not module_name:
			raise ValueError(
				f'target {target!r} must be a path to a .py file or an import '
				f'string of the form package.module.Base')
		try:
			module = importlib.import_module(module_name)
		except ImportError as exc:
			raise ImportError(
				f'cannot import {module_name!r} for target {target!r}: '
				f'{exc}') from exc
		try:
			return getattr(module,attr)
		except AttributeError:
			raise ImportError(
				f'module {module_name!r} has no attribute {attr!r} for '
				f'target {target!r}') from None
	else:
		raise TypeError(f'cannot understand target type: {target!r}')
