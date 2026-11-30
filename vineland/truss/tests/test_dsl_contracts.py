#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Contract tests for the schema DSL: finalization rules, column type mapping,
markers, tag naming, and the public Schema accessors. Each test builds its own
TrussBase root with unique class names so the tests stay independent.
"""

import datetime as dt
from pathlib import Path
from typing import Annotated, Optional, Any

import pytest
from sqlalchemy import inspect as sa_inspect
from sqlalchemy import String

from vineland.truss.schema import TrussBase, Schema, schema_for
from vineland.truss.schema import Unique, MaxLen, Now, Desc, _snake_case
from vineland.truss.truss import alchemy_session, get_yaml

def _column(base, table, name):
	return sa_inspect(base.__tables__[table]).columns[name]

def test_table_after_finalization_raises():
	class CBase1(TrussBase):
		pass
	class Early1(CBase1):
		name: str
	assert 'early1' in CBase1.__tables__
	with pytest.raises(RuntimeError, match='already finalized'):
		class Late1(CBase1):  # noqa: F841
			name: str

def test_schema_table_after_base_raises():
	schema = Schema()
	@schema.table
	class Row2:
		name: str
	schema.base()
	assert schema.finalized
	with pytest.raises(RuntimeError, match='already finalized'):
		@schema.table
		class Late2:  # noqa: F841
			name: str

def test_schema_base_is_cached():
	schema = Schema()
	@schema.table
	class Row3:
		name: str
	assert schema.base() is schema.base()

def test_schema_for_resolves_both_entry_points():
	schema = Schema()
	@schema.table
	class Row4:
		name: str
	base = schema.base()
	assert schema_for(base) is schema
	class CBase4(TrussBase):
		pass
	class Item4(CBase4):
		name: str
	assert isinstance(schema_for(CBase4), Schema)
	assert schema_for(CBase4).blueprints == {'Item4': Item4} or \
		'Item4' in schema_for(CBase4).blueprints
	assert schema_for(object, default=None) is None
	with pytest.raises(TypeError):
		schema_for(object)

def test_hooks_accessors():
	schema = Schema()
	schema.register_tag('!log5', 'mapping')
	@schema.raw_parser
	def parse(line):
		return None
	hooks = schema.hooks()
	assert set(hooks) == set(Schema.HOOK_NAMES)
	assert hooks['raw_parser'] is parse
	assert hooks['hover_hook'] is None
	assert schema.hook('raw_parser') is parse
	with pytest.raises(KeyError):
		schema.hook('nope')
	assert schema.custom_tags == [('!log5', 'mapping', None)]
	assert schema.data_providers == {}

def test_optional_datetime_stores_null_without_now():
	class CBase6(TrussBase):
		pass
	class Event6(CBase6):
		name: str
		created_at: dt.datetime | None = None
		stamped_at: Annotated[dt.datetime | None, Now] = None
	ev = Event6(name='x')
	base: Any = CBase6
	with alchemy_session(base) as session:
		session.add(ev)
		session.commit()
		assert ev.created_at is None
		assert ev.stamped_at is not None
		assert ev.stamped_at.tzinfo is not None

def test_path_maps_to_string_and_unknown_type_raises():
	class CBase7(TrussBase):
		pass
	class Cfg7(CBase7):
		root: Path
		label: Annotated[Path, MaxLen(20)] | None = None
	assert isinstance(_column(CBase7, 'cfg7', 'root').type, String)
	assert _column(CBase7, 'cfg7', 'label').type.length == 20
	class CBase7b(TrussBase):
		pass
	class Bad7(CBase7b):
		payload: dict
	with pytest.raises(TypeError, match='cannot map field Bad7.payload'):
		CBase7b.__tables__  # noqa: B018

def test_annotated_optional_keeps_markers():
	class CBase8(TrussBase):
		pass
	class Item8(CBase8):
		name: Annotated[str, Unique]
		mime: Annotated[str, MaxLen(50)] | None = None
		note: Annotated[str | None, MaxLen(9)] = None
	col = _column(CBase8, 'item8', 'mime')
	assert col.type.length == 50
	assert col.nullable
	assert _column(CBase8, 'item8', 'note').type.length == 9
	assert _column(CBase8, 'item8', 'name').unique

def test_optional_relationship_forms():
	class CBase9(TrussBase):
		pass
	class Parent9(CBase9):
		name: str
		child9: list["Child9"]
	class Child9(CBase9):
		name: str
		parent9: Optional["Parent9"] = None
	class Cousin9(CBase9):
		name: str
		parent9: "Parent9 | None" = None
	mapper = sa_inspect(CBase9.__tables__['child9'])
	assert 'parent9' in mapper.relationships
	mapper = sa_inspect(CBase9.__tables__['cousin9'])
	assert 'parent9' in mapper.relationships
	p = Parent9(name='p', child9=[Child9(name='c')])
	assert p.child9[0].parent9 is p

def test_snake_case_keeps_acronyms():
	assert _snake_case('HTTPServer') == 'http_server'
	assert _snake_case('IOConfig') == 'io_config'
	assert _snake_case('MediaFile') == 'media_file'
	assert _snake_case('Article') == 'article'
	assert _snake_case('BenchTestSystem') == 'bench_test_system'

def test_register_tag_after_finalization_installs_constructor():
	schema = Schema()
	@schema.table
	class Row10:
		name: str
	base = schema.base()
	schema.register_tag('!shout', 'scalar',
		lambda constructor, node: node.value.upper())
	assert get_yaml(base).load('!shout hello') == 'HELLO'

def test_trussdb_file_backed_persists(tmp_path):
	from vineland.truss.db import TrussDB
	class CBase11(TrussBase):
		pass
	class Row11(CBase11):
		name: str
	table = CBase11.__tables__['row11']
	db_fn = tmp_path / 'rows.db'
	with TrussDB(CBase11, db_path=db_fn) as db:
		db.add_all([Row11(name='a'), Row11(name='b')])
		assert db.session.query(table).count() == 2
	with TrussDB(CBase11, db_path=db_fn) as db:
		names = sorted(r.name for r in db.session.query(table))
	assert names == ['a', 'b']

def test_load_error_names_failed_child_without_cascades():
	# a nested row missing a required key makes its parent and the document
	#   fail too, only because the child is a placeholder; the message names
	#   the child and leaves out those ancestors
	from vineland.truss.schema import truss_loads
	from vineland.truss.truss import make_truss_document
	class CBase15(TrussBase):
		_table_order = ['shelf15']
	class Shelf15(CBase15):
		name: Annotated[str, Unique]
		book15: list["Book15"]
	class Book15(CBase15):
		title: str
		shelf15: "Shelf15" = None  # pyright: ignore[reportAssignmentType]
	CBase15.__tables__
	make_truss_document(CBase15)
	text = (
		'!document\n'
		'shelf15:\n'
		'- !shelf15\n'
		'  name: top\n'
		'  book15:\n'
		'  - !book15\n'
		'    titel: dune\n')
	with pytest.raises(ValueError) as info:
		truss_loads(text, CBase15)
	message = str(info.value)
	assert '!book15 (path: shelf15 > 0 > book15 > 0)' in message
	assert 'missing keys: title' in message
	assert '!shelf15' not in message
	assert '!document' not in message
	assert '_sa_instance_state' not in message

_LONG = ('add a locality export command that writes one row per run to a '
	'CSV file with the scores')

def _dump(yaml, obj):
	import io
	stream = io.StringIO()
	yaml.dump(obj, stream)
	return stream.getvalue()

def test_folded_wrap_is_opt_in():
	from vineland.truss.truss import make_isolated_yaml
	text = _dump(make_isolated_yaml(), {'instructions': _LONG})
	assert '>-' not in text

def test_folded_wrap_writes_long_strings_below_the_key():
	from vineland.truss.truss import make_isolated_yaml, use_yaml_folded_wrap
	yaml = make_isolated_yaml()
	use_yaml_folded_wrap(yaml)
	data = {
		'short': 'a short value',
		'long': _LONG,
		'nested': {'inner': {'deeper': _LONG}},
		'items': [_LONG, 'short item'],
		'lines': 'line one\nline two\n\nafter a blank line',
		'double_spaces': 'two  spaces  between  words in a long value that '
			'passes the width',
		'leading': '  leading space on a long value that passes the width '
			'limit of eighty',
		'colon_hash': 'value: with a colon and a # hash and a long tail that '
			'passes eighty',
		'quotes': 'it\'s a value with "double" quotes that is long enough to '
			'pass eighty',
		'unbroken': 'https://example.org/' + 'x' * 90,
		'number_like': '1234',
	}
	text = _dump(yaml, data)
	assert make_isolated_yaml().load(text) == data
	assert 'short: a short value\n' in text
	assert 'long: >-\n' in text
	assert 'deeper: >-\n' in text
	assert 'lines: |-\n' in text
	assert "number_like: '1234'\n" in text
	# block scalars cannot hold leading spaces unchanged, so they stay quoted
	assert "leading: '  leading" in text
	# only the unbroken word and the quoted value, which keeps ruamel's
	#   style, pass the width
	long_lines = [line for line in text.splitlines() if len(line) > 80]
	assert all('xxxx' in line or line.startswith('leading:')
		for line in long_lines)

def test_folded_wrap_round_trips_a_document():
	from vineland.truss.truss import use_yaml_folded_wrap
	class WBase(TrussBase):
		_table_order = ['w_note']
	class WNote(WBase):
		name: Annotated[str, Unique]
		body: str | None = None
	yaml = get_yaml(WBase)
	use_yaml_folded_wrap(yaml)
	note = WBase.__tables__['w_note'](name='a', body=_LONG)
	text = _dump(yaml, [note])
	assert 'body: >-\n' in text
	again = yaml.load(text)
	assert again[0].body == _LONG
	assert _dump(yaml, again) == text

def test_document_dump_round_trips():
	from vineland.truss.truss import make_truss_document
	class DBase(TrussBase):
		_table_order = ['d_project']
	class DProject(DBase):
		name: Annotated[str, Unique]
		d_task: list["DTask"]
	class DTask(DBase):
		title: str
		d_project: "DProject" = None  # pyright: ignore[reportAssignmentType]
	DBase.__tables__
	make_truss_document(DBase)
	yaml = get_yaml(DBase)
	text = (
		'!document\n'
		'd_project:\n'
		'- !d_project\n'
		'  name: vineland\n'
		'  d_task:\n'
		'  - !d_task\n'
		'    title: write schema\n'
		'- !d_project\n'
		'  name: other\n'
		'  d_task: []\n')
	assert _dump(yaml, yaml.load(text)) == text

def test_document_dump_after_mappers_are_configured():
	from vineland.truss.truss import make_truss_document
	class EBase(TrussBase):
		_table_order = ['e_item']
	class EItem(EBase):
		name: Annotated[str, Unique]
	class ESkipped(EBase):
		name: Annotated[str, Unique]
	# instantiating a row configures the mappers before the document exists
	EBase.__tables__['e_item'](name='early')
	make_truss_document(EBase)
	yaml = get_yaml(EBase)
	# a table outside _table_order is not part of the document
	text = '!document\ne_item:\n- !e_item\n  name: one\n'
	assert _dump(yaml, yaml.load(text)) == text

def test_list_column_dumps_as_a_sequence():
	class LBase(TrussBase):
		_table_order = ['l_person']
	class LPerson(LBase):
		name: Annotated[str, Unique]
		plain: list[str]
		aliases: list[str] | None = None
		marked: Annotated[list[str], Desc('a marked list')] | None = None
	yaml = get_yaml(LBase)
	text = (
		'!l_person\n'
		'name: a\n'
		'plain:\n'
		'- one\n'
		'aliases:\n'
		'- Slothrop\n'
		"- '12'\n"
		'marked: []\n')
	row = yaml.load(text)
	assert _dump(yaml, row) == text
	# the contract for reads and to_dict is the JSON string
	assert row.aliases == '["Slothrop", "12"]'
	assert row.to_dict()['aliases'] == '["Slothrop", "12"]'
	# a file dumped by an older version holds the JSON string
	older = yaml.load(text.replace(
		"aliases:\n- Slothrop\n- '12'\n",
		"aliases: '[\"Slothrop\", \"12\"]'\n"))
	assert _dump(yaml, older) == text
	# the serializer that does not use sqlalchemy_serializer agrees
	type(row).use_serializer = False
	assert 'aliases:\n- Slothrop\n' in _dump(yaml, row)

def test_list_column_keeps_a_string_that_is_not_a_list():
	class MBase(TrussBase):
		_table_order = ['m_person']
	class MPerson(MBase):
		name: Annotated[str, Unique]
		aliases: list[str] | None = None
	yaml = get_yaml(MBase)
	model = MBase.__tables__['m_person']
	for value in ('not json', '{"a": 1}'):
		text = _dump(yaml, model(name='a', aliases=value))
		assert yaml.load(text).aliases == value
	# an unset column is NULL until a row is inserted
	assert 'aliases:\n' in _dump(yaml, model(name='a'))

_JOIN_TEXT = (
	'!document\n'
	'j_book:\n'
	'- !j_book\n'
	'  title: dune\n'
	'- !j_book\n'
	'  title: emma\n'
	'j_reader:\n'
	'- !j_reader\n'
	'  name: ann\n'
	'j_book_j_reader:\n'
	'- !j_book_j_reader\n'
	'  j_book: dune\n'
	'  j_reader: ann\n'
	'- !j_book_j_reader\n'
	'  j_book: emma\n'
	'  j_reader: ann\n')

@pytest.fixture(scope='module')
def join_base():
	from vineland.truss.truss import make_truss_document
	class JBase(TrussBase):
		_table_order = ['j_book', 'j_reader', 'j_book_j_reader']
	class JBook(JBase):
		title: Annotated[str, Unique]
		j_reader: list["JReader"]
	class JReader(JBase):
		name: Annotated[str, Unique]
		j_book: list["JBook"]
	JBase.__tables__
	make_truss_document(JBase)
	return JBase

def test_join_row_dump_round_trips(join_base):
	yaml = get_yaml(join_base)
	doc = yaml.load(_JOIN_TEXT)
	assert _dump(yaml, doc) == _JOIN_TEXT
	# the serializer that does not use sqlalchemy_serializer names the
	#   linked rows too
	row_cls = type(doc.j_book_j_reader[0])
	row_cls.use_serializer = False
	try:
		text = _dump(yaml, doc.j_book_j_reader[0])
	finally:
		del row_cls.use_serializer
	assert 'j_book: dune\n' in text
	assert 'j_reader: ann\n' in text

def test_join_row_dump_after_resolution(join_base):
	from vineland.truss.preprocess import resolve_join_refs
	yaml = get_yaml(join_base)
	doc = yaml.load(_JOIN_TEXT)
	rows = list(doc.j_book_j_reader)
	with alchemy_session(join_base) as session:
		session.add_all(list(doc.j_book) + list(doc.j_reader))
		session.flush()
		resolve_join_refs(session, join_base)
		# the rows are not in the session, so the loaded names are written
		assert _dump(yaml, doc) == _JOIN_TEXT
		for row in rows:
			session.add(row)
		session.flush()
		# in the session the current natural key of the linked row is written
		doc.j_book[0].title = 'dune messiah'
		assert _dump(yaml, doc) == _JOIN_TEXT.replace('dune', 'dune messiah')
	# a foreign key changed outside a session has no name to write
	loose = yaml.load(_JOIN_TEXT).j_book_j_reader[0]
	loose._pending_refs = {}
	loose.j_book_id = 7
	assert 'j_book: 7\n' in _dump(yaml, loose)

def test_join_row_dump_from_a_query(join_base):
	yaml = get_yaml(join_base)
	tables = join_base.__tables__
	with alchemy_session(join_base) as session:
		session.add(tables['document'](id=1))
		session.add_all([
			tables['j_book'](id=1, title='dune', document_id=1),
			tables['j_reader'](id=1, name='ann', document_id=1)])
		session.flush()
		session.add(tables['j_book_j_reader'](
			j_book_id=1, j_reader_id=1, document_id=1))
		session.flush()
		session.expunge_all()
		row = session.query(tables['j_book_j_reader']).one()
		assert _dump(yaml, row) == (
			'!j_book_j_reader\nj_book: dune\nj_reader: ann\n')

def test_join_row_dump_keeps_an_unresolved_name(join_base):
	from vineland.truss.preprocess import resolve_join_refs
	yaml = get_yaml(join_base)
	doc = yaml.load(_JOIN_TEXT)
	with alchemy_session(join_base) as session:
		# nothing is in the session, so no reference resolves
		assert resolve_join_refs(session, join_base)
		assert _dump(yaml, doc) == _JOIN_TEXT
