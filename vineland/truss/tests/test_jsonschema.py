#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Tests for generate_json_schema over one column of each supported type, the
constraint and description markers, and the document structure that comes
from relationships and _table_order.

The schema classes are defined inside a fixture rather than at module level
so that pytest collection does not finalize the base before the document
wrapper is attached, and the class names are unique to this module because
the DSL rebinds them in the defining module.
"""

import json
import datetime as dt
from typing import Annotated, Any

import pytest

from vineland.truss.schema import TrussBase, Schema
from vineland.truss.schema import Unique, MaxLen, Desc
from vineland.truss.truss import make_truss_document
from vineland.truss.jsonschema import generate_json_schema

_DRAFT = 'https://json-schema.org/draft/2020-12/schema'

@pytest.fixture(scope='module')
def js() -> Any:
	"""
	Generate the JSON Schema for a base with one column of each type, a
	one-to-many pair, and a many-to-many pair, and return it after a JSON
	round trip so every value is plain data.
	"""
	class JsBase(TrussBase):
		_table_order = ['crew', 'badge', 'badge_crew']
	class Crew(JsBase):
		"""
		A crew of people.
		"""
		name: Annotated[str, Unique, MaxLen(40), Desc('the crew name')]
		size: int
		weight: float
		active: bool
		started: dt.datetime
		founded: dt.date
		tags: list[str]
		member: list["Member"]
		badge: list["Badge"]
		note: str | None = None
		aliases: Annotated[list[str] | None, Desc('other names')] = None
	class Member(JsBase):
		name: str
		crew: "Crew"
	class Badge(JsBase):
		name: str
		crew: list["Crew"]
	make_truss_document(JsBase)
	return json.loads(json.dumps(
		generate_json_schema(JsBase, title='crews')))

@pytest.fixture(scope='module')
def crew(js) -> Any:
	return js['$defs']['crew']['properties']

def test_string_with_maxlen(crew):
	"""
	A str column carries maxLength from MaxLen. Strings also accept numbers
	because YAML types bare values such as 2024.03 as floats.
	"""
	assert crew['name']['type'] == ['string', 'number']
	assert crew['name']['maxLength'] == 40
	assert 'maxLength' not in crew['note']

def test_int_float_bool(crew):
	assert crew['size']['type'] == 'integer'
	assert crew['weight']['type'] == 'number'
	assert crew['active']['type'] == 'boolean'

def test_datetime_pattern_matches_coerced_forms(crew):
	"""
	The datetime column is a TypeDecorator that wraps DateTime, and the
	generator must see through the wrapper. It emits a pattern rather than
	the RFC 3339 date-time format so that every form the coercing column
	accepts, such as a space before the time and no zone, validates in the
	editor.
	"""
	import re
	prop = crew['started']
	assert 'format' not in prop
	pattern = re.compile(prop['pattern'])
	for text in ('2025-10-30 10:48:56', '2025-10-30T10:48:56Z',
			'2025-10-30T10:48:56.123+02:00', '2025-10-30 10:48',
			'2025-10-30'):
		assert pattern.match(text), text
		dt.datetime.fromisoformat(text)
	for text in ('10/30/2025', '2025-10-30 10', 'yesterday'):
		assert not pattern.match(text), text

def test_date_pattern_matches_iso_dates(crew):
	import re
	prop = crew['founded']
	assert 'format' not in prop
	pattern = re.compile(prop['pattern'])
	assert pattern.match('2025-10-30')
	assert not pattern.match('2025-10-30 10:48:56')

def test_list_of_strings_is_array(crew):
	assert 'array' in crew['tags']['type']
	assert crew['tags']['items'] == {'type': 'string'}

def test_annotated_optional_list_is_array(crew):
	"""
	An optional list inside Annotated is an array or null. It was typed as
	a string or number before 2026-12-11, so the editor flagged every
	record that held the list.
	"""
	assert crew['aliases']['type'] == ['array', 'null']
	assert crew['aliases']['items'] == {'type': 'string'}
	assert crew['aliases']['description'] == 'other names'

def test_optional_field_allows_null(crew, js):
	assert 'null' in crew['note']['type']
	assert 'string' in crew['note']['type']
	assert 'note' not in js['$defs']['crew']['required']
	assert 'null' not in crew['name']['type']

def test_desc_marker_is_description(crew):
	assert crew['name']['description'] == 'the crew name'

def test_auto_description_without_desc(crew):
	assert crew['size']['description'] == 'integer'
	assert crew['started']['description'] == 'datetime'

def test_docstring_is_table_description(js):
	assert js['$defs']['crew']['description'] == 'A crew of people.'
	assert 'description' not in js['$defs']['member']

def test_required_keys(js):
	"""
	Every non-nullable column without a default is required, in sorted
	order, and the list[str] column is not since it defaults to empty.
	"""
	assert js['$defs']['crew']['required'] == [
		'active', 'founded', 'name', 'size', 'started', 'weight']
	assert js['$defs']['member']['required'] == ['name']

def test_additional_properties_false(js):
	assert js['additionalProperties'] is False
	for name, definition in js['$defs'].items():
		assert definition['additionalProperties'] is False, name

def test_one_to_many_is_array_of_refs(js, crew):
	"""
	The owning side of a one-to-many pair nests the child as an array of
	references, and the child does not expose its foreign key column.
	"""
	assert crew['member'] == {
		'type': 'array',
		'items': {'$ref': '#/$defs/member'},
		'description': 'list of Member objects'}
	member = js['$defs']['member']['properties']
	assert set(member) == {'name'}

def test_many_to_many_uses_join_table(js, crew):
	"""
	A many-to-many pair is not nested on either side. It is written through
	a join table whose properties are string references by name.
	"""
	assert 'badge' not in crew
	assert 'crew' not in js['$defs']['badge']['properties']
	join = js['$defs']['badge_crew']
	assert join['properties'] == {
		'crew': {'type': 'string',
			'description': 'reference to crew by name'},
		'badge': {'type': 'string',
			'description': 'reference to badge by name'}}
	assert join['required'] == ['badge', 'crew']

def test_table_order_gives_root_properties(js):
	"""
	The root object lists exactly the tables in _table_order, in that order,
	each as an array of references. Nested tables do not appear at the root.
	"""
	assert js['$schema'] == _DRAFT
	assert js['type'] == 'object'
	assert list(js['properties']) == ['crew', 'badge', 'badge_crew']
	for name, prop in js['properties'].items():
		assert prop == {'type': 'array', 'items': {'$ref': f'#/$defs/{name}'}}
	assert 'member' in js['$defs']
	assert js['title'] == 'crews'

def test_document_table_is_not_a_definition(js):
	assert 'document' not in js['$defs']

def test_hook_only_schema_is_bare():
	"""
	A Schema with tags and hooks but no tables produces only the draft
	marker, since there is no document structure to describe.
	"""
	schema = Schema()
	schema.register_tag('!ledger', 'mapping')
	@schema.raw_parser
	def parse(line):
		return None
	assert generate_json_schema(schema.base()) == {'$schema': _DRAFT}
