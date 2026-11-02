#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Vineland is a small toolkit for research software. The lightweight helpers
(interact, utils, system) load with the package. The truss data layer and the
file lock in datastore load on first use through the module __getattr__ below,
so importing vineland for debugger_click or basher does not import SQLAlchemy,
pygls, or oslo.concurrency. The names are still listed in __all__ and typed via
TYPE_CHECKING so editors and type checkers resolve them.
"""

import importlib
import logging
from typing import TYPE_CHECKING

# the version is written by setuptools_scm at install time from the nearest
#   git tag. a checkout that was never installed has no _version module
try:
	from ._version import __version__
except ImportError:
	__version__ = '0.0.0+unknown'

# features: interactive
from .interact import interact
from .interact import debugger_click

# features: utils
from .utils import catalog
from .utils import delve
from .utils import delvetry
from .utils import delveset
from .utils import classprop
from .utils import import_remote
from .utils import yaml_str
from .system import basher

# lazily imported names mapped to (module, attribute)
_LAZY = {
	# features: datastore (file utilities)
	'NamedTemporaryFile': ('vineland.datastore', 'NamedTemporaryFile'),
	'datastore': ('vineland.datastore', 'DataStore'),
	# features: truss
	'TrussBase': ('vineland.truss.schema', 'TrussBase'),
	'Schema': ('vineland.truss.schema', 'Schema'),
	'schema_for': ('vineland.truss.schema', 'schema_for'),
	'truss_base': ('vineland.truss.truss', 'truss_base'),
	'make_truss_document': ('vineland.truss.truss', 'make_truss_document'),
	'make_isolated_yaml': ('vineland.truss.truss', 'make_isolated_yaml'),
	'use_yaml_folded_wrap': ('vineland.truss.truss', 'use_yaml_folded_wrap'),
	'YAMLAlchemy': ('vineland.truss.truss', 'YAMLAlchemy'),
	'Unique': ('vineland.truss.schema', 'Unique'),
	'MaxLen': ('vineland.truss.schema', 'MaxLen'),
	'RefList': ('vineland.truss.schema', 'RefList'),
	'Desc': ('vineland.truss.schema', 'Desc'),
	'Now': ('vineland.truss.schema', 'Now'),
	'Annotated': ('vineland.truss.schema', 'Annotated'),
	'truss_load': ('vineland.truss.schema', 'truss_load'),
	'truss_loads': ('vineland.truss.schema', 'truss_loads'),
	'load_error': ('vineland.truss.schema', 'load_error'),
	'inspect_models': ('vineland.truss.schema', 'inspect_models'),
	'validates': ('vineland.truss.schema', 'validates'),
	'truss_yaml': ('vineland.truss.truss', 'get_yaml'),
	# features: load context
	'load_context': ('vineland.truss.settings', 'load_context'),
	'get_load_context': ('vineland.truss.settings', 'get_load_context'),
	# features: settings
	'resolve_settings': ('vineland.truss.settings', 'resolve_settings'),
	'load_settings': ('vineland.truss.settings', 'load_settings'),
	'save_settings': ('vineland.truss.settings', 'save_settings'),
	'register_path_representer': (
		'vineland.truss.settings', 'register_path_representer'),
	'get_config_path': ('vineland.truss.settings', 'get_config_path'),
	'config_dir': ('vineland.truss.settings', 'config_dir'),
	'list_env': ('vineland.truss.settings', 'list_env'),
	'read_config': ('vineland.truss.config', 'read_config'),
	'write_config': ('vineland.truss.config', 'write_config'),
	# features: application helpers
	'find_app_root': ('vineland.truss.app', 'find_app_root'),
	'load_app_settings': ('vineland.truss.app', 'load_app_settings'),
	'AppSettings': ('vineland.truss.app', 'AppSettings'),
	'load_workspace': ('vineland.truss.app', 'load_workspace'),
	'Workspace': ('vineland.truss.app', 'Workspace'),
	'ensure_truss_document': ('vineland.truss.app', 'ensure_truss_document'),
}

if TYPE_CHECKING:
	from .datastore import NamedTemporaryFile
	from .datastore import DataStore as datastore
	from .truss.schema import TrussBase
	from .truss.schema import Schema
	from .truss.schema import schema_for
	from .truss.truss import truss_base
	from .truss.truss import make_truss_document
	from .truss.truss import make_isolated_yaml
	from .truss.truss import YAMLAlchemy
	from .truss.schema import Unique
	from .truss.schema import MaxLen
	from .truss.schema import RefList
	from .truss.schema import Desc
	from .truss.schema import Now
	from .truss.schema import Annotated
	from .truss.schema import truss_load
	from .truss.schema import truss_loads
	from .truss.schema import load_error
	from .truss.schema import inspect_models
	from .truss.schema import validates
	from .truss.truss import get_yaml as truss_yaml
	from .truss.settings import load_context
	from .truss.settings import get_load_context
	from .truss.settings import resolve_settings
	from .truss.settings import load_settings
	from .truss.settings import save_settings
	from .truss.settings import register_path_representer
	from .truss.settings import get_config_path
	from .truss.settings import config_dir
	from .truss.settings import list_env
	from .truss.config import read_config
	from .truss.config import write_config
	from .truss.app import find_app_root
	from .truss.app import load_app_settings
	from .truss.app import AppSettings
	from .truss.app import load_workspace
	from .truss.app import Workspace
	from .truss.app import ensure_truss_document

def __getattr__(name):
	"""
	Import the truss and datastore names on first access.
	"""
	try:
		module_name, attr = _LAZY[name]
	except KeyError:
		raise AttributeError(
			f'module {__name__!r} has no attribute {name!r}') from None
	value = getattr(importlib.import_module(module_name), attr)
	globals()[name] = value
	return value

def __dir__():
	return sorted(set(globals()) | set(_LAZY))

__all__ = [
	'__version__',
	# features: interact
	'interact',
	'debugger_click',
	# features: utils
	'catalog',
	'delve',
	'delvetry',
	'delveset',
	'classprop',
	'import_remote',
	'yaml_str',
	'basher',
	# features: datastore
	'NamedTemporaryFile',
	'datastore',
	# features: truss
	'TrussBase',
	'Schema',
	'schema_for',
	'truss_base',
	'make_truss_document',
	'make_isolated_yaml',
	'YAMLAlchemy',
	'Unique',
	'MaxLen',
	'RefList',
	'Desc',
	'Now',
	'Annotated',
	'truss_load',
	'truss_loads',
	'load_error',
	'inspect_models',
	'validates',
	'truss_yaml',
	# features: load context
	'load_context',
	'get_load_context',
	# features: settings
	'resolve_settings',
	'load_settings',
	'save_settings',
	'register_path_representer',
	'get_config_path',
	'config_dir',
	'list_env',
	'read_config',
	'write_config',
	# features: application helpers
	'find_app_root',
	'load_app_settings',
	'AppSettings',
	'load_workspace',
	'Workspace',
	'ensure_truss_document',
]

# a library should not configure logging. the CLI entry point in cli.py calls
#   logging.basicConfig at the application boundary
logging.getLogger(__name__).addHandler(logging.NullHandler())
