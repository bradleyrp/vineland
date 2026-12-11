#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Generate a JSON Schema from a finalized truss Base.

The schema mirrors the YAML document structure: a root object with table-name
keys, each containing an array of objects whose properties match the table's
columns and relationships. LSP-yaml uses this schema for hover documentation and
structural validation.
"""

import types
import typing
import datetime as dt
from typing import get_origin, get_args
from sqlalchemy import inspect
from sqlalchemy import TypeDecorator
from sqlalchemy import String, Integer, Float, Boolean, Date, DateTime
from vineland.truss.schema import (
	_resolve_annotation, _classify_field, _snake_case, schema_for,
	Unique, MaxLen, RefList, Desc)

# the forms the coercing column types accept, as JSON Schema patterns. the
#   JSON Schema date-time format would demand strict RFC 3339 with a T
#   separator and a zone, while truss coerces any ISO 8601 form that
#   datetime.fromisoformat reads: a date alone, a space or T before the time,
#   optional seconds and fraction, and an optional zone
DATE_PATTERN = r'^\d{4}-\d{2}-\d{2}$'
DATETIME_PATTERN = (
	r'^\d{4}-\d{2}-\d{2}'
	r'([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:?\d{2})?)?$')

# map SQLAlchemy column types to JSON Schema types
_SA_TO_JSON = {
	String: {'type': 'string'},
	Integer: {'type': 'integer'},
	Float: {'type': 'number'},
	Boolean: {'type': 'boolean'},
	Date: {'type': 'string', 'pattern': DATE_PATTERN},
	DateTime: {'type': 'string', 'pattern': DATETIME_PATTERN},
}

def _unwrap_optional(ann):
	"""
	Unwrap X | None to X. Returns the inner type if the annotation is an
	optional union, otherwise returns the annotation unchanged.
	"""
	origin = get_origin(ann)
	if origin is types.UnionType or origin is typing.Union:
		args = [a for a in get_args(ann) if a is not type(None)]
		if len(args) == 1:
			return args[0]
	return ann

def _json_type_for_column(col):
	"""
	Map a SQLAlchemy column to a JSON Schema type dict. String columns also
	accept numbers because YAML auto-types bare values like 2024.03 as floats.
	"""
	# coercing datetime and date columns are TypeDecorator wrappers, so map
	#   them through the implementation type they wrap
	col_type = col.type
	if isinstance(col_type, TypeDecorator):
		col_type = col_type.impl
	for sa_type, js_type in _SA_TO_JSON.items():
		if isinstance(col_type, sa_type):
			if isinstance(col_type, String):
				result: dict[str, str | int | list] = {
					'type': ['string', 'number']}
				if col_type.length:
					result['maxLength'] = int(col_type.length)
				return result
			result = dict(js_type)
			return result
	return {'type': ['string', 'number']}

def _auto_describe(base_type, markers):
	"""
	Build a description string from the type and constraint markers.
	"""
	if base_type is str:
		parts = ['string']
	elif base_type is int:
		parts = ['integer']
	elif base_type is float:
		parts = ['number']
	elif base_type is bool:
		parts = ['boolean']
	elif base_type is dt.datetime:
		parts = ['datetime']
	elif base_type is dt.date:
		parts = ['date']
	else:
		parts = [str(base_type)]
	for m in markers:
		if isinstance(m, type) and issubclass(m, Unique):
			parts.append('unique')
		elif isinstance(m, MaxLen):
			parts.append(f'max length {m.length}')
		elif isinstance(m, RefList):
			parts.append(f'references {m.key_field}')
	return ', '.join(parts)

def _get_field_desc(markers, base_type, all_markers):
	"""
	Extract a Desc marker or auto-generate a description.
	"""
	for m in all_markers:
		if isinstance(m, Desc):
			return m.text
	return _auto_describe(base_type, all_markers)

def generate_json_schema(base, *, title=None):  # noqa: C901
	"""
	Generate a JSON Schema dict from a finalized truss Base. The schema
	validates document structure by position in the tree, not by YAML tag. Table
	definitions go in $defs, root properties come from _table_order.
	"""
	# ensure finalization
	if hasattr(base, '_finalize'):
		base._finalize()
	schema_obj = schema_for(base, default=None)
	blueprint_map = {}
	if schema_obj is not None:
		blueprint_map = schema_obj.blueprints
	table_order = getattr(base, '_table_order', [])
	tables = base.__tables__
	defs = {}
	# determine which tables are nested (not in table_order and not join
	#   tables). these appear as children of their parent via relationships
	root_tables = set(table_order)  # noqa: F841
	join_tables = set()
	for name, cls in tables.items():
		if getattr(cls, '_is_join_table', False):
			join_tables.add(name)
	# build a definition for each table
	for table_name, cls in tables.items():
		# skip the document wrapper table; the root schema handles it
		if table_name == 'document':
			continue
		mapper = inspect(cls)
		props = {}
		required = []
		# find the blueprint class for annotations and docstrings
		class_name = cls.__name__
		# try the original class name (CamelCase)
		blueprint = blueprint_map.get(class_name)
		if blueprint is None:
			# try converting table_name back to CamelCase
			for bp_name, bp in blueprint_map.items():
				if _snake_case(bp_name) == table_name:
					blueprint = bp
					break
		annotations = {}
		if blueprint is not None:
			annotations = getattr(blueprint, '__annotations__', {})
		# table-level description from docstring
		table_desc = None
		if blueprint is not None and blueprint.__doc__:
			table_desc = blueprint.__doc__.strip()
		# handle join tables: use base names from _fk_targets
		fk_targets = getattr(cls, '_fk_targets', {})
		if fk_targets:
			for base_name, (fk_col, target_table) in fk_targets.items():
				props[base_name] = {
					'type': 'string',
					'description': f'reference to {target_table} by name',
				}
				required.append(base_name)
			obj_def = {'type': 'object', 'properties': props}
			if required:
				obj_def['required'] = sorted(required)
			if table_desc:
				obj_def['description'] = table_desc
			obj_def['additionalProperties'] = False
			defs[table_name] = obj_def
			continue
		# regular tables: columns and relationships
		columns_required = getattr(cls, '_columns_required', set())
		# process columns
		for col in cls.__table__.columns:
			if col.name in ('id', 'document_id', 'type'):
				continue
			# skip FK columns that are handled by relationships
			if col.foreign_keys:
				continue
			prop: dict = _json_type_for_column(col)
			# get description from blueprint annotations
			field_name = col.name
			if field_name in annotations:
				raw_ann = annotations[field_name]
				ann = _unwrap_optional(raw_ann)
				_, markers = _resolve_annotation(ann)
				kind, *rest = _classify_field(ann)
				if kind == 'column':
					base_type = rest[0]
					# Annotated[list[str] | None, ...] resolves to an optional
					#   list, so look through the None for the list
					list_type = _unwrap_optional(base_type)
					if get_origin(list_type) is list:
						prop = {'type': 'array',
							'items': {'type': 'string'}}
						if list_type is not base_type:
							prop['type'] = ['array', 'null']
					prop['description'] = _get_field_desc(
						markers, base_type, markers)
				if ann is not raw_ann and 'type' in prop:
					types = prop['type']
					if isinstance(types, list):
						if 'null' not in types:
							types.append('null')
					else:
						prop['type'] = [types, 'null']
			if col.nullable and 'type' in prop:
				types = prop['type']
				if isinstance(types, list):
					if 'null' not in types:
						types.append('null')
				else:
					prop['type'] = [types, 'null']
			if field_name in columns_required:
				required.append(field_name)
			props[field_name] = prop
		# process relationships
		for rel in mapper.relationships:
			rel_name = rel.key
			if rel_name == 'document':
				continue
			direction = rel.direction.name
			if direction == 'ONETOMANY':
				target_table = rel.mapper.class_.__tablename__
				props[rel_name] = {
					'type': 'array',
					'items': {'$ref': f'#/$defs/{target_table}'},
				}
				# add description from blueprint annotations
				if rel_name in annotations:
					ann = annotations[rel_name]
					kind, *rest = _classify_field(ann)
					if kind == 'rel_list':
						props[rel_name]['description'] = (
							f'list of {rest[0]} objects')
			elif direction == 'MANYTOMANY':
				# many-to-many relationships are handled via join tables at the
				#   root level, not nested here
				pass
			# skip MANYTOONE back-references (these are FK columns)
		obj_def = {'type': 'object', 'properties': props}
		if required:
			obj_def['required'] = sorted(required)
		if table_desc:
			obj_def['description'] = table_desc
		obj_def['additionalProperties'] = False
		defs[table_name] = obj_def
	# build root schema from _table_order
	if table_order:
		root_props = {}
		for table_name in table_order:
			root_props[table_name] = {
				'type': 'array',
				'items': {'$ref': f'#/$defs/{table_name}'},
			}
		result = {
			'$schema': 'https://json-schema.org/draft/2020-12/schema',
			'type': 'object',
			'properties': root_props,
			'additionalProperties': False,
			'$defs': defs,
		}
	elif len(defs) == 0:
		result = {
			'$schema': 'https://json-schema.org/draft/2020-12/schema',
		}
	elif len(defs) == 1:
		table_name = next(iter(defs))
		result = {
			'$schema': 'https://json-schema.org/draft/2020-12/schema',
			'type': 'array',
			'items': {'$ref': f'#/$defs/{table_name}'},
			'$defs': defs,
		}
	else:
		result = {
			'$schema': 'https://json-schema.org/draft/2020-12/schema',
			'type': 'array',
			'items': {
				'oneOf': [
					{'$ref': f'#/$defs/{t}'} for t in defs],
			},
			'$defs': defs,
		}
	if title:
		result['title'] = title
	return result
