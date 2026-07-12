#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Test for the schema DSL using the TrussBase format.

Defines the same schema as tests/schema.py using the DSL and verifies structural
equivalence with the hand-written version.
"""

# pylint: disable=duplicate-code

import os
import logging
from vineland.truss.lsp import MockLSPServerDocument
from vineland.truss.validate import CatalogYAML, collect_errors
from vineland.truss.validate import make_yaml_validator
from vineland.truss.validate import known_tags_for
import tempfile
import datetime as dt
from typing import Annotated
from io import StringIO

from sqlalchemy import create_engine, inspect as sql_inspect
from sqlalchemy.orm import Session, validates

from vineland.truss.schema import TrussBase, Unique, MaxLen
from vineland.truss.truss import make_truss_document, get_yaml
from vineland.truss.tests.settings import yaml_document_example as example_data

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# pyright: reportGeneralTypeIssues=false

### SCHEMA

class Base(TrussBase):
	_table_order = ['author', 'tag', 'article_tag']

class Author(Base):
	name: Annotated[str, Unique, MaxLen(120)]
	article: list["Article"]

class Article(Base):
	_natural_key = 'title'
	title: Annotated[str, MaxLen(200)]
	body: str
	created_at: dt.datetime | None = None
	author: "Author"
	media_file: list["MediaFile"]
	comment: list["Comment"]
	tag: list["Tag"]

class Tag(Base):
	name: Annotated[str, Unique, MaxLen(80)]
	article: list["Article"]

class MediaFile(Base):
	filename: Annotated[str, MaxLen(200)]
	mime_type: Annotated[str, MaxLen(50)] | None = None
	uploaded_at: dt.datetime | None = None
	article: "Article"

class Comment(Base):
	content: Annotated[str, MaxLen(500)]
	created_at: dt.datetime | None = None
	article: "Article"

	# custom validator to demonstrate method pass-through
	@validates('content')
	def validate_content(self, key, value):
		if value and len(value) > 500:
			raise ValueError('content exceeds 500 characters')
		return value

### TESTS

def test_tables_registered(dsl_base):
	tables = dsl_base.__tables__
	expected = {'author', 'article', 'tag', 'media_file', 'comment'}
	assert expected <= set(tables.keys()), \
		f"missing tables: {expected - set(tables.keys())}"

def test_join_table_created(dsl_base):
	metadata_tables = set(dsl_base.metadata.tables.keys())
	assert 'article_tag' in metadata_tables, \
		f"article_tag not in metadata tables: {metadata_tables}"

def test_columns_required(dsl_base):
	tables = dsl_base.__tables__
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

def test_custom_validator(dsl_base):
	comment_cls = dsl_base.__tables__['comment']
	assert hasattr(comment_cls, 'validate_content'), \
		"custom validator validate_content was not preserved on Comment"

def test_truss_document(dsl_base):
	# make_truss_document is called in the dsl_base fixture.
	#   verify by checking that the author model has a document relationship
	author_cls = dsl_base.__tables__['author']
	mapper = sql_inspect(author_cls)
	assert 'document' in mapper.relationships, \
		"make_truss_document did not add document relationship to author"

def test_relationships(dsl_base):
	tables = dsl_base.__tables__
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

def test_yaml_load(dsl_base):
	yaml_rt = get_yaml(dsl_base)
	data = yaml_rt.load(StringIO(example_data).read())
	assert hasattr(data, 'author'), "document missing 'author' attribute"
	assert len(data.author) == 2, f"expected 2 authors, got {len(data.author)}"
	assert len(data.article_tag) == 2, \
		f"expected 2 article_tag items, got {len(data.article_tag)}"

def test_database_operations(dsl_base, in_memory_engine):
	engine = in_memory_engine(dsl_base)
	tables = dsl_base.__tables__
	with Session(engine) as session:
		AuthorCls = tables['author']
		alice = AuthorCls(name="Alice")
		session.add(alice)
		session.commit()
		result = session.query(AuthorCls).first()
		assert result is not None
		assert result.name == "Alice"

def test_join_ref_resolution(dsl_base, in_memory_engine):
	engine = in_memory_engine(dsl_base)
	yaml_main = get_yaml(dsl_base)
	yaml_val = make_yaml_validator(dsl_base)
	data_raw = yaml_val.load(example_data)
	data = yaml_main.load(example_data)
	with tempfile.NamedTemporaryFile(
		mode='w', suffix='.yaml', delete=False) as fp:
		fp.write(example_data)
		temp_fn = fp.name
	try:
		doc = MockLSPServerDocument(temp_fn)
		catalog = CatalogYAML(raw=data_raw, alt=data, doc=doc)
		errs = collect_errors(catalog, dsl_base,
			known_tags=known_tags_for(dsl_base))
		assert not errs, f"unexpected schema errors: {errs}"
		from vineland.truss.lsp import bulk_insert_isolated
		from vineland.truss.preprocess import resolve_join_refs
		from vineland.truss.truss import YAMLAlchemy
		heap_items = [(path, item) for path, item in catalog.nodes.items()
			if isinstance(item, YAMLAlchemy)]
		heap_alt = [item for path, item in heap_items
			if len(path) == 2 and
			item.__tablename__ != 'document']
		heap_regular = [item for item in heap_alt
			if not getattr(type(item), '_is_join_table', False)]
		heap_join = [item for item in heap_alt
			if getattr(type(item), '_is_join_table', False)]
		assert len(heap_join) == 2, \
			f"expected 2 join table items, got {len(heap_join)}"
		with Session(engine, expire_on_commit=False).no_autoflush as session:
			added, failed = bulk_insert_isolated(
				session=session, objs=heap_regular)
			assert not failed, f"unexpected insert failures: {failed}"
			ref_errors = resolve_join_refs(session, dsl_base)
			assert not ref_errors, \
				f"unexpected ref resolution errors: {ref_errors}"
			added_j, failed_j = bulk_insert_isolated(
				session=session, objs=heap_join)
			assert not failed_j, \
				f"unexpected join insert failures: {failed_j}"
			ArticleTagCls = dsl_base.__tables__['article_tag']
			rows = session.query(ArticleTagCls).all()
			assert len(rows) == 2, \
				f"expected 2 article_tag rows, got {len(rows)}"
			for row in rows:
				assert row.article_id is not None, \
					"article_id should be resolved"
				assert row.tag_id is not None, \
					"tag_id should be resolved"
	finally:
		os.unlink(temp_fn)

def test_make_isolated_yaml_registers_path_representer():
	"""
	A YAML instance from make_isolated_yaml dumps pathlib.Path values as plain
	strings rather than raising, since the Path representer is registered
	automatically.
	"""
	from vineland import make_isolated_yaml
	from pathlib import Path
	y = make_isolated_yaml()
	stream = StringIO()
	y.dump({'p': Path('/tmp/a/b.txt')}, stream)
	text = stream.getvalue()
	assert '/tmp/a/b.txt' in text and 'PosixPath' not in text, \
		f'expected a plain string path, got {text!r}'

def test_schema_yaml_dumps_path(dsl_base):
	"""
	A schema's YAML instance inherits the automatic Path representer, so dumping
	a value that contains a Path does not raise.
	"""
	from pathlib import Path
	yaml = get_yaml(dsl_base)
	stream = StringIO()
	yaml.dump({'path': Path('/var/data/x.yaml')}, stream)
	assert '/var/data/x.yaml' in stream.getvalue()

def test_load_error_reports_failure(dsl_base):
	"""
	load_error returns None for a cleanly loaded object and a human-readable
	reason for one that failed to construct.
	"""
	from vineland import load_error
	yaml = get_yaml(dsl_base)
	good = yaml.load("!article\n title: t\n body: b\n")
	assert load_error(good) is None
	bad = yaml.load("!article\n body: b\n")
	reason = load_error(bad)
	assert reason and 'title' in reason, \
		f'expected the failure reason to mention title, got {reason!r}'

if __name__ == '__main__':

	# trigger lazy finalization before make_truss_document so the DSL
	#   wrapper resolves to a real SQLAlchemy DeclarativeBase
	Base.__tables__  # noqa: B018
	make_truss_document(Base)

	class _Fixtures:
		"""
		Minimal stand-in for pytest fixtures when running standalone.
		"""
		pass

	fx = _Fixtures()
	# note monkey patch requires ignore
	fx.base = Base  # pyright: ignore[reportAttributeAccessIssue]

	def _engine_factory(base):
		from sqlite3 import Connection as SQLite3Connection
		from sqlalchemy import event
		eng = create_engine('sqlite:///:memory:', echo=False)
		@event.listens_for(eng, 'connect')
		def _set_fk_pragma(dbapi_connection, _connection_record):
			if isinstance(dbapi_connection, SQLite3Connection):
				cursor = dbapi_connection.cursor()
				cursor.execute('PRAGMA foreign_keys=ON;')
				cursor.close()
		base.metadata.create_all(eng)
		return eng

	tests = [
		test_tables_registered,
		test_join_table_created,
		test_columns_required,
		test_custom_validator,
		test_truss_document,
		test_relationships,
		test_yaml_load,
		test_database_operations,
		test_join_ref_resolution,
		test_make_isolated_yaml_registers_path_representer,
		test_schema_yaml_dumps_path,
		test_load_error_reports_failure,
	]
	import inspect
	for fn in tests:
		params = inspect.signature(fn).parameters
		args = []
		if 'dsl_base' in params:
			args.append(Base)
		if 'in_memory_engine' in params:
			args.append(_engine_factory)
		logger.info(f"running {fn.__name__}...")
		fn(*args)
		logger.info(f"  PASS: {fn.__name__}")
	logger.info('--- all tests passed ---')
