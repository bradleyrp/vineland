#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import re
import json
import typing
import weakref
from pathlib import PurePath
from typing import Any
from typing import Dict
from typing import Iterator
from typing import overload
from typing import Literal
from collections import defaultdict
from contextlib import contextmanager
from contextlib import AbstractContextManager
import logging

import ruamel.yaml
from ruamel.yaml import YAML
from ruamel.yaml.emitter import Emitter

from sqlalchemy import create_engine
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import exc as sqlalchemy_exc
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import object_session
from sqlalchemy.orm import relationship
from sqlalchemy.orm import Session
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.orm.collections import InstrumentedList

from sqlalchemy_serializer import SerializerMixin
from sqlalchemy_serializer.serializer import Schema
from sqlalchemy_serializer.serializer import Serializer

from vineland import classprop

# pyright: reportAttributeAccessIssue=false

# ATTRIBUTION: via anthropic claude code opus 4.6. single table inheritance
#   support and mapper debugging were added by AI, building on the existing
#   human-authored architecture

# default YAML instance for non-schema uses (config, settings)
_default_yaml = YAML()

def make_isolated_yaml():
	"""
	Create a YAML instance with isolated constructor and representer registries.

	ruamel.yaml shares these as class-level dicts, so we create unique
	subclasses to prevent cross-schema leakage. The subclasses must be set
	before the constructor and representer properties are first accessed, since
	they are lazily created. This is the supported way to obtain a fresh ruamel
	instance for registering custom tag constructors or representers without
	polluting other schemas or the shared default instance.
	"""
	y = YAML()
	# subclass the Constructor and Representer so add_constructor and
	#   add_representer (which are classmethods) operate on a private
	#   copy of the registry instead of the shared parent class dict.
	#   we must set these before accessing y.constructor or y.representer
	#   because those properties lazily instantiate from y.Constructor
	OrigCtor = y.Constructor
	OrigRepr = y.Representer
	y.Constructor = type('IsolatedCtor', (OrigCtor,), {
		'yaml_constructors': OrigCtor.yaml_constructors.copy()})
	y.Representer = type('IsolatedRepr', (OrigRepr,), {
		'yaml_representers': OrigRepr.yaml_representers.copy(),
		'yaml_multi_representers': OrigRepr.yaml_multi_representers.copy()})
	# register a representer so pathlib.Path values dump as plain strings.
	#   schemas commonly hold filesystem paths in config, and without this a
	#   dump of a Path field raises a ruamel RepresenterError
	def _represent_path(representer, data):
		return representer.represent_scalar(
			'tag:yaml.org,2002:str', str(data))
	y.representer.add_multi_representer(PurePath, _represent_path)
	# note monkey patch requires ignore
	y._path_representer_registered = True  # pyright: ignore[reportAttributeAccessIssue]
	return y

def get_yaml(base=None):
	"""
	Return a YAML instance. When a truss base is provided, return the per-schema
	instance so that multiple schemas can register independent tags. When a
	TrussBase subclass is provided, finalization is triggered automatically so
	that YAML tags are registered before the instance is returned. Falls back to
	the default instance for non-schema uses (config, settings).
	"""
	if base is not None:
		if hasattr(base, '_finalize'):
			base._finalize()
		y = getattr(base, '_yaml', None)
		if y is None:
			raise ValueError(
				f'base {base!r} has no _yaml attribute. ensure it was '
				f'created by @truss_base or inherits from TrussBase')
		return y
	return _default_yaml

logger = logging.getLogger(__name__)
logger_ser = logging.getLogger('serializer')

### SERIALIZER

class SerializerSpecial(Serializer):
	"""
	Overload sqlalchemy_serializer to recursively build the document.
	"""

	def __init__(self, **kwargs):
		# DEV on version 1.4.12 we included the following line:
		#   self.opts = sqlalchemy_serializer.serializer.Options(**kwargs)
		self.schema = Schema()
		from vineland import YAMLAlchemy
		super().__init__(**kwargs)
		self.serialize_types = tuple(
			# inject a YAMLAlchemy type here so we have access to the schema
			[(YAMLAlchemy, self.serialize_yaml)] +
			list(self.serialize_types))

	def serialize_yaml(self, value):
		self.schema.update(
			only=value.serialize_only,
			extend=value.serialize_rules,)
		items = {}
		for key in value.__table__.c.keys():
			# we cannot access self.schema if we just write our own serializer
			#   hence we have to override everything here
			if self.schema.is_included(key):
				items[key] = getattr(value,key)
		for key in type(value).__annotations__.keys():
			if self.schema.is_included(key):
				items[key] = getattr(value,key)
		return items

class SerializerMixinSpecial(SerializerMixin):

	def to_dict(
		self,
		only=(),
		rules=(),
		date_format=None,
		datetime_format=None,
		time_format=None,
		tzinfo=None,
		decimal_format=None,
		serialize_types=None,
		exclude_values=None,
		max_serialization_depth=None,
		serialize_columns=None,
		) -> dict:
		# the following is a verbatim override to refer to the special version
		s = SerializerSpecial(
			date_format=date_format or self.date_format,
			datetime_format=datetime_format or self.datetime_format,
			time_format=time_format or self.time_format,
			decimal_format=decimal_format or self.decimal_format,
			tzinfo=tzinfo or self.get_tzinfo(),
			serialize_types=serialize_types or self.serialize_types,
			exclude_values=exclude_values or self.exclude_values,
			max_serialization_depth=(
				max_serialization_depth
				if max_serialization_depth is not None
				else self.max_serialization_depth),
			serialize_columns=serialize_columns or self.serialize_columns,)
		return s(self, only=only, extend=rules)  # type: ignore

### UTILITY

def use_yaml_null_explicit(yaml):
	"""
	When printing YAML null values, write this out explicitly.
	"""
	def yaml_represent_null_explicit(self, data):
		return self.represent_scalar(u'tag:yaml.org,2002:null', u'NULL')
	yaml.representer.add_representer(
		type(None),yaml_represent_null_explicit)

# single spaces between two characters that are not spaces, the only places
#   a folded scalar can break without changing the value it loads as
_FOLDABLE_SPACE = re.compile(r'(?<=\S) (?=\S)')
_STR_TAG = 'tag:yaml.org,2002:str'

def _insert_folds(text, avail):
	"""
	Mark the break points of a folded scalar so that no line holds more than
	avail characters, breaking at the last foldable space that fits. ruamel
	reads a fold marker, the bell character placed before a space, as a
	forced break. A word longer than avail stays on its own line.
	"""
	breaks = []
	start = 0
	prev = None
	ends = [m.start() for m in _FOLDABLE_SPACE.finditer(text)]
	for pos in ends + [len(text)]:
		if pos - start > avail and prev is not None and prev > start:
			breaks.append(prev)
			start = prev + 1
		prev = pos
	for pos in reversed(breaks):
		text = text[:pos] + '\a' + text[pos:]
	return text

class FoldingEmitter(Emitter):
	"""
	Emitter that writes a string below its key as a block scalar when the line
	holding it would pass best_width. A string without line breaks is folded
	with ">-" and a string with line breaks is written literally with "|".
	Strings with leading or trailing spaces, tabs, or only whitespace keep the
	style ruamel chooses, since a block scalar cannot hold them unchanged.
	Install it with use_yaml_folded_wrap.
	"""

	def choose_scalar_style(self):
		style = super().choose_scalar_style()
		event = self.event
		value = event.value
		tag = getattr(event.ctag, 'value', None)
		if (self.flow_level or self.simple_key_context
				or not isinstance(value, str)
				or tag not in (None, _STR_TAG) or style in ('|', '>')):
			return style
		if (value != value.strip(' ') or '\t' in value
				or not value.strip()):
			return style
		if '\n' in value:
			return '|'
		column = self.column
		# a sequence item starts after its indent and the "- " indicator
		if self.sequence_context:
			column = max(column, self.indent or 0) + 2
		# the quotes of a quoted style count toward the line, and a single
		#   quote inside a single quoted string is written twice
		width = len(value)
		if style == "'":
			width += 2 + value.count("'")
		elif style == '"':
			width += 2
		# one space separates the indicator or colon from the value
		if column + 1 + width > self.best_width:
			return '>'
		return style

	def write_folded(self, text, comment):
		# ruamel breaks a folded line only after it passes best_width, so mark
		#   the breaks first. text that already holds line breaks or fold
		#   markers came from a FoldedScalarString and is written unchanged
		if '\n' not in text and '\a' not in text:
			text = _insert_folds(text, self.best_width - (self.indent or 0))
		super().write_folded(text, comment)

def use_yaml_folded_wrap(yaml, width=80):
	"""
	Write a string as a block scalar below its key when the line holding the
	key and the string would pass width columns, and wrap folded strings at
	width. A string without line breaks is written with ">-" and one with line
	breaks with "|". The loaded values are unchanged. The setting applies to
	every later dump with this YAML instance, such as the instance from
	get_yaml(base) used by documents, save_settings, and write_config.
	"""
	yaml.Emitter = FoldingEmitter
	yaml.width = width

def _decode_list_columns(cls, items):
	"""
	Replace the JSON strings that hold list[str] columns with lists, in place,
	so that a dump writes YAML sequences. A value that does not decode to a
	list is written as it is stored.
	"""
	for name in getattr(cls, '_list_columns', ()):
		value = items.get(name)
		if not isinstance(value, str):
			continue
		try:
			decoded = json.loads(value)
		except ValueError:
			continue
		if isinstance(decoded, list):
			items[name] = decoded
	return items

def _join_row_references(row, items):
	"""
	Return the items of a join table row with each foreign key column replaced
	by the reference a document uses for it, under the name of the linked
	table. The reference is the natural key the row was loaded with, or the
	natural key of the linked row in the session that holds this one. A foreign
	key that cannot be named either way is written as its id.
	"""
	by_column = {column: (name, target)
		for name, (column, target) in type(row)._fk_targets.items()}
	result = {}
	for key, value in items.items():
		if key not in by_column:
			result[key] = value
			continue
		name, target = by_column[key]
		result[name] = _join_row_reference(row, name, value, target)
	return result

def _join_row_reference(row, name, fk_value, target):
	"""
	Return the reference to write for one foreign key of a join table row.
	"""
	# a reference that has not been resolved replaces any foreign key
	pending = getattr(row, '_pending_refs', None) or {}
	if name in pending:
		return pending[name]
	session = object_session(row)
	target_cls = type(row).__tables__.get(target)
	if fk_value is not None and session is not None and \
			target_cls is not None:
		natural_key = get_natural_key(target_cls)
		# a dump only reads, so it does not flush pending changes
		with session.no_autoflush:
			linked = session.get(target_cls, fk_value)
		if linked is not None and natural_key is not None:
			linked_key = getattr(linked, natural_key)
			if linked_key is not None:
				return linked_key
	# outside a session the loaded name holds while the foreign key is the one
	#   it resolved to, including None for a reference that did not resolve
	loaded = getattr(row, '_loaded_refs', None) or {}
	resolved = getattr(row, '_resolved_ids', None) or {}
	if name in loaded and resolved.get(name) == fk_value:
		return loaded[name]
	return fk_value

def yaml_alchemy_serializer(obj):
	"""
	Serialize a YAMLAlchemy mapping recursively.
	Note that this is an option for removing the sqlalchemy_serializer
	dependency but it also coexists with it, as a method for preserving the
	column order.
	"""
	if TrussBaseRaw in type(obj).__mro__:
		items = dict([(key,yaml_alchemy_serializer(getattr(obj,key)))
			for key in obj.__table__.c.keys()])
		for key in type(obj).__annotations__.keys():
			items[key] = yaml_alchemy_serializer(getattr(obj,key))
		return _decode_list_columns(type(obj), items)
	else:
		return obj

### CLASSES

class YAMLAlchemy:
	yaml_tag = ''
	__tablename__: str
	# we retain an option to skip the sqlalchemy_serializer dependency, however
	#   note both options use the same column-order preserving to_yaml function
	use_serializer = True

	@classmethod
	def to_yaml(cls,representer,node):
		"""
		Serialize the outbound data.
		"""
		# note that we customize the serializer to use yaml_alchemy_serializer
		#   regardless of the use_serializer flag, so this option is somewhat
		#   arbitrary. we retain both options in case one is more robust
		if cls.use_serializer:
			# note the serializer is customized by serialize_types
			# to turn off the custom serializers, remove serialize_types below
			# note that SerializerMixin used with YAMLAlchemy provides to_dict
			# the stored JSON strings stay in to_dict and are decoded here
			cleaned = _decode_list_columns(cls, node.to_dict())
		else:
			# custom serializer maintains column order
			cleaned = yaml_alchemy_serializer(node)
		if getattr(cls, '_is_join_table', False):
			cleaned = _join_row_references(node, cleaned)
		# normalize keys to plain str because SQLAlchemy's quoted_name
		#   subclass (from join table columns) is not recognized by the
		#   YAML representer
		cleaned = {str(k): v for k, v in cleaned.items()}
		return representer.represent_mapping(cls.yaml_tag,cleaned)

	@classmethod
	def from_yaml(cls,constructor,node):  # noqa: C901
		# mapping nodes are constructed deep
		data = {}
		instance = None
		if isinstance(node,ruamel.yaml.nodes.MappingNode):
			data = ruamel.yaml.constructor.SafeConstructor.\
				construct_mapping(
					constructor,node,deep=True)
			try:
				# check for keys here because creating this class instance
				#   does not enforce that all of the keys are present, and we
				#   want to pass the exception on to lsp.py
				missing_keys = cls._columns_required - data.keys()
				if missing_keys:
					raise Exception(f'missing keys: {missing_keys}')
				null_required = {
					k for k in cls._columns_required & data.keys()
					if data[k] is None}
				if null_required:
					raise Exception(
						f'required keys have null values: '
						f'{null_required}')
				# check for list relationships assigned None
				from sqlalchemy import inspect as _sa_inspect
				try:
					_mapper = _sa_inspect(cls)
				except Exception as _e:
					_mapper = None
					logger.debug(f'from_yaml {cls.__name__}: '
						f'inspect failed: {_e}')
				if _mapper is not None:
					null_lists = {
						k for k in _mapper.relationships.keys()
						if k in data and data[k] is None}
					if null_lists:
						raise Exception(
							f'list keys have null values '
							f'(use an empty list [] instead): '
							f'{null_lists}')
					_vals = {k: v for k, v in _mapper.validators.items()}
					logger.debug(
						f'from_yaml {cls.__name__}: '
						f'mapper_validators={_vals} '
						f'data_keys={list(data.keys())}')
				# force mapper configuration and check init
				from sqlalchemy.orm import configure_mappers
				configure_mappers()
				_init = cls.__init__
				_init_closure = getattr(_init, '__closure__', None)
				_init_freevars = (getattr(getattr(_init, '__code__', None),
					'co_freevars', ()))
				_class_cell = None
				if _init_closure and '__class__' in _init_freevars:
					_idx = _init_freevars.index('__class__')
					_class_cell = _init_closure[_idx].cell_contents
				logger.debug(f'from_yaml {cls.__name__}.__init__={_init} '
					f'freevars={_init_freevars} '
					f'__class__cell={_class_cell} '
					f'is_cls={_class_cell is cls}')
				instance = cls(**data)
				instance._exception_report = None
			except Exception as exc:
				logger.info(
					f'caught exception when creating instance '
					f'({cls.__name__}): {exc}')
				# previously tried to log missing and extra columns but it is
				#   better to do this where the data is consumed over in lsp.py
				#     cols = set(cls.__table__.columns.keys())
				#     cols_extra = data.keys() - cols
				#     cols_missing = cols - data.keys()
				instance = YAMLAlchemyPlaceHolder(**data)
				instance._exception_report = dict(
					exception=exc,
					data=data)
				# bolster our placeholder with some information we need later
				# dev: note that this might be a bit clunky or inefficient
				instance._columns_required = cls._columns_required
				instance._columns_all = cls._columns_all
				# STI children have __tablename__ = None; fall back to
				#   the yaml_tag (without the leading !) for display
				tn = cls.__tablename__
				if tn is None:
					tag = getattr(cls, 'yaml_tag', None)
					if tag and tag.startswith('!'):
						tn = tag[1:]
				instance.__tablename__ = tn
			# store rows by table name
			cls.__rows__[cls].append(weakref.ref(instance))
			return instance

		elif isinstance(node,ruamel.yaml.nodes.SequenceNode):
			# note this was the site of a tricky error in which we forgot to use
			#   a constructor, and touched the third rail of YAML, the value
			#   attribute. this motivated a warning, namely that one should
			#   never unpack any YAML objects. do not use the value attribute.
			#   the serializer should be separate
			if hasattr(cls,'__table__') and cls._columns_all:
				raise ExceptionMissingTag(
					f'!{cls.__tablename__} expects a mapping but received '
					f'a sequence. check that the YAML uses key-value pairs '
					f'instead of a bare list')
			args = ruamel.yaml.constructor.SafeConstructor.construct_sequence(
				constructor,node,deep=True)
			instance = None
			try:
				instance = cls(*args)
				instance._exception_report = None
			except Exception:
				logger.error(f'cannot instantiate {args}')
				raise
			return instance

		# null values from tagged objects appear as null strings
		elif (isinstance(node,ruamel.yaml.nodes.ScalarNode) and
			node.value == ''):
			return cls()
		# if we are aleady a class instance, we pass through
		elif isinstance(node,cls):
			return node
		# we mark strings and other scalars when they are ingested so that we
		#   can send everything to a Dispatcher
		# note dynamic dispatch requires ignore
		elif isinstance(node,str):
			return cls(str=node)  # pyright: ignore[reportCallIssue]
		elif isinstance(node,float):
			return cls(float=node)  # pyright: ignore[reportCallIssue]
		elif isinstance(node,int):
			return cls(int=node)  # pyright: ignore[reportCallIssue]
		# sequence can come along too
		elif isinstance(node,typing.Sequence):
			return cls(*node)
		else:
			raise TypeError(f'unprepared to interpret type for {node}, '
				f'type is {type(node)}')

	@classmethod
	def get_required_columns(cls):
		"""
		Get required and all columns.
		"""
		required_columns = []
		columns_all = []
		for attr in cls.__table__.columns:
			if (not attr.nullable and
				not attr.primary_key and
				attr.default is None and
				attr.server_default is None and
				f'-{attr.name}' not in cls.serialize_rules):
				required_columns.append(attr.name)
			columns_all.append(attr.name)
		# cache the required columns
		cls._columns_required = set(required_columns)
		cls._columns_all = set(columns_all)
		# deprecated: return set(required_columns), set(columns_all)
		return

	def __getitem__(self,key):
		"""
		Overload this class to use square brackets for delve in the lsp.py
		functions that parse a hierarchical YAMLAlchemy document.
		"""
		return getattr(self,key)

class YAMLAlchemyPlaceHolder(dict):

	def __init__(self,*args,**kwargs):
		"""
		Placeholder for YAMLAlchemy objects that cannot be properly constructed
		so that they are still compatible with `lsp.py`.
		"""
		self._exception_report = None
		super().__init__(*args,**kwargs)

class ExceptionMissingTag(Exception):
	pass

class TrussBaseRaw(SerializerMixinSpecial, YAMLAlchemy):
	"""
	Programmatically define the classes that must be inherited with the
	DeclarativeBase to use YAMLAlchemy.
	"""
	# note that we renamed this from `TrussBase` after developing the much
	#   simpler schema.TrussBase version and we retain it just for posterity for
	#   use-cases that require model definition using the SQLAlchemy method
	#   instead of the domain-specific language from vineland.truss.schema

	# suppress type errors later
	metadata: Any = None

	# previously used the three-argument call to type to programmatically derive
	#   a class from SerializerMixin, YAMLAlchemy, and DeclarativeBase but this
	#   was clunky. instead, we inherit into a single class, TrussBaseRaw, to
	#   keep all of the features modular. YAMLAlchemy handles the YAML portions
	#   while TrussBaseRaw allows us to refer to YAMLAlchemy in serialize_types
	#   to use the sqlalchemy_serializer and also provides a method for tracking
	#   the classes that inherit TrussBaseRaw via DeclarativeBase and hence
	#   allow us to provide the get_instances method

	# you can override the built-in serializer and use your own. doing this is
	#   also equivalent to setting the use_serializer flag to False above. in
	#   both cases, we send nodes to yaml_alchemy_serializer to serialize them
	#   before output
	#     serialize_types = (
	#       (YAMLAlchemy, yaml_alchemy_serializer),)

	# general method for tracking class instances
	#   via: https://stackoverflow.com/a/328882
	# collect references to all instances. see __init_subclass__ below where
	#   we store the references to specific tables in our database, that is, the
	#   classes derived from DeclarativeBase via TrussBaseRaw, whereas the
	#   from_yaml function will track references to rows instead, organized by
	#   table in the __refs_by_table__ attribute, when those rows pass through
	#   from_yaml. note that using __init__ for this fails for various reasons
	# we store rows when they are created (formerly __refs_by_tables__) using
	#   the weakref method. you can access rows from the table instance or from
	#   the DeclarativeBase if you send a key
	__rows__: Any = defaultdict(list)
	# we store tables directly instead of using the weakref method
	__tables__ = {}  # type: ignore[var-annotated]

	def __init_subclass__(cls: Any, **kwargs):
		"""
		Link a SQLAlchemy Table with YAML.
		"""
		super().__init_subclass__(**kwargs)
		logger.debug(
			f"{cls.__name__} subclassed from {cls.__base__.__name__}")
		# use the per-schema YAML instance attached to the base
		y = getattr(cls, '_yaml', None)
		if y is None:
			return
		# use __dict__ to check for own __tablename__, not inherited from
		#   an STI parent. STI children share the parent's table and must
		#   not be treated as having their own __tablename__
		table_name = cls.__dict__.get('__tablename__',None)
		mapper_args = cls.__dict__.get('__mapper_args__',{})
		is_sti_child = (
			table_name is None and
			'polymorphic_identity' in mapper_args)
		is_abstract = getattr(cls,'_abstract',False)
		if is_sti_child:
			# STI child: no __tablename__ but has polymorphic_identity
			#   register a YAML tag derived from the identity
			identity = mapper_args['polymorphic_identity']
			cls.__tables__[identity] = cls
			cls.yaml_tag = f'!{identity}'
			def rep(self, data):
				return self.represent_scalar(
					self.yaml_tag,
					data.to_dict())
			y.representer.add_representer(cls, rep)
			y.register_class(cls)
			cls.get_required_columns()
		elif table_name is not None:
			# we store the tables directly instead of using the weakref method
			#   that we use for instances
			cls.__tables__[table_name] = cls
			cls.yaml_tag = f'!{table_name}'
			def rep(self, data):
				return self.represent_scalar(
					self.yaml_tag,
					data.to_dict())
			y.representer.add_representer(cls, rep)
			# skip YAML constructor registration for abstract STI parents
			#   so they cannot be directly instantiated from YAML
			if not is_abstract:
				y.register_class(cls)
			# compute the required columns for later, and attach them when we
			#   subclass. note that it causes problems to do this in a
			#   constructor, which is highly redundant anyway
			cls.get_required_columns()

	@classmethod
	def get_tables(cls,include_document=False,by_class_name=False):
		"""
		Return tables for this DeclarativeBase.
		Note that we exclude the automatically-added Document table used for
		interacting with the data in a truss document.
		"""
		# note that this was ported from the develop branch, hence the reference
		#   to the automatically-added document table below
		return dict([(k if not by_class_name else v.__name__,v)
			for k,v in cls.__tables__.items()
			if k != 'document' or include_document])

	@classprop
	def tables(cls):
		return cls.__tables__

	@classmethod
	def get_table(cls,key=None):
		"""
		Return a specific table from either the ORM class or the base.
		"""
		if key is None:
			return cls.__tables__[cls.__tablename__]
		else:
			return cls.__tables__[key]

	@classmethod
	def rows(cls):
		"""
		Return our rows, instances of the tables derived from DeclarativeBase.
		"""
		# note that we could use a generator here
		# note that we cannot turn this into a property without using an
		#   overcomplicated metaclass tactic
		result = []
		for inst_ref in cls.__rows__[cls]:
			inst = inst_ref()
			if inst is not None:
				# previously used a generator: yield inst
				result.append(inst)
		return result

	@property
	def serializable_keys(self):  # pyright: ignore[reportIncompatibleVariableOverride]  # noqa: E501
		"""
		Override the method for collecting keys so that we retain order.
		"""
		# dev: deprecated because we are overriding the Serializer class from
		#   sqlalchemy_serializer. we still need to explain why this was
		#   necessary and remove the unnecessary codes ...!!!
		from sqlalchemy import inspect as sql_inspect
		keys = self.__table__.c.keys()
		attrs = [a.key for a in sql_inspect(self).mapper.attrs]  # pyright: ignore[reportOptionalMemberAccess]  # noqa: E501
		keys_m = {i: ii for ii,i in enumerate(keys)}
		keys_out = sorted(attrs,
			key=lambda x: (keys_m.get(x, len(keys)), attrs.index(x)))
		logger.debug(f'outbound keys: {keys_out}')
		return keys_out

def get_natural_key(cls):
	"""
	Return the natural key column name for a truss ORM class.
	Checks _natural_key, then _unique_fields, then scans columns.
	"""
	if hasattr(cls, '_natural_key'):
		return cls._natural_key
	if hasattr(cls, '_unique_fields') and cls._unique_fields:
		return cls._unique_fields[0]
	for col in cls.__table__.columns:
		if col.unique and not col.primary_key:
			return col.name
	return None

### OPERATIONS
### functions that act on truss classes

def truss_base(cls, yaml=None):
	"""
	Merge SQLAlchemy and YAML.
	"""
	if DeclarativeBase in cls.__mro__:
		# preemptively avoiding unnecessary invocations of DeclarativeBase
		raise Exception('when using @truss_base, there is no need to derive '
			'from sqlalchemy.orm.DeclarativeBase')

	attrs_keys = ('_table_order',)
	# use the provided YAML instance or create a new per-schema instance so
	#   multiple schemas can register independent tags
	y = yaml if yaml is not None else make_isolated_yaml()
	def rep_list(self, data):
		return self.represent_sequence(u'tag:yaml.org,2002:seq',data)
	y.representer.add_representer(InstrumentedList, rep_list)
	attrs: Dict[str,Any] = dict([(k,cls.__dict__[k])
		for k in attrs_keys
		if k in cls.__dict__])
	attrs['_yaml'] = y
	# each base gets its own table and row registries so multiple schemas do not
	#   collide
	attrs['__tables__'] = {}
	attrs['__rows__'] = defaultdict(list)
	base_out = type("TrussBaseRaw",
		(DeclarativeBase, TrussBaseRaw,),
		attrs,)
	return base_out

@overload
def alchemy_session(
	Base: type[DeclarativeBase],
	*,
	skip_session: Literal[True],
	) -> AbstractContextManager[None]: ...

@overload
def alchemy_session(
	Base: type[DeclarativeBase],
	*,
	skip_session: Literal[False] = False,
	) -> AbstractContextManager[Session]: ...

@contextmanager
def alchemy_session(
	Base: type[DeclarativeBase],
	*,
	skip_session: bool = False,
	) -> Iterator[Session | None]:
	"""
	Context manager that creates an optional database session.
	"""
	try:
		if not skip_session:
			# doing this in a session is not strictly required
			engine = create_engine('sqlite:///:memory:',echo=False)
			Base.metadata.create_all(engine)
			session = Session(engine,expire_on_commit=False)
			yield session
		else:
			yield None
	except sqlalchemy_exc.SQLAlchemyError as e:
		if os.environ.get('VINELAND_DEBUG'):
			raise
		raise Exception(str(e)) from None
	finally:
		pass

### DOCUMENT

def make_truss_document(Base):  # noqa: C901
	"""
	Automatically annotate a schema so it can be used in a document.
	"""
	# resolve TrussBase wrapper to the real SQLAlchemy DeclarativeBase when
	#   using the schema DSL with lazy finalization
	if hasattr(Base, '_finalize'):
		Base._finalize()
	if hasattr(Base, '_real_base') and Base._real_base is not None:
		Base = Base._real_base
	# use the per-schema YAML instance
	y = get_yaml(Base)
	tables = Base.__tables__
	if 'document' in tables:
		raise AssertionError('collision on the table named "document"')

	# assemble a list of tables
	tables = {}
	for table_name,cls in Base.__tables__.items():
		tables[table_name] = cls
	# we also include join tables defined by sqlalchemy.Table. the set
	#   difference is sorted so that the join classes, and the tag lists
	#   written from them, come out in the same order on every run
	tables_reflected = sorted(
		Base.metadata.tables.keys() - Base.__tables__.keys())

	# create ORM classes for each reflected table which tables are created with
	#   the Base.metaata argument
	for table_name in tables_reflected:
		if table_name in tables:
			raise AssertionError(
				'table name collision in __tables__ versus Base.metadata, '
				f'table_name={table_name}')
		table = Base.metadata.tables[table_name]
		# convert underscores to snake case
		table_name_alt = ''.join([i.title() for i in table_name.split('_')])
		attrs = {
			'__table__':table,
			'__tablename__':table_name,}
		cls = type(table_name_alt, (Base,), attrs)
		# mark this as a join table and compute FK targets for string ref
		#   resolution. for article_tag this produces _fk_targets =
		#   {'article': ('article_id', 'article'), 'tag': ('tag_id', 'tag')}
		cls._is_join_table = True
		cls._fk_targets = {}
		for col in table.columns:
			if col.name in ('id', 'document_id'):
				continue
			for fk in col.foreign_keys:
				target_table = fk.column.table.name
				base_name = col.name.removesuffix('_id')
				cls._fk_targets[base_name] = (col.name, target_table)
		# join tables have no user-facing required columns because the FK
		#   columns are resolved automatically from string references
		cls._columns_required = set()
		# attach a custom from_yaml that handles string references by
		#   storing them as pending refs for later resolution
		def _make_join_from_yaml(_join_cls):
			@classmethod
			def from_yaml(cls, constructor, node):
				data = {}
				instance = None
				if isinstance(node, ruamel.yaml.nodes.MappingNode):
					data = ruamel.yaml.constructor.SafeConstructor.\
						construct_mapping(constructor, node, deep=True)
					try:
						pending = {}
						cleaned = {}
						for key, val in data.items():
							if (key in cls._fk_targets and
								isinstance(val, str)):
								fk_col, _ = cls._fk_targets[key]
								pending[key] = val
								cleaned[fk_col] = None
							elif (key in cls._fk_targets and
								isinstance(val, int)):
								fk_col, _ = cls._fk_targets[key]
								cleaned[fk_col] = val
							else:
								cleaned[key] = val
						instance = cls(**cleaned)
						instance._pending_refs = pending
						# a dump writes these names after they are resolved
						instance._loaded_refs = dict(pending)
						instance._resolved_ids = {}
						instance._exception_report = None
					except Exception as exc:
						logger.info(
							f'caught exception when creating join table '
							f'instance ({cls.__name__}): {exc}')
						instance = YAMLAlchemyPlaceHolder(**data)
						instance._exception_report = dict(
							exception=exc,
							data=data)
						instance._columns_required = cls._columns_required
						instance._columns_all = cls._columns_all
						instance.__tablename__ = cls.__tablename__
					cls.__rows__[cls].append(weakref.ref(instance))
					return instance
			return from_yaml
		cls.from_yaml = _make_join_from_yaml(cls)
		# re-register the YAML constructor because __init_subclass__
		#   registered the parent from_yaml before we overrode it
		y.register_class(cls)
		tables[table_name] = cls
		# register in __tables__ explicitly because type() bypasses the
		#   DeclarativeAttributeIntercept metaclass so __init_subclass__
		#   does not fire for join table classes
		Base.__tables__[table_name] = cls

	# apply order to the root-level tables in the document
	table_order = dict([(i,ii)
		for ii,i in enumerate(Base.__dict__.get('_table_order',[]))])
	tables_keys = sorted(tables.keys(),
		key=lambda x: table_order.get(x,len(table_order)))

	# prepare document attributes to link the document to lists of tables.
	#   the relationships are attached after the class exists, see below
	attrs = {
		'__annotations__':{},
		'__tablename__':'document',
		'id':mapped_column(Integer, primary_key=True),}
	# attach serialize rules
	# ...!!! explain the dot syntax
	serialize_rules: tuple[str, ...] = ('-id',)
	for table_name in tables_keys:
		# omit items not included in the document order from _table_order
		if table_order and table_order.get(table_name,None) is None:
			continue
		# include this table in serialize rules
		serialize_rules = tuple(list(serialize_rules) +
			[f'-{table_name}.document'])
	# attach serialize rules at the end
	attrs['serialize_rules'] = serialize_rules  # pyright: ignore[reportArgumentType]  # noqa: E501

	# the document link is two one-directional relationships rather than a
	#   back-populated pair. a table mapper may already be configured when
	#   this runs, which happens as soon as any row of the base has been
	#   instantiated or loaded, for example when a program resolves its
	#   settings before generating editor files. adding a property to a
	#   configured mapper initializes it at once, and a back-populated
	#   relationship then looks up its counterpart, which cannot exist yet
	#   for every table at the same time. without back_populates each side
	#   initializes on its own, and overlaps declares that both write the
	#   same foreign key so SQLAlchemy does not warn. the foreign key
	#   columns go on first so a relationship that initializes immediately
	#   finds its column

	# reformulate tables for a truss YAML document
	for table_name in tables_keys:
		cls = tables[table_name]
		serialize_rules_prev = list(getattr(cls, 'serialize_rules', []))
		serialize_rules_out = tuple(list(serialize_rules_prev) +
			['-id','-document','-document_id',])
		setattr(cls, "serialize_rules",serialize_rules_out)
		# omit items not included in the document order from _table_order
		if table_order and table_order.get(table_name,None) is None:
			continue
		document_id: Mapped[int] = mapped_column(
			ForeignKey("document.id"))
		setattr(cls, "document_id", document_id)

	# create the document table
	Document = type('Document',(Base,YAMLAlchemy,),attrs)

	for table_name in tables_keys:
		cls = tables[table_name]
		# omit items not included in the document order from _table_order
		if table_order and table_order.get(table_name,None) is None:
			continue
		# collect the table name
		table_name = getattr(cls,'__tablename__',None)
		if table_name is None:
			table_name = getattr(cls,'fullname',None)
		if table_name is None:
			raise AssertionError(f'cannot get the tablename from cls: {cls}')
		# the document owns its rows, so adding a document to a session
		#   cascades to every row it lists
		this_list = relationship(cls,
			cascade="all, delete-orphan",
			overlaps="document",)
		setattr(Document, table_name, this_list)
		# the serializers read the relationships to write from the class
		#   annotations, and a relationship attached after the class exists is
		#   not recorded there
		Document.__annotations__[table_name] = \
			Mapped[typing.List[typing.ForwardRef(cls.__name__)]]
		# link this table up to the document. the row side does not cascade
		#   back to the document, a critical feature that ensures that when
		#   loading a document, the recursive formulation of relationships
		#   across objects does not lead a database error in one row, for
		#   example a non-unique name, to appear for every other object of
		#   the same type. note that we originally solved this error in
		#   lsp.py by simply "stripping all relationships". since the
		#   creation of a document is an entirely automated process, it makes
		#   sense to simply prevent the cascade here so that both adding
		#   items to the database or using lsp.py produce errors just in
		#   time, essentially only for the first object to violate the rule
		# dev: in the future we might want to write a function that strips
		#   all document relationships from inside the database after
		#   loading it, since the YAML file is really just a prosthetic or
		#   an interface for working with data
		document: Mapped[Document] = relationship(Document,
			cascade="merge",
			overlaps=table_name,)
		setattr(cls, "document", document)
