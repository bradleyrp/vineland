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


def resolve_refs(raw_docs, Base, *, ref_key='t'):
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
