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

logger = logging.getLogger(__name__)

yaml = YAML()
use_yaml_null_explicit(yaml)

### DATABASE

@truss_base
class Base:
	pass

class TrussConfig(Base):
	__tablename__ = "vineland_truss_config"
	id: Mapped[int] = mapped_column(Integer, primary_key=True)
	store: Mapped[List['TrussStore']] = relationship(
		back_populates="config", cascade="all, delete-orphan")
	serialize_rules = ('-id',)

	def get_store(self,name=None,path=None):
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

class TrussStore(Base):
	__tablename__ = "vineland_truss_store"
	path: Mapped[str] = mapped_column(String,primary_key=True)
	name: Mapped[str] = mapped_column(String,nullable=True)
	# link up to the config
	config_id: Mapped[int] = mapped_column(
		ForeignKey("vineland_truss_config.id"))
	config: Mapped['TrussConfig'] = relationship(back_populates="store")
	serialize_rules = ('-config','-config_id')

### UTILITY

def truss_store_init(*,path,name,conf=None,skip_session=False):
	"""
	Create a truss store.
	"""
	if conf is None:
		config_dn, config_fn = get_default_config()
	else:
		config_fn = conf

	with alchemy_session(Base,skip_session=skip_session) as session:
		config = read_config(conf=config_fn)
		store = TrussStore(
			path=str(path.absolute()),
			config=config,
			name=name,)
		if session:
			session.add(config)
			session.add(store)
			session.commit()
		write_config(data=config,conf=config_fn)

	with alchemy_session(Base,skip_session=skip_session) as session:
		config = read_config(conf=config_fn)
		store = TrussStore(
			path=str(path.absolute()),
			config=config,
			name=name,)
		# we also need to append the store here
		config.store.append(store)
		if session:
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
	logger.debug('writing config done')
	logger.debug('reading config')
	with alchemy_session(Base,skip_session=skip_session) as session:
		config = read_config(conf=config_fn)
		if session:
			session.add(config)
			session.commit()
		# dump for reference
		string_stream = io.StringIO()
		yaml.dump(config,string_stream)
		text_out = string_stream.getvalue()
		string_stream.close()
		logger.debug(f'dumping data:\n{text_out.strip("\n")}')
	logger.debug('reading config done')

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
