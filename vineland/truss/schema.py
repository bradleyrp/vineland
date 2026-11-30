#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Schema domain-specific language (DSL) for Vineland Truss.

Generates full SQLAlchemy models from simple annotated Python classes.
Output is compatible with the existing truss and associated LSP features.

Usage:
	from vineland.truss.schema import TrussBase, Unique, MaxLen
	from typing import Annotated
	import datetime as dt
	class Base(TrussBase):
		pass
	class Author(Base):
		name: Annotated[str, Unique, MaxLen(120)]
		article: list["Article"]
"""

# ATTRIBUTION: via anthropic claude code opus 4.6. this code had significant
#   contributions from AI. the history of this feature is that the author
#   started the project with the so-called raw schema, which required a much
#   more laborious definition of the schema in pure SQLAlchemy that used
#   inheritance to add YAML features. adding the DSL was nearly cost-free with
#   AI tools and is a decisive part of the project, since it performs this
#   tedious mapping automatically, in the style of sprawling FOSS projects like
#   Django or Flask. see truss/README.md for more detail

import re
import json
import os
import sys
import datetime as dt
import typing
from pathlib import PurePath
from typing import Any
from typing import List
from typing import dataclass_transform
from typing import get_origin
from typing import get_args
from typing import Annotated
from typing import Callable
from typing import TypeVar

from ruamel.yaml import YAML
from sqlalchemy import Column
from sqlalchemy import Boolean
from sqlalchemy import Date
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy import TypeDecorator
from sqlalchemy import event
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.orm import validates

from vineland.truss.truss import get_yaml
from vineland.truss.truss import make_isolated_yaml
from vineland.truss.truss import truss_base
from vineland.truss.validate import format_errors
from vineland.truss.validate import validate_document
from vineland.truss.validate import known_tags_for

import logging
logger = logging.getLogger(__name__)

# marker types for column constraints

class _UniqueMeta(type):
	"""
	Metaclass so Unique can be used as a bare sentinel in Annotated.
	"""
	pass

class Unique(metaclass=_UniqueMeta):
	"""
	Marker: maps to unique=True on the column.
	"""
	pass

class MaxLen:
	"""
	Marker: carries a length, maps to String(n).
	"""
	__slots__ = ('length',)
	def __init__(self, length: int):
		self.length = length

class RefList:
	"""
	Marker: field contains string references to another table's column.
	In raw YAML, this is a list[str]. The pre-processor resolves these to proper
	object references in the mature document.
	"""
	__slots__ = ('key_field',)
	def __init__(self, key_field: str):
		self.key_field = key_field  # e.g. "t" for Task.t

class Desc:
	"""
	Marker: carries a human-readable description for JSON Schema.
	"""
	__slots__ = ('text',)
	def __init__(self, text: str):
		self.text = text

class _NowMeta(type):
	"""
	Metaclass so Now can be used as a bare sentinel in Annotated.
	"""
	pass

class Now(metaclass=_NowMeta):
	"""
	Marker: a datetime or date column that defaults to the current time in UTC
	when a row is inserted without a value. Without this marker an optional
	datetime column stores NULL.
	"""
	pass

def _utcnow():
	"""
	Return an aware datetime for the Now marker default.
	"""
	return dt.datetime.now(dt.timezone.utc)

# error text for annotation types the DSL cannot map to a column
_UNSUPPORTED_TYPE_HINT = (
	'supported column types are str, int, float, bool, datetime.datetime, '
	'datetime.date, pathlib paths (stored as strings), list[str] (stored as '
	'a JSON string), and any of these wrapped in Annotated or unioned with '
	'None. relationships are written as "ClassName" or list["ClassName"]')

# type mapping

_TYPE_MAP = {
	str: String,
	int: Integer,
	float: Float,
	bool: Boolean,
}

class _CoercingDateTime(TypeDecorator):
	"""
	A DateTime column that coerces ISO-format strings into datetime objects on
	the way to the database. YAML scalars are frequently loaded as strings, for
	example when a timestamp is quoted, so coercing at the type boundary keeps
	insertion working regardless of how the value was assigned. Coercion happens
	for every path into the database and cannot be bypassed the way a per-class
	validator can.
	"""

	impl = DateTime
	cache_ok = True

	def process_bind_param(self, value, dialect):
		if isinstance(value, str):
			try:
				return dt.datetime.fromisoformat(value)
			except ValueError:
				# leave unparseable values untouched so the database raises a
				#   clear error rather than this decorator swallowing it
				return value
		return value

class _CoercingDate(TypeDecorator):
	"""
	A Date column that coerces ISO-format strings into date objects on the way
	to the database. This mirrors _CoercingDateTime for plain dates.
	"""

	impl = Date
	cache_ok = True

	def process_bind_param(self, value, dialect):
		if isinstance(value, str):
			try:
				return dt.date.fromisoformat(value)
			except ValueError:
				return value
		return value

def _snake_case(name: str) -> str:
	"""
	Convert CamelCase to snake_case, keeping acronyms together so that
	HTTPServer becomes http_server rather than h_t_t_p_server.
	"""
	name = re.sub(r'(.)([A-Z][a-z]+)', r'\1_\2', name)
	name = re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', name)
	return name.lower()

def _is_forward_ref(tp) -> bool:
	"""
	Check if a type is a forward reference (string annotation).
	"""
	return isinstance(tp, (str, typing.ForwardRef))

def _get_ref_name(tp) -> str:
	"""
	Extract the class name from a forward reference.
	"""
	if isinstance(tp, str):
		return tp
	if isinstance(tp, typing.ForwardRef):
		return tp.__forward_arg__
	return tp.__name__

def _unwrap_optional(tp):
	"""
	If tp is X | None (Union[X, None]), return (X, True).
	Otherwise return (tp, False).
	"""
	import types
	origin = get_origin(tp)
	if origin is typing.Union or isinstance(tp, types.UnionType):
		args = [a for a in get_args(tp) if a is not type(None)]
		if len(args) == 1:
			return args[0], True
	return tp, False

def _resolve_annotation(ann):
	"""
	Parse an annotation into (base_type, markers).
	Handles plain types, Annotated[type, ...], list["X"], "ClassName", and any
	of these unioned with None on either side of Annotated, so both
	Annotated[str, MaxLen(5)] | None and Annotated[str | None, MaxLen(5)]
	carry their markers. When the outer annotation is optional the returned
	base type is wrapped in Optional again so that nullability is preserved.
	"""
	markers = []
	inner, is_optional = _unwrap_optional(ann)
	if get_origin(inner) is Annotated:
		args = get_args(inner)
		base = args[0]
		markers = list(args[1:])
	else:
		base = inner
	if is_optional:
		base = typing.Optional[base]
	return base, markers

def _split_optional_ref(name: str):
	"""
	Reduce a quoted union such as "Author | None" to the class name, or return
	the string unchanged when it names a single class.
	"""
	if '|' not in name:
		return name
	parts = [p.strip() for p in name.split('|')]
	names = [p for p in parts if p != 'None']
	if len(names) == 1:
		return names[0]
	return name

def _classify_field(ann):
	"""
	Classify a field annotation.
	Returns one of:
	  ('column', base_type, markers)
	  ('rel_list', ref_name), list["ClassName"]
	  ('rel_single', ref_name), "ClassName" or ForwardRef
	"""
	base, markers = _resolve_annotation(ann)
	# relationships may be optional, so look through X | None for the
	#   reference while keeping base intact for the column path
	inner, _ = _unwrap_optional(base)

	# check for list[X] (1-M or M-N)
	origin = get_origin(inner)
	if origin is list:
		args = get_args(inner)
		if args and _is_forward_ref(args[0]):
			return ('rel_list', _split_optional_ref(_get_ref_name(args[0])))
		# list[str] or other scalar list → column with JSON serialization
		if args and not _is_forward_ref(args[0]):
			return ('column', base, markers)

	# check for forward reference (FK, many-to-one)
	if _is_forward_ref(inner):
		return ('rel_single', _split_optional_ref(_get_ref_name(inner)))

	# otherwise it is a column
	return ('column', base, markers)

# a hook decorator returns the function it registers unchanged, so the
#   decorated function keeps its signature for type checkers
_HookT = TypeVar('_HookT', bound=Callable[..., Any])

class Schema:
	"""
	Engine that generates SQLAlchemy models from blueprint classes and hosts
	the semantic hooks the language server calls.

	There are two ways to feed it and both are public. Subclassing TrussBase
	creates a Schema behind the scenes and registers each further subclass as a
	table. Creating a Schema directly and decorating classes with @schema.table
	then calling schema.base() does the same thing explicitly, which is useful
	when the schema needs custom tags, hooks, or a table_order argument. Use
	schema_for(base) to reach the Schema behind either kind of base.

	The language server reads hooks through hooks(), data_providers, blueprints,
	and custom_tags rather than the underscore attributes, so those names are
	the stable contract.
	"""

	# hook slots in the order the language server consults them. each is
	#   registered by the decorator of the same name and read back by hooks()
	HOOK_NAMES = (
		'raw_parser',
		'diagnostic_hook',
		'document_diagnostic_hook',
		'hover_hook',
		'code_action_hook',)

	def __init__(self, *,
		table_order: List[str] | None = None,
		yaml: 'YAML | None' = None):
		self._table_order = table_order or []
		self._blueprints: list = []
		self._blueprint_map: dict = {}
		self._model_map: dict = {}
		self._custom_tags: list[tuple[str, str, Any]] = []
		self._finalized_base = None
		# variables for semantic hooks
		self._raw_parser = None
		self._hover_hook = None
		self._diagnostic_hook = None
		self._document_diagnostic_hook = None
		self._code_action_hook = None
		self._data_providers: dict = {}
		# each schema owns its own YAML instance so multiple schemas can
		#   register independent tags without colliding
		self._yaml = yaml if yaml is not None else make_isolated_yaml()
		# create a base class suitable for subclassing that lazily finalizes the
		#   schema on first attribute access
		schema_ref = self
		class _LazyBaseMeta(type):
			def __getattr__(cls, name):
				real = schema_ref._ensure_base()
				return getattr(real, name)
		self.Model = _LazyBaseMeta('SchemaModel', (), {})

	def _ensure_base(self):
		"""
		Finalize the schema on first use and cache the result.
		"""
		if self._finalized_base is None:
			self._finalized_base = self.base()
		return self._finalized_base

	def hooks(self):
		"""
		Return the registered hook callables keyed by the names in HOOK_NAMES.
		A hook that was never registered maps to None. Callers that only need
		one hook can use hook(name).
		"""
		return {name: getattr(self, f'_{name}') for name in self.HOOK_NAMES}

	def hook(self, name):
		"""
		Return one registered hook callable by name, or None. Raises KeyError
		for a name that is not in HOOK_NAMES.
		"""
		if name not in self.HOOK_NAMES:
			raise KeyError(
				f'unknown hook {name!r}, expected one of {self.HOOK_NAMES}')
		return getattr(self, f'_{name}')

	@property
	def data_providers(self):
		"""
		Return a copy of the registered data providers keyed by name. Each value
		is the zero-argument function registered with data_provider.
		"""
		return dict(self._data_providers)

	@property
	def blueprints(self):
		"""
		Return a copy of the blueprint classes keyed by class name, in the form
		they were declared before finalization. The language server uses these
		for go-to-definition and the JSON Schema generator for docstrings.
		"""
		return dict(self._blueprint_map)

	@property
	def custom_tags(self):
		"""
		Return the custom tags registered with register_tag as a list of
		(tag, yaml_type, constructor) tuples.
		"""
		return list(self._custom_tags)

	@property
	def finalized(self):
		"""
		Return True once base() has generated the SQLAlchemy models. After this
		point no further tables can be registered.
		"""
		return self._finalized_base is not None

	@property
	def tags(self):
		"""
		Return the yaml tags implied by registered tables and custom tags.
		"""
		tags = [f'!{bp.__dict__.get("__tablename__", _snake_case(bp.__name__))}'
			for bp in self._blueprints]
		tags.extend(tag for tag, _, _ in self._custom_tags)
		return tags

	@property
	def yaml_custom_tags(self):
		"""
		Return tags formatted for the LSP-yaml customTags setting.
		The schema-derived tags use the mapping type. Custom tags carry their
		own type.
		"""
		tags = [
			f'!{bp.__dict__.get("__tablename__", _snake_case(bp.__name__))}'
			f' mapping'
			for bp in self._blueprints]
		tags.extend(f'{tag} {yaml_type}'
			for tag, yaml_type, _ in self._custom_tags)
		return tags

	def register_tag(self, tag: str, yaml_type: str = 'mapping',
			constructor=None):
		"""
		Register a custom YAML tag with this schema. The yaml_type is the
		LSP-yaml kind, one of mapping, sequence, or scalar. When a constructor
		is given it is installed on the schema YAML instance at finalization,
		or immediately if the schema is already finalized.
		"""
		if not tag.startswith('!'):
			tag = f'!{tag}'
		self._custom_tags.append((tag, yaml_type, constructor))
		if constructor is not None and self._finalized_base is not None:
			get_yaml(self._finalized_base).Constructor.add_constructor(
				tag, constructor)

	def raw_parser(self, func: _HookT) -> _HookT:
		"""
		Register a line parser that turns raw text into structured dicts. The
		decorated function receives a single line string and returns a dict with
		parsed fields, or None for lines that are not entries. This is the
		foundation for the other hooks: diagnostic, hover, and code action hooks
		all operate on the dicts this parser returns.
		"""
		self._raw_parser = func
		return func

	def hover_hook(self, func: _HookT) -> _HookT:
		"""
		Register a hover handler for parsed entries. The decorated function
		receives (parsed_dict, providers_dict) and returns a markdown string to
		display, or None to skip.
		"""
		self._hover_hook = func
		return func

	def diagnostic_hook(self, func: _HookT) -> _HookT:
		"""
		Register a per-line diagnostic hook. The decorated function receives
		(parsed_dict, providers_dict) and returns a list of dicts with 'message'
		and 'severity' keys. Severity values are 'error', 'warning', 'info', or
		'hint'.
		"""
		self._diagnostic_hook = func
		return func

	def code_action_hook(self, func: _HookT) -> _HookT:
		"""
		Register a code action hook. The decorated function receives
		(line_index, document_lines, providers_dict) and returns a list of dicts
		with 'title' and 'edits' keys. Each edit has 'start_line', 'end_line',
		and 'text'.
		"""
		self._code_action_hook = func
		return func

	def document_diagnostic_hook(self, func: _HookT) -> _HookT:
		"""
		Register a document-level diagnostic hook that sees all parsed entries
		at once. The decorated function receives (all_parsed, providers_dict)
		where all_parsed is a list of (line_index, parsed_dict) tuples, and
		returns a list of dicts with 'message', 'severity', and 'line' keys.
		"""
		self._document_diagnostic_hook = func
		return func

	def data_provider(self, name: str) -> Callable[[_HookT], _HookT]:
		"""
		Register a named data provider. The decorated function takes no
		arguments and returns data that hooks can reference by name via
		providers_dict. Providers are loaded once at LSP startup.
		"""
		def decorator(func: _HookT) -> _HookT:
			self._data_providers[name] = func
			return func
		return decorator

	@dataclass_transform()
	def table(self, cls):
		"""
		Decorator that stores the original class as a blueprint.
		Returns the class with a guarded __new__ that raises until schema.base()
		is called, then delegates to the real model.
		"""
		schema_ref = self
		name = cls.__name__
		if self._finalized_base is not None:
			raise RuntimeError(
				f'cannot register table {name} because the schema was already '
				f'finalized. define every table before the first attribute '
				f'access on the base, the first schema.base() call, or the '
				f'first YAML load')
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
		Generate all SQLAlchemy models and return a truss-compatible Base. The
		result is cached so repeated calls return the same base, and no further
		tables can be registered afterward.
		"""
		if self._finalized_base is not None:
			return self._finalized_base

		# phase 1: create Base via truss_base with per-schema YAML instance
		base_attrs = {}
		if self._table_order:
			base_attrs['_table_order'] = self._table_order
		BaseDef = type('Base', (), base_attrs)
		Base = truss_base(BaseDef, yaml=self._yaml)

		# phase 2: classify annotations for each blueprint
		blueprints_info = {}
		# throughout this code we implement single-table inheritance (STI)
		# detect which blueprints are STI parents (have children)
		_sti_children = set()
		for bp in self._blueprints:
			parent = getattr(bp, '_parent_blueprint', None)
			if parent is not None:
				_sti_children.add(bp.__name__)
		_sti_parents = set(
			getattr(bp, '_parent_blueprint').__name__
			for bp in self._blueprints
			if getattr(bp, '_parent_blueprint', None) is not None)
		for bp in self._blueprints:
			parent_bp = getattr(bp, '_parent_blueprint', None)
			table_name = bp.__dict__.get(
				'__tablename__', _snake_case(bp.__name__))
			# use bp.__annotations__ to trigger PEP 649 lazy evaluation on
			#   Python 3.14+, then filter out inherited annotations for STI
			#   children so they do not duplicate parent columns
			all_annotations = (bp.__annotations__.copy()
				if hasattr(bp, '__annotations__') else {})
			if parent_bp is not None:
				parent_keys = set(
					parent_bp.__annotations__.keys()
					if hasattr(parent_bp, '__annotations__') else [])
				annotations = {k: v for k, v in all_annotations.items()
					if k not in parent_keys}
			else:
				annotations = all_annotations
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
				parent_blueprint=parent_bp,
				is_sti_parent=bp.__name__ in _sti_parents,
				is_sti_child=bp.__name__ in _sti_children,
				columns=columns,
				rel_lists=rel_lists,
				rel_singles=rel_singles,
			)

		# phase 3: match relationship pairs
		# build a lookup: class_name -> blueprint_info
		by_class = blueprints_info
		# build reverse lookup: class_name -> table_name
		#   for STI children, use the parent's table name since they share the
		#   parent table for FK references
		def _resolve_table(info):
			if info['is_sti_child'] and info['parent_blueprint'] is not None:
				parent_name = info['parent_blueprint'].__name__
				return by_class[parent_name]['table_name']
			return info['table_name']
		class_to_table = {name: _resolve_table(info)
			for name, info in by_class.items()}

		# track relationships, we have processed
		#   (owner_class, owner_field, child_class, child_field)
		one_to_many = []
		# (classA, fieldA, classB, fieldB)
		many_to_many = []
		# auto FK: list ref with no back-reference on the other side
		#   (owner_class, owner_field, child_class)
		auto_fk = []

		processed_pairs = set()

		for class_name, info in by_class.items():
			for field_name, ref_name in info['rel_lists'].items():
				pair_key = frozenset([class_name, ref_name])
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
				elif back_list is not None:
					# M-N
					many_to_many.append(
						(class_name, field_name, ref_name, back_list))
				else:
					# 1-M with auto FK
					auto_fk.append((class_name, field_name, ref_name))

				processed_pairs.add(pair_key)

		# phase 4: create join tables for M-N pairs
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

		# phase 4b: for STI parents, merge children's columns into the parent
		#   because single-table inheritance puts all columns on one table.
		#   child columns are forced nullable since not every row has them.
		for class_name, info in by_class.items():
			if not info['is_sti_parent']:
				continue
			for child_bp in self._blueprints:
				child_info = by_class.get(child_bp.__name__)
				if child_info is None:
					continue
				if not child_info['is_sti_child']:
					continue
				parent = child_info.get('parent_blueprint')
				if parent is None or parent.__name__ != class_name:
					continue
				for col_name, (base_type, markers, has_default, dv) \
					in child_info['columns'].items():
					# force nullable and add to parent
					info['columns'][col_name] = (
						base_type, markers, True, None)

		# phase 5: build attrs and create classes
		# collect rel_single fields that are back-references of one-to-many
		#   pairs so we can exclude them from serialization while keeping
		#   standalone many-to-one fields visible
		matched_back_singles = set()
		for _, _, ref_name, back_field in one_to_many:
			matched_back_singles.add((ref_name, back_field))

		created_classes = {}

		# topological sort: process STI parents before their children
		def _bp_depth(bp):
			depth = 0
			p = getattr(bp, '_parent_blueprint', None)
			while p is not None:
				depth += 1
				p = getattr(p, '_parent_blueprint', None)
			return depth
		blueprints_ordered = sorted(self._blueprints, key=_bp_depth)

		for bp in blueprints_ordered:
			class_name = bp.__name__
			info = by_class[class_name]
			table_name = info['table_name']
			is_sti_child = info['is_sti_child']
			is_sti_parent = info['is_sti_parent']

			attrs: dict[str, Any] = {
				'__annotations__': {},
			}

			# STI children share the parent's table
			if is_sti_child:
				attrs['__tablename__'] = None
			else:
				attrs['__tablename__'] = table_name

			# STI parents get a discriminator column
			if is_sti_parent:
				attrs['type'] = mapped_column(String(50))
				attrs['__annotations__']['type'] = Mapped[str]
				attrs['__mapper_args__'] = {
					'polymorphic_on': 'type',
					'polymorphic_identity': table_name,
				}
				# abstract parents should not appear in serialized output with
				#   the discriminator column
				attrs['_abstract'] = True

			# STI children get a polymorphic identity
			if is_sti_child:
				identity = bp.__dict__.get(
					'__tablename__', _snake_case(bp.__name__))
				attrs['__mapper_args__'] = {
					'polymorphic_identity': identity,
				}

			# primary key (only for non-STI children)
			if not is_sti_child:
				attrs['id'] = mapped_column(
					primary_key=True, autoincrement=True)
				attrs['__annotations__']['id'] = Mapped[int]

			# columns, STI children skip this because their columns were merged
			#   into the parent's table in phase 4b
			columns_to_add = {} if is_sti_child else info['columns']
			for col_name, (base_type, markers, has_default, default_val) \
				in columns_to_add.items():
				col_kwargs: dict[str, Any] = {}
				col_args = []

				# unwrap X | None to detect optional fields
				base_type, is_optional = _unwrap_optional(base_type)
				nullable = is_optional or (
					has_default and default_val is None)
				col_kwargs['nullable'] = nullable

				# process markers
				is_unique = False
				is_now = False
				max_len = None
				for marker in markers:
					if marker is Unique or (isinstance(marker, type) and
						issubclass(marker, Unique)):
						is_unique = True
					elif marker is Now or (isinstance(marker, type) and
						issubclass(marker, Now)):
						is_now = True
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
					col_args.append(_CoercingDateTime(timezone=True))
					# an optional datetime stores NULL unless the Now marker
					#   asks for the insertion time
					if is_now:
						col_kwargs['default'] = _utcnow
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[base_type]
				elif base_type == dt.date:
					col_args.append(_CoercingDate())
					if is_now:
						col_kwargs['default'] = lambda: _utcnow().date()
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
				elif (isinstance(base_type, type) and
					issubclass(base_type, PurePath)):
					# filesystem paths are stored as strings. the attribute
					#   holds whatever was assigned, so a value loaded from
					#   YAML stays a string
					col_args.append(String(max_len) if max_len else String)
					attrs[col_name] = mapped_column(*col_args, **col_kwargs)
					attrs['__annotations__'][col_name] = Mapped[str]
				else:
					raise TypeError(
						f'cannot map field {bp.__name__}.{col_name} with '
						f'annotation {base_type!r} to a column. '
						f'{_UNSUPPORTED_TYPE_HINT}')

			# FK columns for rel_single (many-to-one)
			for field_name, ref_name in info['rel_singles'].items():
				ref_table = class_to_table.get(ref_name, _snake_case(ref_name))
				fk_col_name = f'{field_name}_id'
				attrs[fk_col_name] = mapped_column(
					ForeignKey(f"{ref_table}.id"), nullable=True)
				attrs['__annotations__'][fk_col_name] = Mapped[int]

			# serialize_rules
			serialize_rules = ['-id', '-type']

			# FK fields (many-to-one): exclude only back-references that are the
			#   child side of a matched one-to-many pair. standalone many-to-one
			#   fields are kept for serialization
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
				in columns_to_add.items():
				for marker in markers:
					if isinstance(marker, RefList):
						ref_list_fields[col_name] = marker.key_field
			if ref_list_fields:
				attrs['_ref_list_fields'] = ref_list_fields

			# list[str] columns, which a YAML dump decodes to sequences
			list_columns = []
			for col_name, (base_type, markers, has_default, default_val) \
				in columns_to_add.items():
				base_type, _ = _unwrap_optional(base_type)
				if (get_origin(base_type) is list and
					get_args(base_type) and
					get_args(base_type)[0] is str):
					list_columns.append(col_name)
			if list_columns:
				attrs['_list_columns'] = tuple(list_columns)

			# unique field names (for query-first upsert)
			unique_fields = []
			for col_name, (base_type, markers, has_default, default_val) \
				in columns_to_add.items():
				for marker in markers:
					if marker is Unique or (isinstance(marker, type) and
						issubclass(marker, Unique)):
						unique_fields.append(col_name)
			if unique_fields:
				attrs['_unique_fields'] = unique_fields

			# phase 6a: JSON validators for list[str] fields, including the
			#   optional form list[str] | None
			for col_name, (base_type, markers, has_default, default_val) \
				in columns_to_add.items():
				base_type, _ = _unwrap_optional(base_type)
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

			# datetime and date coercion is handled by the _CoercingDateTime and
			#   _CoercingDate column types, so no per-column validators are
			#   needed here. those types coerce ISO-format strings at the
			#   database boundary and, unlike a validator, apply to optional
			#   fields and cannot be bypassed

			# copy user-defined methods and class attributes from the blueprint
			#   this preserves @validates decorators, custom methods, and
			#   overrides for auto-generated attributes like serialize_rules
			for attr_name, val in list(bp.__dict__.items()):
				if attr_name.startswith('__') and attr_name not in (
						'__tablename__', '__init__',
						'__template_fields__'):
					continue
				if attr_name in getattr(bp, '__annotations__', {}):
					continue
				attrs[attr_name] = val

			# pull user-defined __init__ out of attrs before type() so
			#   SQLAlchemy metaclass doesn't wrap it. we will fix the __class__
			#   closure cell and set it after class creation
			_user_init = attrs.pop('__init__', None)

			# create the class via type(). STI children inherit from the parent
			#   model rather than the base
			if is_sti_child:
				parent_bp = info['parent_blueprint']
				parent_model = created_classes[parent_bp.__name__]
				new_cls = type(class_name, (parent_model,), attrs)
			else:
				new_cls = type(class_name, (Base,), attrs)
			created_classes[class_name] = new_cls
			self._model_map[class_name] = new_cls

			# restore user-defined __init__ with fixed __class__ cell so that
			#   zero-arg super() resolves to the generated model
			if _user_init is not None:
				import types
				freevars = _user_init.__code__.co_freevars
				len_closure = (len(_user_init.__closure__)
					if _user_init.__closure__ else 0)
				logger.debug(f'__init__ fix {class_name}: '
					f'freevars={freevars} '
					f'has_closure={_user_init.__closure__ is not None} '
					f'closure_len={len_closure}')
				if '__class__' in freevars and _user_init.__closure__:
					idx = freevars.index('__class__')
					new_cells = list(_user_init.__closure__)
					new_cells[idx] = types.CellType(new_cls)
					fixed_init = types.FunctionType(
						_user_init.__code__,
						_user_init.__globals__,
						_user_init.__name__,
						_user_init.__defaults__,
						tuple(new_cells))
					new_cls.__init__ = fixed_init
					cell_val = new_cells[idx].cell_contents
					logger.debug(f'__class__ cell set to: {cell_val} '
						f'(is new_cls={cell_val is new_cls})')
				else:
					new_cls.__init__ = _user_init

			# rebind the original blueprint name in its defining module so the
			#   decorated class becomes the SQLAlchemy model. when scripts run
			#   via exec() (e.g. vv interact), the namespace is a plain dict,
			#   not a real module, so we also update the blueprint's globals
			#   dict directly
			module = sys.modules.get(bp.__module__)
			if module is not None:
				setattr(module, class_name, new_cls)
			# update the exec namespace via any method's __globals__
			for _v in bp.__dict__.values():
				if callable(_v) and hasattr(_v, '__globals__'):
					if _v.__globals__.get(class_name) is bp:
						_v.__globals__[class_name] = new_cls
					break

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
			# exclude auto-generated back-reference and FK from serialization so
			#   the child does not duplicate the parent relationship that is
			#   already implicit from nesting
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

		# standalone rel_single fields (many-to-one with no back-reference) the
		#   FK column is already created in phase 5 but the relationship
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

		# phase 7: wire up @validates on STI children
		#   SQLAlchemy mapper discovers validators on STI children but does
		#   not connect the event listeners for inherited columns. we manually
		#   connect them here using the event API
		from sqlalchemy import inspect as sa_inspect
		for class_name, info in by_class.items():
			if not info['is_sti_child']:
				continue
			cls = created_classes[class_name]
			mapper = sa_inspect(cls)
			for attr_name, (fn, opts) in mapper.validators.items():
				def _make_set_handler(_fn, _attr):
					def _handler(target, value, _oldvalue, _initiator):
						return _fn(target, _attr, value)
					return _handler
				event.listen(
					getattr(cls, attr_name),
					'set',
					_make_set_handler(fn, attr_name),
					retval=True,
					propagate=False)

		# phase 8: apply custom tag constructors registered via register_tag
		y = get_yaml(Base)
		for tag, yaml_type, constructor in self._custom_tags:
			if constructor is not None:
				y.Constructor.add_constructor(tag, constructor)

		# phase 9: attach schema reference and return Base
		Base._schema = self  # pyright: ignore[reportAttributeAccessIssue]
		self._finalized_base = Base
		return Base

@dataclass_transform()
class _TrussBaseMeta(type):
	"""
	Metaclass that auto-registers subclasses as table blueprints and lazily
	finalizes the SQLAlchemy base on attribute access.
	"""

	def __init__(cls, name, bases, namespace):
		super().__init__(name, bases, namespace)
		if not bases:
			# TrussBase itself, mark it as the library base
			cls._is_truss_lib_base = True
			return
		# direct subclass of TrussBase is the root (schema owner)
		is_root = any(
			'_is_truss_lib_base' in b.__dict__ for b in bases)
		if is_root:
			table_order = namespace.get('_table_order', [])
			# create the YAML instance early so placeholder constructors
			#   can be registered before finalization
			cls._yaml = make_isolated_yaml()
			cls._schema = Schema(table_order=table_order, yaml=cls._yaml)
			cls._real_base = None
		else:
			# table subclass, find the root, register as a blueprint, and
			#   install a __new__ that auto-finalizes on first instantiation.
			#   walk the MRO to find the schema root (the class with _schema in
			#   its own __dict__)
			root = None
			for b in cls.__mro__[1:]:
				if '_schema' in b.__dict__:
					root = b
					break
			if root is None:
				return
			if root.__dict__.get('_real_base') is not None:
				raise RuntimeError(
					f'cannot define table {name} because {root.__name__} was '
					f'already finalized. define every table before the first '
					f'attribute access on the base or the first YAML load, and '
					f'import all schema modules before using the base')
			# detect parent blueprint for single-table inheritance
			parent_blueprint = None
			for b in bases:
				if b.__name__ in root._schema._blueprint_map:
					parent_blueprint = b
					break
			cls._parent_blueprint = parent_blueprint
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
			# eagerly register a placeholder yaml constructor for this tag so
			#   that yaml.load() triggers finalization on demand without
			#   requiring an explicit call to base()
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
			root._yaml.Constructor.add_constructor(
				tag, _placeholder_constructor)

	def _finalize(cls):
		"""
		Generate the real SQLAlchemy base from collected blueprints.
		"""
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
	Usage:
		class Base(TrussBase):
			pass
		class Author(Base):
			name: Annotated[str, Unique, MaxLen(120)]
			article: list["Article"]
	"""
	pass

_MISSING: Any = object()

def schema_for(base, default: Any = _MISSING) -> 'Schema | Any':
	"""
	Return the Schema behind a truss base. Accepts a TrussBase root, a base
	returned by Schema.base(), or a finalized base. Raises TypeError when the
	base carries no schema, for example one built with truss_base directly,
	unless a default is supplied.
	"""
	schema = None
	if isinstance(base, type):
		schema = base.__dict__.get('_schema')
		if schema is None:
			real = base.__dict__.get('_real_base')
			if real is not None:
				schema = real.__dict__.get('_schema')
	if schema is None:
		if default is not _MISSING:
			return default
		raise TypeError(
			f'{base!r} has no schema. expected a TrussBase subclass or a base '
			f'returned by Schema.base()')
	return schema

def inspect_models(base):
	"""
	Print a summary of the SQLAlchemy models generated from a truss schema.
	Shows table names, columns, and relationships for each model.
	"""
	from sqlalchemy import inspect as sa_inspect
	# trigger lazy finalization if needed
	if hasattr(base, '_finalize'):
		base._finalize()
	for tname, cls in base.__tables__.items():
		try:
			mapper = sa_inspect(cls)
			cols = [c.key for c in mapper.columns]
			rels = list(mapper.relationships.keys())
			poly = ''
			mapper_args = getattr(cls, '__mapper_args__', {})
			if 'polymorphic_identity' in mapper_args:
				poly = f' poly={mapper_args["polymorphic_identity"]}'
			print(f'{cls.__name__} (table={tname}{poly}):'
				f' cols={cols} rels={rels}')
		except Exception as e:
			print(f'{cls.__name__} (table={tname}): INSPECT FAILED: {e}')

def load_error(obj):
	"""
	Return a human-readable reason when a truss object failed to construct from
	YAML, otherwise None.

	An object that loaded cleanly carries no error. One that failed is a
	YAMLAlchemyPlaceHolder holding an _exception_report with the original
	construction exception. Use this to report why a document or settings file
	could not be loaded without reaching into that private attribute.
	"""
	report = getattr(obj, '_exception_report', None)
	if not report:
		return None
	exc = report.get('exception')
	if exc is not None:
		return str(exc)
	return 'failed to construct from YAML'

def _raise_validation_errors(errors):
	"""
	Raise a ValueError describing a list of ValidationError objects. In debug
	mode, first log the formatted errors and re-raise the original construction
	exception so that a full traceback is available.
	"""
	if os.environ.get('VINELAND_DEBUG'):
		logger.error(format_errors(errors))
		# re-raise the first original exception that is not a cascade on
		#   an ancestor, for a full traceback at the failure itself
		from vineland.truss.validate import reportable_errors
		for err in reportable_errors(errors):
			exc = getattr(err, 'exception', None)
			if exc is not None and exc.get('exception') is not None:
				raise exc['exception']
	raise ValueError(format_errors(errors))

def truss_load(filename,base,use_lock=False):
	"""
	Supervised loading of truss objects. Validates the loaded document against
	the schema and raises with a formatted error message when there are missing
	or invalid keys.
	"""
	if use_lock:
		from vineland.datastore import DataStore
		opener: Any = DataStore
	else:
		opener = open
	with opener(filename) as fp:
		text = fp.read()
	catalog,errors = validate_document(
		text,base,known_tags=known_tags_for(base))
	if errors:
		_raise_validation_errors(errors)
	return catalog.alt

def truss_loads(text,base):
	"""
	Supervised loading of truss objects from a YAML string. Validates the
	document against the schema and raises with a formatted error message when
	there are missing or invalid keys.
	"""
	catalog,errors = validate_document(
		text,base,known_tags=known_tags_for(base))
	if errors:
		_raise_validation_errors(errors)
	return catalog.alt
