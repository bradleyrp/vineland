#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Schema DSL for Vineland Truss.

Generates full SQLAlchemy models from simple annotated Python classes.
Output is compatible with the existing truss and associated LSP features.

Usage::

	from vineland.truss.schema import TrussBase, Unique, MaxLen
	from typing import Annotated
	import datetime as dt

	class Base(TrussBase):
		pass

	class Author(Base):
		name: Annotated[str, Unique, MaxLen(120)]
		article: list["Article"]
"""

# note this feature via anthropic opus 4.5 via claude code

import json
import sys
import datetime as dt
import typing
from typing import (
	Any, List, dataclass_transform, get_origin, get_args, Annotated,)

from sqlalchemy import Column
from sqlalchemy import Boolean
from sqlalchemy import Date
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.orm import validates

from vineland import datastore
from vineland.truss.truss import get_yaml

from vineland.truss.truss import truss_base
from vineland.truss.validate import (
	CatalogYAML, make_yaml_validator, collect_errors, format_errors)

# -- marker types for column constraints --

class _UniqueMeta(type):
	"""Metaclass so Unique can be used as a bare sentinel in Annotated."""
	pass

class Unique(metaclass=_UniqueMeta):
	"""Marker: maps to unique=True on the column."""
	pass

class MaxLen:
	"""Marker: carries a length, maps to String(n)."""
	__slots__ = ('length',)
	def __init__(self, length: int):
		self.length = length

class RefList:
	"""Marker: field contains string references to another table's column.
	In raw YAML, this is a list[str]. The pre-processor resolves these
	to proper object references in the mature document."""
	__slots__ = ('key_field',)
	def __init__(self, key_field: str):
		self.key_field = key_field  # e.g. "t" for Task.t

# -- type mapping --

_TYPE_MAP = {
	str: String,
	int: Integer,
	float: Float,
	bool: Boolean,
}

def _snake_case(name: str) -> str:
	"""Convert CamelCase to snake_case."""
	out = []
	for i, ch in enumerate(name):
		if ch.isupper() and i > 0:
			out.append('_')
		out.append(ch.lower())
	return ''.join(out)

def _is_forward_ref(tp) -> bool:
	"""Check if a type is a forward reference (string annotation)."""
	return isinstance(tp, (str, typing.ForwardRef))

def _get_ref_name(tp) -> str:
	"""Extract the class name from a forward reference."""
	if isinstance(tp, str):
		return tp
	if isinstance(tp, typing.ForwardRef):
		return tp.__forward_arg__
	return tp.__name__

def _resolve_annotation(ann):
	"""
	Parse an annotation into (base_type, markers).
	Handles plain types, Annotated[type, ...], list["X"], and "ClassName".
	Returns (base_type, list_of_markers).
	"""
	markers = []
	# unwrap Annotated
	origin = get_origin(ann)
	if origin is Annotated:
		args = get_args(ann)
		base = args[0]
		markers = list(args[1:])
		return base, markers
	return ann, markers

def _classify_field(ann):
	"""
	Classify a field annotation.
	Returns one of:
	  ('column', base_type, markers)
	  ('rel_list', ref_name)	 -- list["ClassName"]
	  ('rel_single', ref_name)   -- "ClassName" or ForwardRef
	"""
	base, markers = _resolve_annotation(ann)

	# check for list[X] (1-M or M-N)
	origin = get_origin(base)
	if origin is list:
		args = get_args(base)
		if args and _is_forward_ref(args[0]):
			return ('rel_list', _get_ref_name(args[0]))
		# list[str] or other scalar list → column with JSON serialization
		if args and not _is_forward_ref(args[0]):
			return ('column', base, markers)

	# check for forward reference (FK, many-to-one)
	if _is_forward_ref(base):
		return ('rel_single', _get_ref_name(base))

	# otherwise it is a column
	return ('column', base, markers)

class Schema:
	"""
	DSL for generating SQLAlchemy models compatible with Vineland Truss.

	Usage::

		schema = Schema(table_order=['author', 'tag', 'article_tag'])

		class Base(schema.Model):
			pass

		@schema.table
		class Author:
			name: Annotated[str, Unique, MaxLen(120)]
			article: list["Article"]

		# Base lazily finalizes on first attribute access, or you
		#   can call schema.base() explicitly if preferred
	"""

	def __init__(self, *, table_order: List[str] | None = None):
		self._table_order = table_order or []
		self._blueprints: list = []
		self._blueprint_map: dict = {}
		self._model_map: dict = {}
		self._custom_tags: list[tuple[str, str]] = []
		self._finalized_base = None
		# create a base class suitable for subclassing that lazily
		#   finalizes the schema on first attribute access
		schema_ref = self
		class _LazyBaseMeta(type):
			def __getattr__(cls, name):
				real = schema_ref._ensure_base()
				return getattr(real, name)
		self.Model = _LazyBaseMeta('SchemaModel', (), {})

	def _ensure_base(self):
		"""finalize the schema on first use and cache the result."""
		if self._finalized_base is None:
			self._finalized_base = self.base()
		return self._finalized_base

	@property
	def tags(self):
		"""return the yaml tags implied by registered tables and custom tags."""
		tags = [f'!{bp.__dict__.get("__tablename__", _snake_case(bp.__name__))}'
			for bp in self._blueprints]
		tags.extend(tag for tag, _ in self._custom_tags)
		return tags

	@property
	def yaml_custom_tags(self):
		"""return tags formatted for the LSP-yaml customTags setting.
		  schema-derived tags use the mapping type. custom tags carry
		  their own type."""
		tags = [
			f'!{bp.__dict__.get("__tablename__", _snake_case(bp.__name__))}'
			f' mapping'
			for bp in self._blueprints]
		tags.extend(f'{tag} {yaml_type}'
			for tag, yaml_type in self._custom_tags)
		return tags

	def register_tag(self, tag: str, yaml_type: str = 'mapping'):
		"""register a custom yaml tag with this schema."""
		if not tag.startswith('!'):
			tag = f'!{tag}'
		self._custom_tags.append((tag, yaml_type))

	@dataclass_transform()
	def table(self, cls):
		"""
		Decorator that stores the original class as a blueprint.
		Returns the class with a guarded __new__ that raises until
		  schema.base() is called, then delegates to the real model.
		"""
		schema_ref = self
		name = cls.__name__
		def _guard_new(cls, *args, **kwargs):
			model = schema_ref._model_map.get(name)
			if model is not None:
				return model(*args, **kwargs)
			raise RuntimeError(
				f"{name} cannot be instantiated before schema.base() is called")
		cls.__new__ = _guard_new
		self._blueprints.append(cls)
		self._blueprint_map[name] = cls
		return cls

	def base(self):  # noqa: C901
		"""
		Generate all SQLAlchemy models and return a truss-compatible Base.
		"""
		# phase 1: Create Base via truss_base
		base_attrs = {}
		if self._table_order:
			base_attrs['_table_order'] = self._table_order
		BaseDef = type('Base', (), base_attrs)
		Base = truss_base(BaseDef)

		# phase 2: Classify annotations for each blueprint
		blueprints_info = {}
		for bp in self._blueprints:
			table_name = bp.__dict__.get(
				'__tablename__', _snake_case(bp.__name__))
			# get annotations from the class dict directly to preserve
			# forward references as strings
			annotations = (bp.__annotations__.copy()
				if hasattr(bp, '__annotations__') else {})
			defaults = {}
			for key in annotations:
				if hasattr(bp, key):
					defaults[key] = getattr(bp, key)

			columns = {}
			rel_lists = {}
			rel_singles = {}

			for field_name, ann in annotations.items():
				classified = _classify_field(ann)
				if classified[0] == 'column':
					_, base_type, markers = classified
					has_default = field_name in defaults
					columns[field_name] = (base_type, markers, has_default,
						defaults.get(field_name))
				elif classified[0] == 'rel_list':
					rel_lists[field_name] = classified[1]
				elif classified[0] == 'rel_single':
					rel_singles[field_name] = classified[1]

			blueprints_info[bp.__name__] = dict(
				cls=bp,
				table_name=table_name,
				columns=columns,
				rel_lists=rel_lists,
				rel_singles=rel_singles,
			)

		# phase 3: match relationship pairs
		# build a lookup: class_name -> blueprint_info
		by_class = blueprints_info
		# Build reverse lookup: class_name -> table_name
		class_to_table = {name: info['table_name']
			for name, info in by_class.items()}

		# track relationships we have processed
		# (owner_class, owner_field, child_class, child_field)
		one_to_many = []
		# (classA, fieldA, classB, fieldB)
		many_to_many = []
		# auto fk: list ref with no back-reference on the other side
		# (owner_class, owner_field, child_class)
		auto_fk = []

		processed_pairs = set()

		for class_name, info in by_class.items():
			for field_name, ref_name in info['rel_lists'].items():
				pair_key = tuple(sorted([(class_name, field_name),
					(ref_name, '')]))
				if pair_key in processed_pairs:
					continue

				ref_info = by_class.get(ref_name)
				if ref_info is None:
					continue

				# check if ref_name has a back-reference to class_name
				# look for a rel_single pointing back
				back_single = None
				for rf, rt in ref_info['rel_singles'].items():
					if rt == class_name:
						back_single = rf
						break

				# look for a rel_list pointing back (M-N)
				back_list = None
				for rf, rt in ref_info['rel_lists'].items():
					if rt == class_name:
						back_list = rf
						break

				if back_single is not None:
					# 1-M: class_name owns ref_name
					one_to_many.append(
						(class_name, field_name, ref_name, back_single))
					pair_key2 = tuple(sorted([(class_name, field_name),
						(ref_name, back_single)]))
					processed_pairs.add(pair_key2)
				elif back_list is not None:
					# M-N
					many_to_many.append(
						(class_name, field_name, ref_name, back_list))
					pair_key2 = tuple(sorted([(class_name, field_name),
						(ref_name, back_list)]))
					processed_pairs.add(pair_key2)
				else:
					# 1-M with auto FK
					auto_fk.append((class_name, field_name, ref_name))

				processed_pairs.add(pair_key)

		# phase 4: Create join tables for M-N pairs
		join_tables = {}
		for classA, fieldA, classB, fieldB in many_to_many:
			tableA = class_to_table[classA]
			tableB = class_to_table[classB]
			# alphabetical naming
			names_sorted = sorted([tableA, tableB])
			join_name = '_'.join(names_sorted)
			if join_name not in join_tables:
				join_tables[join_name] = (tableA, tableB)

		# create actual Table objects after Base exists
		join_table_objs = {}
		for join_name, (tA, tB) in join_tables.items():
			join_table_objs[join_name] = Table(
				join_name,
				Base.metadata,
				Column(f"{tA}_id", ForeignKey(f"{tA}.id"), primary_key=True),
				Column(f"{tB}_id", ForeignKey(f"{tB}.id"), primary_key=True),
			)

		# phase 5: Build attrs and create classes
		# collect rel_single fields that are back-references of one-to-many
		#   pairs so we can exclude them from serialization while keeping
		#   standalone many-to-one fields visible
		matched_back_singles = set()
		for _, _, ref_name, back_field in one_to_many:
			matched_back_singles.add((ref_name, back_field))

		created_classes = {}

		for bp in self._blueprints:
			class_name = bp.__name__
			info = by_class[class_name]
			table_name = info['table_name']

			attrs: dict[str, Any] = {
				'__tablename__': table_name,
				'__annotations__': {},
			}

			# primary key
			attrs['id'] = mapped_column(primary_key=True, autoincrement=True)
			attrs['__annotations__']['id'] = Mapped[int]

			# columns
			for col_name, (base_type, markers, has_default, default_val) \
				in info['columns'].items():
				col_kwargs: dict[str, Any] = {}
				col_args = []

				# determine nullable
				nullable = has_default and default_val is None
				col_kwargs['nullable'] = nullable

				# process markers
				is_unique = False
				max_len = None
				for marker in markers:
					if marker is Unique or (isinstance(marker, type) and
						issubclass(marker, Unique)):
						is_unique = True
					elif isinstance(marker, MaxLen):
						max_len = marker.length

				if is_unique:
					col_kwargs['unique'] = True

				# handle list[str] as JSON-serialized String column
				is_list_str = (get_origin(base_type) is list and
					get_args(base_type) and
					get_args(base_type)[0] is str)

				if is_list_str:
					col_args.append(String)
					col_kwargs['nullable'] = True
					if not has_default:
						col_kwargs['default'] = '[]'
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[str]
				# determine SQLAlchemy type
				elif base_type == dt.datetime:
					col_args.append(DateTime(timezone=True))
					if nullable:
						col_kwargs['default'] = dt.datetime.utcnow
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[base_type]
				elif base_type == dt.date:
					col_args.append(Date())
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[base_type]
				elif base_type in _TYPE_MAP:
					sa_type = _TYPE_MAP[base_type]
					if max_len is not None and sa_type is String:
						col_args.append(String(max_len))
					elif sa_type is String:
						col_args.append(String)
					else:
						col_args.append(sa_type)
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[base_type]
				else:
					col_args.append(String)
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[base_type]

			# FK columns for rel_single (many-to-one)
			for field_name, ref_name in info['rel_singles'].items():
				ref_table = class_to_table.get(ref_name, _snake_case(ref_name))
				fk_col_name = f'{field_name}_id'
				attrs[fk_col_name] = mapped_column(
					ForeignKey(f"{ref_table}.id"), nullable=True)
				attrs['__annotations__'][fk_col_name] = Mapped[int]

			# serialize_rules
			serialize_rules = ['-id']

			# FK fields (many-to-one): exclude only back-references that are
			#   the child side of a matched one-to-many pair. standalone
			#   many-to-one fields are kept for serialization
			for field_name in info['rel_singles']:
				if (class_name, field_name) in matched_back_singles:
					serialize_rules.append(f'-{field_name}')
				# always exclude the raw FK column
				serialize_rules.append(f'-{field_name}_id')

			# M-N list fields: exclude
			for classA, fieldA, classB, fieldB in many_to_many:
				if classA == class_name:
					serialize_rules.append(f'-{fieldA}')
				elif classB == class_name:
					serialize_rules.append(f'-{fieldB}')

			attrs['serialize_rules'] = tuple(serialize_rules)

			# list[str] ref metadata (for pre-processor)
			ref_list_fields = {}
			for col_name, (base_type, markers, has_default, default_val) \
				in info['columns'].items():
				for marker in markers:
					if isinstance(marker, RefList):
						ref_list_fields[col_name] = marker.key_field
			if ref_list_fields:
				attrs['_ref_list_fields'] = ref_list_fields

			# unique field names (for query-first upsert)
			unique_fields = []
			for col_name, (base_type, markers, has_default, default_val) \
				in info['columns'].items():
				for marker in markers:
					if marker is Unique or (isinstance(marker, type) and
						issubclass(marker, Unique)):
						unique_fields.append(col_name)
			if unique_fields:
				attrs['_unique_fields'] = unique_fields

			# JSON validators for list[str] fields (phase 6a)
			for col_name, (base_type, markers, has_default, default_val) \
				in info['columns'].items():
				is_list_str = (get_origin(base_type) is list and
					get_args(base_type) and
					get_args(base_type)[0] is str)
				if is_list_str:
					def _make_json_validator(name):
						@validates(name)
						def _validator(self, key, value):
							if isinstance(value, list):
								return json.dumps(value)
							if isinstance(value, str):
								return value
							if value is None:
								return '[]'
							return json.dumps(list(value))
						_validator.__name__ = f'validates_{name}'
						return _validator
					attrs[f'validates_{col_name}'] = \
						_make_json_validator(col_name)

			# datetime validators (phase 6)
			for col_name, (base_type, markers, has_default, default_val) \
				in info['columns'].items():
				if base_type == dt.datetime:
					# create validator function
					def _make_validator(name):
						@validates(name)
						def _validator(self, key, value):
							try:
								return dt.datetime.strptime(
									value, '%Y-%m-%d %H:%M:%S')
							except Exception:
								return value
						_validator.__name__ = f'validates_{name}'
						return _validator
					attrs[f'validates_{col_name}'] = _make_validator(col_name)
				elif base_type == dt.date:
					def _make_date_validator(name):
						@validates(name)
						def _validator(self, key, value):
							try:
								return dt.datetime.strptime(
									value, '%Y-%m-%d').date()
							except Exception:
								return value
						_validator.__name__ = f'validates_{name}'
						return _validator
					attrs[f'validates_{col_name}'] = \
						_make_date_validator(col_name)

			# copy user-defined methods and class attributes from the
			#   blueprint. this preserves @validates decorators, custom
			#   methods, and overrides for auto-generated attributes like
			#   serialize_rules
			for attr_name, val in bp.__dict__.items():
				if attr_name.startswith('__') and attr_name != '__tablename__':
					continue
				if attr_name in getattr(bp, '__annotations__', {}):
					continue
				attrs[attr_name] = val

			# create the class via type()
			new_cls = type(class_name, (Base,), attrs)
			created_classes[class_name] = new_cls
			self._model_map[class_name] = new_cls

			# rebind the original blueprint name in its defining module
			#   so the decorated class becomes the SQLAlchemy model
			module = sys.modules.get(bp.__module__)
			if module is not None:
				setattr(module, class_name, new_cls)

		# now add relationships (after all classes exist for forward refs)
		for classA, fieldA, classB, fieldB in one_to_many:
			clsA = created_classes[classA]
			clsB = created_classes[classB]
			# owner side: list relationship with cascade
			rel_owner = relationship(
				classB,
				back_populates=fieldB,
				cascade="all, delete-orphan",)
			setattr(clsA, fieldA, rel_owner)
			clsA.__annotations__[fieldA] = \
				Mapped[list[typing.ForwardRef(classB)]]
			# child side: single relationship
			rel_child = relationship(
				classA,
				back_populates=fieldA,)
			setattr(clsB, fieldB, rel_child)
			clsB.__annotations__[fieldB] = Mapped[typing.ForwardRef(classA)]

		for owner_class, owner_field, child_class in auto_fk:
			clsOwner = created_classes[owner_class]
			clsChild = created_classes[child_class]
			child_table = class_to_table[child_class]  # noqa: F841
			owner_table = class_to_table[owner_class]
			# auto-generate FK on child
			fk_col_name = f'{_snake_case(owner_class)}_id'
			if not hasattr(clsChild, fk_col_name):
				fk_col = mapped_column(
					ForeignKey(f"{owner_table}.id"), nullable=True)
				setattr(clsChild, fk_col_name, fk_col)
				clsChild.__annotations__[fk_col_name] = Mapped[int]
			# owner side
			rel_owner = relationship(
				child_class,
				back_populates=_snake_case(owner_class),
				cascade="all, delete-orphan",)
			setattr(clsOwner, owner_field, rel_owner)
			clsOwner.__annotations__[owner_field] = Mapped[
				list[typing.ForwardRef(child_class)]]
			# child side
			rel_child = relationship(
				owner_class,
				back_populates=owner_field,)
			setattr(clsChild, _snake_case(owner_class), rel_child)
			clsChild.__annotations__[_snake_case(owner_class)] = Mapped[
				typing.ForwardRef(owner_class)]
			# exclude auto-generated back-reference and FK from serialization
			#   so the child does not duplicate the parent relationship that
			#   is already implicit from nesting
			back_ref_name = _snake_case(owner_class)
			prev_rules = list(clsChild.serialize_rules)
			prev_rules.append(f'-{back_ref_name}')
			prev_rules.append(f'-{fk_col_name}')
			clsChild.serialize_rules = tuple(prev_rules)

		for classA, fieldA, classB, fieldB in many_to_many:
			tableA = class_to_table[classA]
			tableB = class_to_table[classB]
			names_sorted = sorted([tableA, tableB])
			join_name = '_'.join(names_sorted)
			join_tbl = join_table_objs[join_name]

			clsA = created_classes[classA]
			clsB = created_classes[classB]
			# A side
			relA = relationship(
				classB,
				secondary=join_tbl,
				back_populates=fieldB,)
			setattr(clsA, fieldA, relA)
			clsA.__annotations__[fieldA] = Mapped[
				list[typing.ForwardRef(classB)]]
			# B side
			relB = relationship(
				classA,
				secondary=join_tbl,
				back_populates=fieldA,)
			setattr(clsB, fieldB, relB)
			clsB.__annotations__[fieldB] = Mapped[
				list[typing.ForwardRef(classA)]]

		# standalone rel_single fields (many-to-one with no back-reference)
		#   the FK column is already created in phase 5 but the relationship
		#   attribute is missing, so the constructor rejects the keyword
		matched_singles = set()
		for classA, fieldA, classB, fieldB in one_to_many:
			matched_singles.add((classB, fieldB))
		for class_name, info in by_class.items():
			for field_name, ref_name in info['rel_singles'].items():
				if (class_name, field_name) in matched_singles:
					continue
				cls = created_classes[class_name]
				rel = relationship(ref_name)
				setattr(cls, field_name, rel)
				cls.__annotations__[field_name] = Mapped[
					typing.ForwardRef(ref_name)]

		# phase 7: return Base
		return Base

@dataclass_transform()
class _TrussBaseMeta(type):
	"""
	Metaclass that auto-registers subclasses as table blueprints and
	  lazily finalizes the SQLAlchemy base on attribute access.
	"""

	def __init__(cls, name, bases, namespace):
		super().__init__(name, bases, namespace)
		if not bases:
			# TrussBase itself — mark it as the library base
			cls._is_truss_lib_base = True
			return
		# direct subclass of TrussBase is the root (schema owner)
		is_root = any(
			'_is_truss_lib_base' in b.__dict__ for b in bases)
		if is_root:
			table_order = namespace.get('_table_order', [])
			cls._schema = Schema(table_order=table_order)
			cls._real_base = None
		else:
			# table subclass — find the root, register as a blueprint,
			#   and install a __new__ that auto-finalizes on first
			#   instantiation
			root = None
			for b in bases:
				if hasattr(b, '_schema'):
					root = b
					break
			if root is None:
				return
			root._schema.table(cls)
			original_name = name
			def _auto_new(_inner_cls, *args, **kwargs):
				root._finalize()
				model = root._schema._model_map.get(original_name)
				if model is not None:
					return model(*args, **kwargs)
				raise RuntimeError(
					f"{original_name} cannot be instantiated")
			cls.__new__ = _auto_new
			# eagerly register a placeholder yaml constructor for this
			#   tag so that yaml.load() triggers finalization on demand
			#   without requiring an explicit call to base()
			tag = f'!{namespace.get("__tablename__", _snake_case(name))}'
			_root_ref = root
			_name_ref = original_name
			def _placeholder_constructor(constructor, node,
				_root=_root_ref, _tag=tag, _name=_name_ref):
				_root._finalize()
				model = _root._schema._model_map.get(_name)
				if model is not None:
					return model.from_yaml(constructor, node)
				raise RuntimeError(
					f"{_name} has no finalized model")
			get_yaml().Constructor.add_constructor(
				tag, _placeholder_constructor)

	def _finalize(cls):
		"""generate the real SQLAlchemy base from collected blueprints."""
		if cls._real_base is None:
			cls._real_base = cls._schema.base()
		return cls._real_base

	def __getattr__(cls, name):
		if name in ('_schema', '_real_base'):
			raise AttributeError(name)
		# only proxy attribute access for root bases, not table subclasses
		if '_schema' not in cls.__dict__:
			raise AttributeError(name)
		real = cls._finalize()
		return getattr(real, name)

class TrussBase(metaclass=_TrussBaseMeta):
	"""
	Base class for the truss schema DSL.
	Tables are registered by subclassing a TrussBase subclass.

	Usage::

		class Base(TrussBase):
			pass

		class Author(Base):
			name: Annotated[str, Unique, MaxLen(120)]
			article: list["Article"]
	"""
	pass

def truss_load(filename,base,use_lock=False):
	"""
	Supervised loading of truss objects. Validates the loaded document
	against the schema and raises with a formatted error message when
	there are missing or invalid keys.
	"""
	opener = datastore if use_lock else open
	yaml = get_yaml()
	yaml_validator = make_yaml_validator(base)
	with opener(filename) as fp:
		text = fp.read()
	data = yaml.load(text)
	data_raw = yaml_validator.load(text)
	catalog = CatalogYAML(raw=data_raw,alt=data)
	errors = collect_errors(catalog,base)
	if errors:
		raise ValueError(format_errors(errors))
	return data

def truss_loads(text,base):
	"""
	Supervised loading of truss objects from a YAML string. Validates the
	document against the schema and raises with a formatted error message
	when there are missing or invalid keys.
	"""
	yaml = get_yaml()
	yaml_validator = make_yaml_validator(base)
	data = yaml.load(text)
	data_raw = yaml_validator.load(text)
	catalog = CatalogYAML(raw=data_raw,alt=data)
	errors = collect_errors(catalog,base)
	if errors:
		raise ValueError(format_errors(errors))
	return data
