#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Pre-processor for raw YAML documents.

Converts raw (human-authored) YAML into mature truss-compatible documents:
	1. Resolves string references in RefList fields to object references,
	   exposed on a sibling attribute named <field>_refs
	2. Expands plain lists to dedicated table objects (e.g. tags -> Tag objects)
	3. Resolves string references in join table rows to foreign key ids once
	   the parent rows are in a session
"""

import json
from io import StringIO

from vineland.truss.truss import get_yaml

def resolve_join_refs(session, Base):
	"""
	Resolve string references in join table entries to FK integer IDs.
	Must be called after parent objects are inserted into the session.
	"""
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
				instance._resolved_ids[base_name] = match.id
			instance._pending_refs = {}
	return errors

def _index_by_key(docs, key_field):
	"""
	Map the value of key_field to the document that carries it, for every
	document in docs that has the field. Objects are read by attribute and
	plain mappings by key.
	"""
	index = {}
	for doc in docs:
		if doc is None:
			continue
		if isinstance(doc, dict):
			val = doc.get(key_field)
		else:
			val = getattr(doc, key_field, None)
		if val is not None:
			index[val] = doc
	return index

def resolve_refs(raw_docs, Base, *, ref_key='t'):
	"""
	Resolve the string references held in RefList fields.

	A RefList(key_field) column stores a JSON list of strings, each naming
	another document by the value of its key_field. For every such column on
	every document, this looks up each string among raw_docs and stores the
	result on a sibling attribute named <field>_refs, a list holding the
	matched object where one was found and the original string otherwise. The
	column itself is left as stored, since it is a string column and cannot
	hold objects. The ref_key argument is the key field used when a RefList
	marker was declared without one. Returns raw_docs with None entries
	removed.

	This provides referencing between rows without foreign keys or nesting,
	which only cover many-to-one relations.
	"""
	docs = [doc for doc in raw_docs if doc is not None]
	indexes = {}
	for doc in docs:
		ref_list_fields = getattr(type(doc), '_ref_list_fields', None)
		if not ref_list_fields:
			continue
		for field_name, key_field in ref_list_fields.items():
			key_field = key_field or ref_key
			if key_field not in indexes:
				indexes[key_field] = _index_by_key(docs, key_field)
			index = indexes[key_field]
			raw_val = getattr(doc, field_name, None)
			if isinstance(raw_val, str):
				try:
					raw_val = json.loads(raw_val)
				except (json.JSONDecodeError, ValueError):
					raw_val = None
			resolved = []
			if isinstance(raw_val, list):
				for ref in raw_val:
					if isinstance(ref, str) and ref in index:
						resolved.append(index[ref])
					else:
						resolved.append(ref)
			setattr(doc, f'{field_name}_refs', resolved)
	return docs

def expand_plain_lists(data, Base, *, expansions=None):
	"""
	Expand plain list fields into dedicated table objects.
	"""
	# example substitution:
	#   tags: [urgent, security]
	#   tag: [Tag(value=urgent), Tag(value=security)]
	# expansions is a dict mapping raw field name to (table_name, value_field),
	#   for example {'tags': ('tag', 'value'), 'refs': ('ref', 'value')}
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
	Resolve references with resolve_refs and dump the documents as a
	multi-document YAML stream using the schema YAML instance. The dump
	contains the stored columns only, so RefList fields appear as their JSON
	strings and the resolved <field>_refs attributes are not written.
	"""
	y = get_yaml(Base)
	mature = resolve_refs(raw_docs, Base, ref_key=ref_key)

	stream = StringIO()
	y.dump_all(mature, stream)
	return stream.getvalue()
