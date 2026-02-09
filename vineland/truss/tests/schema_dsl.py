#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Test for the Schema DSL using the TrussBase format.

Defines the same schema as tests/schema.py using the DSL and verifies
structural equivalence with the hand-written version.
"""

import logging
import datetime as dt
from typing import Annotated
from io import StringIO

from sqlalchemy import create_engine, inspect as sql_inspect
from sqlalchemy.orm import Session, validates
from ruamel.yaml import YAML

from vineland.truss.schema import TrussBase, Unique, MaxLen
from vineland.truss.truss import make_truss_document, get_yaml
from vineland.truss.tests.settings import yaml_document_example as example_data

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# -- DSL schema definition using the TrussBase format --

class Base(TrussBase):
	_table_order = ['author', 'tag', 'article_tag']

class Author(Base):
	name: Annotated[str, Unique, MaxLen(120)]
	article: list["Article"]

class Article(Base):
	_natural_key = 'title'
	title: Annotated[str, MaxLen(200)]
	body: str
	created_at: dt.datetime = None
	author: "Author" = None
	media_file: list["MediaFile"]
	comment: list["Comment"]
	tag: list["Tag"]

class Tag(Base):
	name: Annotated[str, Unique, MaxLen(80)]
	article: list["Article"]

class MediaFile(Base):
	filename: Annotated[str, MaxLen(200)]
	mime_type: Annotated[str, MaxLen(50)] = None
	uploaded_at: dt.datetime = None
	article: "Article" = None

class Comment(Base):
	content: Annotated[str, MaxLen(500)]
	created_at: dt.datetime = None
	article: "Article" = None

	# custom validator to demonstrate method pass-through
	@validates('content')
	def validate_content(self, key, value):
		if value and len(value) > 500:
			raise ValueError('content exceeds 500 characters')
		return value

# -- example data for YAML round-trip --

if __name__ == '__main__':

	logger.info("=== Schema DSL Test (TrussBase format) ===")

	# -- verify tables registered --
	tables = Base.__tables__
	expected_tables = {'author', 'article', 'tag', 'media_file', 'comment'}
	logger.info(f"Registered tables: {set(tables.keys())}")
	assert expected_tables <= set(tables.keys()), \
		f"Missing tables: {expected_tables - set(tables.keys())}"
	logger.info("  PASS: all expected tables registered")

	# -- verify join table created from M2M relationship --
	metadata_tables = set(Base.metadata.tables.keys())
	assert 'article_tag' in metadata_tables, \
		f"article_tag not in metadata tables: {metadata_tables}"
	logger.info("  PASS: article_tag join table created")

	# -- verify columns_required and columns_all --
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
		logger.info(f"  {table_name}._columns_required: {actual}")
		assert actual == expected, \
			f"  FAIL: {table_name} required={actual}, expected={expected}"
	logger.info("  PASS: all _columns_required match")

	# -- verify custom validator was preserved --
	comment_cls = tables['comment']
	assert hasattr(comment_cls, 'validate_content'), \
		"custom validator validate_content was not preserved on Comment"
	logger.info("  PASS: custom validator preserved")

	# -- verify make_truss_document --
	# note: must run before sql_inspect, which triggers mapper configuration
	#   and prevents make_truss_document from adding document FK via setattr
	logger.info("Creating truss document...")
	make_truss_document(Base)
	logger.info("  PASS: make_truss_document(Base) succeeded")

	# -- verify relationships --
	# note: checked after make_truss_document so document rels are included.
	#   tables in _table_order get document relationships; others do not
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
		logger.info(f"  {table_name} relationships: {actual}")
		assert expected <= actual, \
			f"  FAIL: {table_name} rels={actual}, expected superset of {expected}"
	logger.info("  PASS: all relationships present")

	# -- verify YAML load --
	logger.info("Testing YAML load...")
	# use the truss yaml instance which has constructors registered
	#   for all table classes including join tables
	yaml_rt = get_yaml()
	data = yaml_rt.load(StringIO(example_data).read())
	assert hasattr(data, 'author'), "document missing 'author' attribute"
	assert len(data.author) == 2, f"expected 2 authors, got {len(data.author)}"
	assert len(data.article_tag) == 2, \
		f"expected 2 article_tag items, got {len(data.article_tag)}"
	logger.info("  PASS: YAML load succeeded")

	# -- verify database operations --
	logger.info("Testing database operations...")
	engine = create_engine('sqlite:///:memory:', echo=False)
	Base.metadata.create_all(engine)
	with Session(engine) as session:
		AuthorCls = tables['author']
		alice = AuthorCls(name="Alice")
		session.add(alice)
		session.commit()
		result = session.query(AuthorCls).first()
		assert result.name == "Alice"
	logger.info("  PASS: database operations succeeded")

	# -- verify join table string ref resolution --
	logger.info("Testing join table string ref resolution...")
	from vineland.truss.lsp import LSPState, MockLSPServerDocument
	from vineland.truss.validate import CatalogYAML, collect_errors
	from vineland.truss.validate import make_yaml_validator
	import tempfile, os
	# write example data to a temp file
	with tempfile.NamedTemporaryFile(
		mode='w', suffix='.yaml', delete=False) as fp:
		fp.write(example_data)
		temp_fn = fp.name
	try:
		# use the yaml instances from get_yaml which have our tags registered
		yaml_main = get_yaml()
		yaml_val = make_yaml_validator(Base)
		data_raw = yaml_val.load(example_data)
		data = yaml_main.load(example_data)
		doc = MockLSPServerDocument(temp_fn)
		catalog = CatalogYAML(raw=data_raw, alt=data, doc=doc)
		# check no schema validation errors
		errs = collect_errors(catalog, Base)
		assert not errs, f"unexpected schema errors: {errs}"
		logger.info("  PASS: no schema errors with string ref keys")
		# test database insertion with string ref resolution
		from sqlalchemy import event
		from sqlite3 import Connection as SQLite3Connection
		engine2 = create_engine('sqlite:///:memory:', echo=False)
		@event.listens_for(engine2, "connect")
		def _set_fk_pragma(dbapi_connection, _connection_record):
			if isinstance(dbapi_connection, SQLite3Connection):
				cursor = dbapi_connection.cursor()
				cursor.execute("PRAGMA foreign_keys=ON;")
				cursor.close()
		Base.metadata.create_all(engine2)
		from vineland.truss.lsp import bulk_insert_isolated
		from vineland.truss.preprocess import resolve_join_refs
		from vineland.truss.truss import YAMLAlchemy
		heap_items = [(path, item) for path, item in catalog.nodes.items()
			if isinstance(item, YAMLAlchemy)]
		heap_alt = [item for path, item in heap_items
			if len(path) == 2 and item.__tablename__ != 'document']
		heap_regular = [item for item in heap_alt
			if not getattr(type(item), '_is_join_table', False)]
		heap_join = [item for item in heap_alt
			if getattr(type(item), '_is_join_table', False)]
		assert len(heap_join) == 2, \
			f"expected 2 join table items, got {len(heap_join)}"
		with Session(engine2, expire_on_commit=False).no_autoflush as session:
			added, failed = bulk_insert_isolated(
				session=session, objs=heap_regular)
			assert not failed, f"unexpected insert failures: {failed}"
			ref_errors = resolve_join_refs(session, Base)
			assert not ref_errors, \
				f"unexpected ref resolution errors: {ref_errors}"
			added_j, failed_j = bulk_insert_isolated(
				session=session, objs=heap_join)
			assert not failed_j, \
				f"unexpected join insert failures: {failed_j}"
			# verify the article_tag rows have resolved IDs
			ArticleTagCls = Base.__tables__['article_tag']
			rows = session.query(ArticleTagCls).all()
			assert len(rows) == 2, f"expected 2 article_tag rows, got {len(rows)}"
			for row in rows:
				assert row.article_id is not None, \
					"article_id should be resolved"
				assert row.tag_id is not None, \
					"tag_id should be resolved"
			logger.info(f"  resolved {len(rows)} article_tag rows")
		logger.info("  PASS: join table string ref resolution succeeded")
	finally:
		os.unlink(temp_fn)

	logger.info("=== All tests passed ===")
