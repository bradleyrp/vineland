#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import io
import click
from pathlib import Path
import logging
from typing import Any
from typing import Annotated
from typing import Optional
from functools import wraps
from ruamel.yaml import YAML
from vineland import datastore
from vineland.truss.truss import use_yaml_null_explicit
from vineland.truss.db import TrussDB
from vineland.truss.schema import TrussBase
from vineland.truss.schema import Unique

logger = logging.getLogger(__name__)

yaml = YAML()
use_yaml_null_explicit(yaml)

### DATABASE

class Base(TrussBase):
	pass

class TrussConfig(Base):
	__tablename__ = "vineland_truss_config"
	store: list["TrussStore"]

	def get_store(self,name=None,path=None) -> TrussStore:
		if (name is None) == (path is None):
			raise Exception(
				f'supply either name or path, name={name}, path={path}')
		if name is not None:
			candidates = [i for i in self.store if i.name == name]
			if len(candidates) == 0:
				raise Exception(f'cannot find store named {name}')
			elif len(candidates) > 1:
				raise AssertionError(f'name collision: {name}')
			return candidates[0]
		if path is not None:
			raise NotImplementedError
		raise AssertionError('unreachable')

class TrussStore(Base):
	__tablename__ = "vineland_truss_store"
	name: Annotated[str, Unique]
	path: Annotated[str, Unique]

# finalize eagerly so yaml tags are registered before read_config runs
Base._finalize()  # pyright: ignore[reportAttributeAccessIssue]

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

def read_config(*,config_fn,use_lock=False):
	"""
	Read a config.
	"""
	opener = datastore if use_lock else open
	conf_f = Path(config_fn).expanduser()
	is_exists = conf_f.exists()

	# read the existing data
	if is_exists:
		with opener(conf_f) as fp:
			data = yaml.load(fp.read())
	else:
		# build a default configuration
		data = TrussConfig(store=[])
	return data

def write_config(*,data,conf,use_lock=False):
	"""
	Write the config.
	"""
	conf_f = conf.expanduser()
	opener = datastore if use_lock else open
	with opener(conf_f,'w') as fp:
		yaml.dump(data,fp)

def truss_config_hook(
	kwarg_name='config',
	handler=None):
	# offer the option to override the default handler and skip the central
	#   location at ~/.config/vineland
	if handler is None:
		handler = get_default_config
	def decorator(func):
		@wraps(func)
		def wrapper(*args, **kwargs):
			config_dn, config_fn = handler()
			if kwarg_name in kwargs:
				raise Exception(f'collision on kwarg name: {kwarg_name}')
			config_data = read_config(config_fn=config_fn)
			# attach the config filename as a class attribute
			setattr(config_data,'_truss_config_fn',config_fn)
			kwargs[kwarg_name] = config_data
			return func(*args, **kwargs)
		return wrapper
	return decorator

### MAIN

@truss_config_hook()
def truss_store_init(*,path,name,
	config: TrussConfig):
	"""
	Create a truss store.
	"""
	with TrussDB(Base, config) as db:
		db.upsert(
			TrussStore(path=str(path.absolute()),name=name),
			parent=config,
			field='store')
	write_config(
		data=config,
		conf=getattr(config,'_truss_config_fn'))

@truss_config_hook()
def truss_finder(*,path=None,name=None,config: Optional[TrussConfig]):
	"""
	Handler to locate a truss by name or path.
	"""
	kwargs = {k: v for k, v in {'name': name, 'path': path}.items()
		if v is not None}
	with TrussDB(Base, config) as db:
		try:
			truss_store =  db.query(TrussStore).filter(**kwargs).unique()
		except ValueError:
			raise Exception(f'could not find truss store via filter: {kwargs}')
		return truss_store.path
