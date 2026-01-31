#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import io
from pathlib import Path
import logging
from typing import List
from typing import Any
from functools import wraps
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import ForeignKey
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from ruamel.yaml import YAML
from vineland import truss_base
from vineland import datastore
from vineland.truss.truss import use_yaml_null_explicit
from vineland.truss.truss import alchemy_session

from typing import Annotated
from vineland.truss.schema import Schema
from vineland.truss.schema import Unique
from vineland.truss.schema import RefList

logger = logging.getLogger(__name__)

yaml = YAML()
use_yaml_null_explicit(yaml)

### DATABASE

@truss_base
class Base:
	pass

schema = Schema()

@schema.table
class TrussConfig:
	__tablename__ = "vineland_truss_config"
	store: list["TrussStore"]

@schema.table
class TrussStore:
	__tablename__ = "vineland_truss_store"
	name: Annotated[str, Unique]
	path: str = None  # pyright: ignore[reportAssignmentType]
	schema: str = None  # pyright: ignore[reportAssignmentType]

Base = schema.base()

tc = TrussConfig(store=[])
ts = TrussStore(
	name='sandbox',
	path='~/worker/sandbox',)

### UTILITY

def truss_store_init(*,path,name,conf=None):
	"""
	Create a truss store.
	"""

	if conf is None:
		config_dn, config_fn = get_default_config()
	else:
		config_fn = conf

	with alchemy_session(Base) as session:
		config = read_config(conf=config_fn)
		store = TrussStore(
			path=str(path.absolute()),
			config=config,
			name=name,)
		session.add(config)
		session.add(store)
		session.commit()

		# dump for reference
		string_stream = io.StringIO()
		yaml.dump(config,string_stream)
		text_out = string_stream.getvalue()
		string_stream.close()
		logger.debug(f'dumping data:\n{text_out.strip("\n")}')

	# write the new config
	logger.debug('writing config')
	write_config(data=config,conf=config_fn)

	# DEV this function is cluttered. we might not need to read this again
	with alchemy_session(Base) as session:
		config = read_config(conf=config_fn)
		session.add(config)
		session.commit()

		# dump for reference
		string_stream = io.StringIO()
		yaml.dump(config,string_stream)
		text_out = string_stream.getvalue()
		string_stream.close()
		logger.debug(f'dumping data:\n{text_out.strip("\n")}')

def get_default_config():
	"""
	Use a central location for a default vineland config.
	"""
	config_dn = Path.home() / ".config" / "vineland"
	config_fn = config_dn / "settings.yaml"
	if not os.path.isdir(config_dn):
		config_dn.mkdir(parents=True,exist_ok=True)
	return config_dn, config_fn

def read_config(*,conf,use_lock=False):
	"""
	Read a config.
	"""
	opener = datastore if use_lock else open
	conf_f = conf.expanduser()
	is_exists = conf_f.exists()

	# read the existing data
	if is_exists:
		with opener(conf_f) as fp:
			data = yaml.load(fp.read())
	else:
		# build a default configuration
		data = TrussConfig()
	return data

def write_config(*,data,conf,use_lock=False):
	"""
	Write the config.
	"""
	conf_f = conf.expanduser()
	opener = datastore if use_lock else open
	with opener(conf_f,'w') as fp:
		yaml.dump(data,fp)
	logger.debug(data.store)
	logger.debug(conf_f)

	with open(conf_f,'r') as fp:
		logger.debug(f'reading {conf_f}')
		logger.debug(fp.read())

	# dump for reference
	string_stream = io.StringIO()
	yaml.dump(data,string_stream)
	text_out = string_stream.getvalue()
	string_stream.close()
	logger.debug(f'dumping data:\n{text_out.strip("\n")}')

def read_config_file(filepath='config.txt'):
	"""Function that reads a file and returns its content."""
	with open(filepath, 'r') as f:
		return f.read().strip()

def truss_config_hook(
	filepath='config.txt',
	kwarg_name='file_content',
	config_handler=None):
	"""
	Decorator that populates a kwarg with file content.
	"""
	# offer the option to override the default handler and skip the central
	#   location at ~/.config/vineland
	if config_handler is None:
		config_handler = get_default_config
	def decorator(func):
		@wraps(func)
		def wrapper(*args, **kwargs):
			config_dn, config_fn = config_handler()
			kwargs[kwarg_name] = read_config(conf=config_fn)
			return func(*args, **kwargs)
		return wrapper
	return decorator

@truss_config_hook(kwarg_name='config')
def truss_finder(*,path=None,name=None,config: Any = None):
	"""
	Handler to locate a truss by name or path.
	"""
	if (path is None) == (name is None):
		raise Exception(f'set either path or name: path={path}, name={name}')
	elif path is not None:
		path_dn = path
	elif name is not None:
		truss_store = config.get_store(name=name)
		path_dn = truss_store.path
	else:
		raise AssertionError
	path_abs = Path(path_dn).expanduser().absolute()
	if not path_abs.exists():
		raise Exception(f'cannot find path {path_abs}')
	return path_abs._str
