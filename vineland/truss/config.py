#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
The truss store registry.

The registry is an index of projects that carry a truss schema, kept as a
tagged YAML document. Each store names a directory, the schema targets that
validate its YAML files, and how its editor configuration should be written.
The registry holds only what vineland needs to serve tooling for a project.
Everything an application knows about itself belongs in that application's
own settings file under config_dir(app_name).

The registry lives at ~/.config/vineland/settings.yaml, or at
<project>/.vineland/settings.yaml when that directory exists, following the
same rule as every other application configuration: a project-local file
replaces the global one entirely.
"""

import json
from functools import wraps
import logging
from pathlib import Path
from typing import Annotated
from typing import Any
from vineland.truss.truss import get_yaml
from vineland.truss.db import TrussDB
from vineland.truss.schema import TrussBase
from vineland.truss.schema import Unique
from vineland.truss.settings import config_dir
from vineland.truss.settings import get_config_path

logger = logging.getLogger(__name__)

# the name of the registry application, which fixes both the global directory
#   ~/.config/vineland and the project-local directory .vineland
APP_NAME = 'vineland'

### DATABASE

class Base(TrussBase):
	pass

class TrussConfig(Base):
	__tablename__ = "truss_config"
	store: list["TrussStore"]

	def get_store(self,name=None,path=None) -> TrussStore:
		"""
		Return the store matching a name or a path. A path matches when it
		resolves to the same directory as the store path.
		"""
		if (name is None) == (path is None):
			raise Exception(
				f'supply either name or path, name={name}, path={path}')
		elif name is not None:
			candidates = [i for i in self.store if i.name == name]
			if len(candidates) == 0:
				raise Exception(f'cannot find store named {name}')
			elif len(candidates) > 1:
				raise ValueError(f'name collision: {name}')
			return candidates[0]
		else:
			want = Path(path).expanduser().resolve()
			candidates = [i for i in self.store
				if store_root(i, self) == want]
			if len(candidates) == 0:
				raise Exception(f'cannot find store at {want}')
			elif len(candidates) > 1:
				raise ValueError(f'path collision: {want}')
			return candidates[0]

class TrussStore(Base):
	"""
	One project directory that receives editor configuration. The path is the
	directory the editor artifacts are written into and the directory that
	relative file globs and schema paths resolve against.
	"""
	__tablename__ = "truss_store"
	name: Annotated[str, Unique]
	path: Annotated[str, Unique]
	# the editor configurations to write, a subset of sublime, helix, and
	#   nvim. all three when omitted
	editors: list[str] = None
	# extra folders listed in a generated sublime project besides the path
	folders: list[str] = None
	# an existing sublime project whose LSP-yaml tags and schemas and truss
	#   language server command are updated in place with comments preserved.
	#   when set, no new sublime project is written
	sublime_update: str = None
	# an existing sublime project whose contents seed a generated project.
	#   comments are not preserved in the generated file
	sublime_base: str = None
	# whether the editors start the truss language server. off for files
	#   the server cannot load, such as multi-document streams, where the
	#   tags and JSON Schemas still serve LSP-yaml on their own
	lsp: bool = None
	schema: list["TrussSchema"]

class TrussSchema(Base):
	"""
	One schema that validates YAML files in a store. The first schema listed
	on a store is the primary target of the language server and receives
	missing-key and database validation. The rest are extra targets.
	"""
	__tablename__ = "truss_schema"
	# a schema.py path or an import string such as package.models.Base
	target: str
	# globs for the YAML files this schema validates, relative to the store
	#   path. every YAML file when omitted. an empty list writes no JSON
	#   Schema for this target, for documents whose root the schema does not
	#   describe, while its tags still count
	files: list[str] = None
	# the JSON Schema title, derived from the store name and the target when
	#   omitted
	title: str = None
	# import string of a callable that takes the finalized base and returns
	#   the JSON Schema dict, for documents whose root carries keys the
	#   schema tables do not describe. generate_json_schema when omitted
	json_schema: str = None
	store: "TrussStore" = None

### UTILITY

def _opener(use_lock) -> Any:
	"""
	Return the locked DataStore opener or the builtin open. The lock module
	is imported on demand because it pulls in oslo.concurrency.
	"""
	if use_lock:
		from vineland.datastore import DataStore
		return DataStore
	return open

def _json_list(value):
	"""
	Return a list[str] column value as a list. The DSL stores these columns as
	JSON strings on the instance, so a value read back from YAML or assigned
	as a list both arrive here.
	"""
	if value is None:
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			return [value]
	return list(value or [])

def get_default_config():
	"""
	Return the global registry directory and file. The directory follows
	config_dir so the registry lives beside every other application
	configuration.
	"""
	config_dn = config_dir(APP_NAME)
	return config_dn, config_dn / 'settings.yaml'

def find_config(local_root=None):
	"""
	Return the registry file that applies to a project: the project-local
	.vineland/settings.yaml under local_root when that directory exists,
	otherwise the global registry.
	"""
	return get_config_path(APP_NAME, local_root=local_root)

def config_root(config):
	"""
	Return the directory that relative store paths resolve against: the
	project directory for a local registry, otherwise None.
	"""
	config_fn = getattr(config, '_truss_config_fn', None)
	if config_fn is None:
		return None
	config_fn = Path(config_fn)
	if config_fn.parent.name == f'.{APP_NAME}':
		return config_fn.parent.parent
	return None

def store_root(store, config=None):
	"""
	Return the absolute directory of a store. A relative store path resolves
	against the project directory of a local registry, or the working
	directory for a global one.
	"""
	path = Path(store.path).expanduser()
	if path.is_absolute():
		return path.resolve()
	root = config_root(config) if config is not None else None
	if root is not None:
		return (root / path).resolve()
	return path.resolve()

def read_config(base=None,*,config_fn,default=None,use_lock=False):
	"""
	Read the registry at config_fn. When the file is absent, return default
	or an empty registry. The result carries _truss_config_fn so that later
	writes and relative path resolution know where it came from.
	"""
	if base is None:
		base = Base
	opener = _opener(use_lock)
	conf_f = Path(config_fn).expanduser()
	is_exists = conf_f.exists()

	# read the existing data
	yaml = get_yaml(base)
	if is_exists:
		with opener(conf_f) as fp:
			data = yaml.load(fp.read())
	else:
		# build a default configuration
		if default is not None:
			data = default
		else:
			data = TrussConfig(store=[])
	setattr(data, '_truss_config_fn', conf_f)
	return data

def write_config(base=None,*,data,conf,use_lock=False):
	"""
	Write the registry to conf, creating the directory.
	"""
	if base is None:
		base = Base
	conf_f = Path(conf).expanduser()
	conf_f.parent.mkdir(parents=True, exist_ok=True)
	opener = _opener(use_lock)
	yaml = get_yaml(base)
	with opener(conf_f,'w') as fp:
		yaml.dump(data,fp)

def _resolve_config(config, local_root=None):
	"""
	Return the registry, loading it when None. The project-local registry
	under local_root is used when it exists, otherwise the global one.
	"""
	if config is not None:
		return config
	return read_config(Base, config_fn=find_config(local_root))

def truss_config(func=None, *, key='_truss_config'):
	"""
	Decorator that resolves the registry kwarg before calling the function.
	When the registry is None or not provided, the project-local registry
	under the local_root kwarg is loaded when present, otherwise the global
	registry at `~/.config/vineland/settings.yaml`.
	Usage:
		from vineland.truss.config import truss_config
		@truss_config
		def my_function(*, name, local_root=None, _truss_config=None):
			print(_truss_config.store)
	"""
	def decorator(func):
		@wraps(func)
		def wrapper(*args, **kwargs):
			kwargs[key] = _resolve_config(
				kwargs.get(key), kwargs.get('local_root'))
			return func(*args, **kwargs)
		return wrapper
	if func is not None:
		return decorator(func)
	return decorator

### MAIN

def truss_store_init(*,path,name,targets=(),files=None,editors=None,
	sublime_update=None,local=False,_truss_config=None):
	"""
	Register a store. With local set, the registry is the project-local
	.vineland/settings.yaml inside path and the store path is recorded as
	the project directory itself, so the file can be committed with the
	project. Otherwise the global registry at ~/.config/vineland/settings.yaml
	receives the absolute path. Targets are schema.py paths or import strings;
	the first is the primary. The files globs apply to every target listed
	here and can be refined per schema by editing the registry.
	"""
	path = Path(path).expanduser().absolute()
	if local:
		config_fn = path / f'.{APP_NAME}' / 'settings.yaml'
		config = read_config(Base, config_fn=config_fn)
		store_path = '.'
	else:
		config = _resolve_config(_truss_config)
		store_path = str(path)
	schemas = [TrussSchema(target=t, files=list(files) if files else None)
		for t in targets]
	store = TrussStore(
		name=name, path=store_path, editors=list(editors) if editors else None,
		sublime_update=sublime_update, schema=schemas)
	with TrussDB(Base, config) as db:
		db.upsert(store, parent=config, field='store')
	write_config(Base, data=config,
		conf=getattr(config,'_truss_config_fn'))
	return config

@truss_config
def truss_finder(*,path=None,name=None,local_root=None,_truss_config=None):
	"""
	Locate a store by name or path and return it. The project-local registry
	under local_root is searched when it exists, otherwise the global one. The
	returned store carries _truss_root, its absolute directory.
	"""
	config = _truss_config
	if name is not None:
		store = config.get_store(name=name)
	elif path is not None:
		store = config.get_store(path=path)
	else:
		raise Exception('supply either name or path')
	setattr(store, '_truss_root', store_root(store, config))
	setattr(store, '_truss_config', config)
	return store

### SUBLIME TEXT

def _require_json_five():
	"""
	Raise ImportError with the remedy when the json5 module does not come from
	json-five. The json5 distribution, which jupyterlab depends on, installs a
	module with the same name and overwrites some of the json-five files.
	"""
	try:
		from json5.loader import ModelLoader  # noqa: F401
		from json5.dumper import ModelDumper  # noqa: F401
		from json5.model import JSONObject  # noqa: F401
	except ImportError as exc:
		raise ImportError(
			'vineland needs the json5 module from the json-five package, and '
			'the installed one is missing or comes from the json5 package, '
			'which jupyterlab depends on. the two packages cannot share an '
			'environment. install jupyterlab in a separate environment, then '
			'uninstall json5 and reinstall json-five here') from exc

def _json5_step(indent):
	"""
	Return the indentation unit implied by an indent string: a tab when the
	block is tab-indented, otherwise four spaces.
	"""
	return '\t' if indent.startswith('\t') else '    '

def _json5_node(value, indent):
	"""
	Build a json5 model node from a plain value, laying out arrays and objects
	one entry per line below the given indent. Scalars are parsed from their
	JSON text so the model classes are never constructed by hand.
	"""
	_require_json_five()
	from json5.loader import loads as json5_loads
	from json5.loader import ModelLoader
	from json5.model import JSONArray, JSONObject, KeyValuePair, TrailingComma
	inner = indent + _json5_step(indent)
	if isinstance(value, dict):
		pairs = []
		for i, (k, v) in enumerate(value.items()):
			key = json5_loads(json.dumps(str(k)), loader=ModelLoader()).value
			if i > 0:
				key.wsc_before = ['\n' + inner]
			node = _json5_node(v, inner)
			node.wsc_before = [' ']
			pairs.append(KeyValuePair(key=key, value=node))
		if not pairs:
			return JSONObject(leading_wsc=[])
		tc = TrailingComma()
		tc.wsc_after = ['\n' + indent]
		return JSONObject(*pairs, trailing_comma=tc,
			leading_wsc=['\n' + inner])
	if isinstance(value, (list, tuple)):
		nodes = []
		for v in value:
			node = _json5_node(v, inner)
			node.wsc_before = ['\n' + inner]
			nodes.append(node)
		if not nodes:
			return JSONArray(leading_wsc=[])
		tc = TrailingComma()
		tc.wsc_after = ['\n' + indent]
		return JSONArray(*nodes, trailing_comma=tc, leading_wsc=[])
	return json5_loads(json.dumps(value), loader=ModelLoader()).value

def _json5_indent(obj, fallback):
	"""
	Return the indent of the entries in a json5 object, read from the
	whitespace before its first key, or the fallback when the object is
	empty or written on one line.
	"""
	leading = [w for w in (obj.leading_wsc or []) if isinstance(w, str)]
	for w in leading:
		if '\n' in w:
			return w.rsplit('\n', 1)[1]
	return fallback

def _json5_find(obj, key_name):
	"""
	Return the index and value of a key in a json5 object, or (None, None).
	"""
	for i, k in enumerate(obj.keys):
		if k.characters == key_name:
			return i, obj.values[i]
	return None, None

def _json5_set(obj, key_name, value, indent):
	"""
	Replace or append a key in a json5 object with a node built from value.
	A replaced value keeps the whitespace that followed the old one, so a
	closing brace stays on its own line. An appended key goes after the last
	existing key at the entry indent, and the whitespace that preceded the
	closing brace moves onto the trailing comma so the brace keeps its place.
	"""
	from json5.loader import loads as json5_loads
	from json5.loader import ModelLoader
	from json5.model import TrailingComma
	node = _json5_node(value, indent)
	node.wsc_before = [' ']
	idx, old = _json5_find(obj, key_name)
	if idx is not None:
		node.wsc_after = list(getattr(old, 'wsc_after', None) or [])
		obj.values[idx] = node
		return
	key = json5_loads(json.dumps(key_name), loader=ModelLoader()).value
	if obj.trailing_comma is None:
		tc = TrailingComma()
		close = None
		if obj.values:
			last = obj.values[-1]
			tail = [w for w in (getattr(last, 'wsc_after', None) or [])]
			if tail:
				close = tail
				last.wsc_after = []
		if close is None:
			step = _json5_step(indent)
			close = ['\n' + indent[:-len(step)]]
		tc.wsc_after = close
		obj.trailing_comma = tc
	if obj.keys:
		key.wsc_before = ['\n' + indent]
	else:
		obj.leading_wsc = ['\n' + indent]
	obj.keys.append(key)
	obj.values.append(node)

def truss_update_sublime_project(schema, project_file, *, schemas=None,
	lsp_command=None):
	"""
	Update a sublime project file in place with the YAML custom tags of a
	schema, using JSON5 round-trip parsing to preserve comments and
	formatting. The schema argument is an object with yaml_custom_tags or a
	plain list of tag strings. When schemas is given, a mapping of JSON
	Schema paths to file globs, the yaml.schemas key is written as well. When
	lsp_command is given, a custom-lsp client running that command over
	source.yaml is written beside LSP-yaml. Missing keys are added after the
	last existing key of their block.
	"""
	_require_json_five()
	from json5.loader import loads as json5_loads
	from json5.loader import ModelLoader
	from json5.dumper import dumps as json5_dumps
	from json5.dumper import ModelDumper

	tags = schema if isinstance(schema, (list, tuple)) else \
		schema.yaml_custom_tags
	project_path = Path(project_file).expanduser()
	text = project_path.read_text()
	model = json5_loads(text, loader=ModelLoader())
	root = model.value

	# navigate to settings.LSP.LSP-yaml.settings
	_, settings = _json5_find(root, 'settings')
	assert settings is not None, 'missing settings key in the project'
	_, lsp = _json5_find(settings, 'LSP')
	assert lsp is not None, 'missing LSP key in the project settings'
	_, lsp_yaml = _json5_find(lsp, 'LSP-yaml')
	assert lsp_yaml is not None, 'missing LSP-yaml key in the LSP block'
	_, lsp_yaml_settings = _json5_find(lsp_yaml, 'settings')
	assert lsp_yaml_settings is not None, (
		'missing settings key in LSP-yaml block')

	lsp_indent = _json5_indent(lsp, ' ' * 12)
	yaml_indent = _json5_indent(lsp_yaml, lsp_indent + '    ')
	entry_indent = _json5_indent(lsp_yaml_settings, yaml_indent + '    ')
	_json5_set(lsp_yaml_settings, 'yaml.customTags', list(tags), entry_indent)
	if schemas is not None:
		_json5_set(lsp_yaml_settings, 'yaml.schemas', dict(schemas),
			entry_indent)
	if lsp_command is not None:
		_json5_set(lsp, 'custom-lsp', {
			'enabled': True,
			'command': list(lsp_command),
			'selector': 'source.yaml'}, lsp_indent)

	# note third-party has no types below
	result = json5_dumps(model, dumper=ModelDumper())  # pyright: ignore[reportArgumentType]
	project_path.write_text(result)
