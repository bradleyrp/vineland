#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
from pathlib import Path
import logging
from typing import Annotated
from functools import wraps
from vineland import datastore
from vineland.truss.truss import get_yaml
from vineland.truss.db import TrussDB
from vineland.truss.schema import TrussBase
from vineland.truss.schema import Unique

logger = logging.getLogger(__name__)

### DATABASE

class Base(TrussBase):
	pass

class TrussConfig(Base):
	__tablename__ = "truss_config"
	store: list["TrussStore"]

	def get_store(self,name=None,path=None) -> TrussStore:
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
		elif path is not None:
			raise NotImplementedError
		assert False

class TrussStore(Base):
	__tablename__ = "truss_store"
	name: Annotated[str, Unique]
	path: Annotated[str, Unique]

### UTILITY

def get_default_config():
	"""
	Use a central location for a default vineland config.
	"""
	config_dn = Path.home() / ".config" / "vineland"
	config_fn = config_dn / "settings.yaml"
	if not os.path.isdir(config_dn):
		config_dn.mkdir(parents=True,exist_ok=True)
	return config_dn, config_fn

def read_config(base=None,*,config_fn,default=None,use_lock=False):
	"""
	Read a config.
	"""
	if base is None:
		base = Base
	# trigger finalization so config schema YAML tags are registered
	if hasattr(base, '_finalize'):
		base._finalize()
	opener = datastore if use_lock else open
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
	return data

def write_config(base=None,*,data,conf,use_lock=False):
	"""
	Write the config.
	"""
	if base is None:
		base = Base
	# trigger finalization so YAML tags are registered
	if hasattr(base, '_finalize'):
		base._finalize()
	conf_f = conf.expanduser()
	opener = datastore if use_lock else open
	yaml = get_yaml(base)
	with opener(conf_f,'w') as fp:
		yaml.dump(data,fp)

def _resolve_config(config):
	"""
	Return the config object, loading from the default location if None.
	Attaches _truss_config_fn so downstream code knows the source path.
	"""
	if config is not None:
		return config
	_, config_fn = get_default_config()
	config = read_config(Base, config_fn=config_fn)
	setattr(config, '_truss_config_fn', config_fn)
	return config

def truss_config(func=None, *, key='_truss_config'):
	"""
	Decorator that resolves the config kwarg before calling the function.
	When config is None or not provided, the default vineland config at
	`~/.config/vineland/settings.yaml` is loaded automatically.

	Usage::

		from vineland.truss.config import use_config

		@use_config
		def my_function(*, name, config):
			print(config.store)
	"""
	def decorator(func):
		@wraps(func)
		def wrapper(*args, **kwargs):
			kwargs[key] = _resolve_config(kwargs.get(key))
			return func(*args, **kwargs)
		return wrapper
	if func is not None:
		return decorator(func)
	return decorator

### MAIN

@truss_config
def truss_store_init(*,path,name,_truss_config=None):
	"""
	Create a truss store. When config is None, the default location
	at `~/.config/vineland/settings.yaml` is used.
	"""
	path = Path(path).expanduser().absolute()
	with TrussDB(Base, _truss_config) as db:
		db.upsert(
			TrussStore(path=str(path),name=name),
			parent=_truss_config,
			field='store')
	write_config(Base,
		data=_truss_config,
		conf=getattr(_truss_config,'_truss_config_fn'))

@truss_config
def truss_finder(*,path=None,name=None,_truss_config=None):
	"""
	Locate a truss by name or path. When config is None, the default
	location at `~/.config/vineland/settings.yaml` is used.
	"""
	kwargs = {k: v for k, v in {'name': name, 'path': path}.items()
		if v is not None}
	with TrussDB(Base, _truss_config) as db:
		try:
			truss_store = db.query(TrussStore).filter(**kwargs).unique()
		except ValueError:
			raise Exception(
				f'could not find truss store via filter: {kwargs}')
		return truss_store.path

def truss_update_sublime_project(schema, project_file):
	"""
	Update a sublime project file with yaml custom tags from a schema.
	Uses JSON5 round-trip parsing to preserve comments and formatting.
	If yaml.customTags is missing, it is added after the last `yaml.*` sibling
	key in the LSP-yaml settings block.
	"""
	from json5.loader import loads as json5_loads
	from json5.loader import ModelLoader
	from json5.dumper import dumps as json5_dumps
	from json5.dumper import ModelDumper
	from json5.model import JSONArray, DoubleQuotedString, TrailingComma

	project_path = Path(project_file).expanduser()
	text = project_path.read_text()
	model = json5_loads(text, loader=ModelLoader())
	root = model.value

	def find_value(obj, key_name):
		for i, k in enumerate(obj.keys):
			if k.characters == key_name:
				return i, obj.values[i]
		return None, None

	# navigate to settings.LSP.LSP-yaml.settings
	_, settings = find_value(root, 'settings')
	_, lsp = find_value(settings, 'LSP')
	_, lsp_yaml = find_value(lsp, 'LSP-yaml')
	_, lsp_yaml_settings = find_value(lsp_yaml, 'settings')

	# derive indentation from an existing key in the settings block
	ref_key = lsp_yaml_settings.keys[0] if lsp_yaml_settings.keys else None  # pyright: ignore[reportOptionalMemberAccess]
	if ref_key is not None:
		entry_indent = ((ref_key.wsc_before[0] +
			4 * ' ' if ref_key.wsc_before
			else '\n' + ' ' * 24))
	else:
		entry_indent = '\n' + ' ' * 24
	close_indent = ((ref_key.wsc_before[0]
		if ref_key and ref_key.wsc_before
		else ('\n' + ' ' * 20)))

	# build the new array
	new_tags = schema.yaml_custom_tags
	new_values = []
	for tag in new_tags:
		v = DoubleQuotedString(characters=tag, raw_value=f'"{tag}"')
		v.wsc_before = [entry_indent]
		new_values.append(v)
	tc = TrailingComma()
	tc.wsc_after = [close_indent]
	new_array = JSONArray(*new_values, trailing_comma=tc, leading_wsc=[])
	new_array.wsc_before = [' ']

	ct_idx, _ = find_value(lsp_yaml_settings, 'yaml.customTags')
	if ct_idx is not None:
		# replace the existing array
		lsp_yaml_settings.values[ct_idx] = new_array  # pyright: ignore[reportOptionalMemberAccess]
	else:
		# insert a new key after the last yaml.* sibling
		key = DoubleQuotedString(
			characters='yaml.customTags',
			raw_value='"yaml.customTags"')
		key.wsc_before = [close_indent]
		lsp_yaml_settings.keys.append(key)  # pyright: ignore[reportOptionalMemberAccess]
		lsp_yaml_settings.values.append(new_array)  # pyright: ignore[reportOptionalMemberAccess]

	result = json5_dumps(model, dumper=ModelDumper())  # pyright: ignore[reportArgumentType]
	project_path.write_text(result)
