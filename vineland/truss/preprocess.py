#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Pre-processor for raw YAML documents.

Converts raw (human-authored) YAML into mature truss-compatible documents:
  1. Resolves string references (e.g. blocks: [bcc1c8c]) to object refs
  2. Expands plain lists to dedicated table objects (e.g. tags → Tag objects)
  3. Optionally serializes to YAML with anchors/aliases
"""

import json
from io import StringIO
from collections import defaultdict

from vineland.truss.truss import get_yaml


def resolve_join_refs(session, Base):
	"""resolve string references in join table entries to FK integer IDs.
	  must be called after parent objects are inserted into the session."""
	from vineland.truss.truss import get_natural_key
	errors = []
	for table_name, cls in Base.__tables__.items():
		if not getattr(cls, '_is_join_table', False):
			continue
		for ref in cls.__rows__.get(cls, []):
			instance = ref()
			if instance is None:
				continue
			pending = getattr(instance, '_pending_refs', {})
			if not pending:
				continue
			for base_name, ref_value in pending.items():
				fk_col, target_table = cls._fk_targets[base_name]
				target_cls = Base.__tables__.get(target_table)
				if target_cls is None:
					errors.append(dict(
						message=f'cannot find target table {target_table} '
							f'for join reference {base_name}={ref_value}',
						instance=instance,
						base_name=base_name,
						ref_value=ref_value))
					continue
				natural_key = get_natural_key(target_cls)
				if natural_key is None:
					errors.append(dict(
						message=f'no natural key on table {target_table} '
							f'for resolving {base_name}={ref_value}',
						instance=instance,
						base_name=base_name,
						ref_value=ref_value))
					continue
				match = session.query(target_cls).filter_by(
					**{natural_key: ref_value}).first()
				if match is None:
					errors.append(dict(
						message=f'cannot find {target_table} where '
							f'{natural_key}={ref_value!r}',
						instance=instance,
						base_name=base_name,
						ref_value=ref_value))
					continue
				setattr(instance, fk_col, match.id)
			instance._pending_refs = {}
	return errors

def resolve_refs(raw_docs, Base, *, ref_key='t'):  # noqa: C901
	"""
	Convert raw YAML documents to mature truss-compatible objects.

	1. First pass: index all objects by their ref key
	2. Second pass: walk RefList fields, replace strings with object refs
	3. Return: list of mature objects

	Args:
		raw_docs: list of parsed YAML documents (dicts or YAMLAlchemy instances)
		Base: truss Base class with __tables__ registry
		ref_key: the field name used as the primary reference key (default: 't')

	Returns:
		list of mature objects with resolved references
	"""
	tables = Base.__tables__

	# first pass: index objects by ref key
	index = {}
	for doc in raw_docs:
		if doc is None:
			continue
		# check if this object has a ref key
		val = None
		if hasattr(doc, ref_key):
			val = getattr(doc, ref_key, None)
		elif isinstance(doc, dict) and ref_key in doc:
			val = doc[ref_key]
		if val is not None:
			index[val] = doc

	# second pass: resolve RefList fields
	for doc in raw_docs:
		if doc is None:
			continue
		cls = type(doc)
		ref_list_fields = getattr(cls, '_ref_list_fields', None)
		if ref_list_fields is None:
			continue
		for field_name, key_field in ref_list_fields.items():
			raw_val = getattr(doc, field_name, None)
			if raw_val is None:
				continue
			# decode JSON if stored as string
			if isinstance(raw_val, str):
				try:
					raw_val = json.loads(raw_val)
				except (json.JSONDecodeError, ValueError):
					continue
			if not isinstance(raw_val, list):
				continue
			# resolve string refs to objects where possible
			resolved = []
			for ref_str in raw_val:
				if isinstance(ref_str, str) and ref_str in index:
					resolved.append(index[ref_str])
				else:
					resolved.append(ref_str)

	return [doc for doc in raw_docs if doc is not None]


def expand_plain_lists(data, Base, *, expansions=None):
	"""
	Expand plain list fields into dedicated table objects.

	For example, tags: [urgent, security] becomes:
		tag: [Tag(value=urgent), Tag(value=security)]

	Args:
		data: dict of raw YAML data
		Base: truss Base class
		expansions: dict mapping raw field name to (table_name, value_field)
			e.g. {'tags': ('tag', 'value'), 'refs': ('ref', 'value')}

	Returns:
		Modified data dict with expanded lists
	"""
	if expansions is None:
		return data

	tables = Base.__tables__

	for raw_field, (table_name, value_field) in expansions.items():
		if raw_field not in data:
			continue
		raw_list = data.pop(raw_field)
		if not isinstance(raw_list, list):
			raw_list = [raw_list]
		cls = tables.get(table_name)
		if cls is None:
			continue
		objects = []
		for item in raw_list:
			objects.append(cls(**{value_field: item}))
		# use singular table name as the relationship field
		data[table_name] = objects

	return data


def to_mature_yaml(raw_docs, Base, *, ref_key='t') -> str:
	"""
	Convert raw documents to mature YAML with anchors/aliases.

	Topologically sorts to ensure anchors precede aliases.

	Args:
		raw_docs: list of parsed YAML documents
		Base: truss Base class
		ref_key: the field name used as the primary reference key

	Returns:
		YAML string with anchors and aliases
	"""
	yaml = get_yaml()
	mature = resolve_refs(raw_docs, Base, ref_key=ref_key)

	stream = StringIO()
	yaml.dump_all(mature, stream)
	return stream.getvalue()
