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
from vineland.truss.schema import Unique, MaxLen, Now, _snake_case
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
