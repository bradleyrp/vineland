#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Test the schema with the `@schema.table` decorator format.

This test uses the alternate DSL and verifies that multiple independent schemas
can coexist in the same process. This is the primary benefit of the alternate
decorator format and corresponding finalization step.
"""

import logging
import datetime as dt
from typing import Annotated
from io import StringIO

from sqlalchemy import create_engine, inspect as sql_inspect
from sqlalchemy.orm import Session, validates

from vineland.truss.schema import Schema, Unique, MaxLen
from vineland.truss.truss import make_truss_document, get_yaml
from vineland.truss.tests.settings import yaml_document_example as example_data

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# pyright: reportGeneralTypeIssues=false

# schema matching the standard test fixture
schema = Schema(table_order=['author', 'tag', 'article_tag'])

@schema.table
class Author:
	name: Annotated[str, Unique, MaxLen(120)]
	article: list["Article"]

@schema.table
class Article:
	_natural_key = 'title'
	title: Annotated[str, MaxLen(200)]
	body: str
	created_at: dt.datetime | None = None
	author: "Author"
	media_file: list["MediaFile"]
	comment: list["Comment"]
	tag: list["Tag"]

@schema.table
class Tag:
	name: Annotated[str, Unique, MaxLen(80)]
	article: list["Article"]

@schema.table
class MediaFile:
	filename: Annotated[str, MaxLen(200)]
	mime_type: Annotated[str, MaxLen(50)] | None = None
	uploaded_at: dt.datetime | None = None
	article: "Article"
@schema.table
class Comment:
	content: Annotated[str, MaxLen(500)]
	created_at: dt.datetime | None = None
	article: "Article"
	@validates('content')
	def validate_content(self, key, value):
		if value and len(value) > 500:
			raise ValueError('content exceeds 500 characters')
		return value

Base = schema.base()
make_truss_document(Base)

# a second independent schema to test multi-schema coexistence
inventory_schema = Schema(table_order=['product'])

@inventory_schema.table
class Product:
	sku: Annotated[str, Unique, MaxLen(40)]
	name: Annotated[str, MaxLen(200)]
	part: list["Part"]

@inventory_schema.table
class Part:
	serial: Annotated[str, Unique, MaxLen(80)]
	product: "Product"

InventoryBase = inventory_schema.base()
make_truss_document(InventoryBase)

### TESTS

def test_tables_registered():
	tables = Base.__tables__
	expected = {'author', 'article', 'tag', 'media_file', 'comment'}
	assert expected <= set(tables.keys()), \
		f"missing tables: {expected - set(tables.keys())}"

def test_join_table_created():
	metadata_tables = set(Base.metadata.tables.keys())
	assert 'article_tag' in metadata_tables, \
		f"article_tag not in metadata tables: {metadata_tables}"

def test_columns_required():
	tables = Base.__tables__
	expected_required = {
		'author': {'name'},
		'article': {'title', 'body'},
		'tag': {'name'},
		'media_file': {'filename'},
		'comment': {'content'},
	}
	for table_name, expected in expected_required.items():
		cls = tables[table_name]
		actual = cls._columns_required
		assert actual == expected, \
			f"{table_name} required={actual}, expected={expected}"

def test_custom_validator():
	comment_cls = Base.__tables__['comment']
	assert hasattr(comment_cls, 'validate_content'), \
		"custom validator validate_content was not preserved on Comment"

def test_relationships():
	tables = Base.__tables__
	expected_rels = {
		'author': {'article', 'document'},
		'article': {'author', 'media_file', 'comment', 'tag'},
		'tag': {'article', 'document'},
		'media_file': {'article'},
		'comment': {'article'},
	}
	for table_name, expected in expected_rels.items():
		cls = tables[table_name]
		mapper = sql_inspect(cls)
		actual = set(mapper.relationships.keys())
		assert expected <= actual, \
			f"{table_name} rels={actual}, expected superset of {expected}"

def test_yaml_load():
	yaml_rt = get_yaml(Base)
	data = yaml_rt.load(StringIO(example_data).read())
	assert hasattr(data, 'author'), "document missing 'author' attribute"
	assert len(data.author) == 2, f"expected 2 authors, got {len(data.author)}"

def test_database_operations():
	engine = create_engine('sqlite:///:memory:', echo=False)
	Base.metadata.create_all(engine)
	tables = Base.__tables__
	with Session(engine) as session:
		AuthorCls = tables['author']
		alice = AuthorCls(name="Alice")
		session.add(alice)
		session.commit()
		result = session.query(AuthorCls).first()
		assert result is not None
		assert result.name == "Alice"

def test_multi_schema_isolation():
	# verify the two schemas have independent table registries
	assert 'product' not in Base.__tables__, \
		"blog schema should not contain inventory tables"
	assert 'author' not in InventoryBase.__tables__, \
		"inventory schema should not contain blog tables"

def test_multi_schema_tables():
	tables = InventoryBase.__tables__
	expected = {'product', 'part'}
	assert expected <= set(tables.keys()), \
		f"missing tables: {expected - set(tables.keys())}"

def test_multi_schema_relationships():
	tables = InventoryBase.__tables__
	product_cls = tables['product']
	mapper = sql_inspect(product_cls)
	assert 'part' in mapper.relationships, \
		"product should have a 'part' relationship"
	part_cls = tables['part']
	mapper = sql_inspect(part_cls)
	assert 'product' in mapper.relationships, \
		"part should have a 'product' relationship"

def test_multi_schema_database():
	# verify both schemas can create independent databases
	engine_blog = create_engine('sqlite:///:memory:', echo=False)
	Base.metadata.create_all(engine_blog)
	engine_inv = create_engine('sqlite:///:memory:', echo=False)
	InventoryBase.metadata.create_all(engine_inv)
	tables = InventoryBase.__tables__
	with Session(engine_inv) as session:
		ProductCls = tables['product']
		p = ProductCls(sku="WDG-001", name="Widget")
		session.add(p)
		session.commit()
		result = session.query(ProductCls).first()
		assert result is not None
		assert result.sku == "WDG-001"

if __name__ == '__main__':
	tests = [
		test_tables_registered,
		test_join_table_created,
		test_columns_required,
		test_custom_validator,
		test_relationships,
		test_yaml_load,
		test_database_operations,
		test_multi_schema_isolation,
		test_multi_schema_tables,
		test_multi_schema_relationships,
		test_multi_schema_database,
	]
	for fn in tests:
		logger.info(f"running {fn.__name__}...")
		fn()
		logger.info(f"  PASS: {fn.__name__}")
	logger.info('--- all tests passed ---')
