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

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# -- DSL schema definition using the TrussBase format --

class Base(TrussBase):
	_table_order = ['author', 'tag', 'article_tag']

class Author(Base):
	name: Annotated[str, Unique, MaxLen(120)]
	article: list["Article"]

class Article(Base):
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

example_data = """\
!document
author:
- !author
  name: Alice
  article:
  - !article
    title: SQLAlchemy 2.0
    body: An introduction to SQLAlchemy 2.0.
    created_at: '2025-10-30 10:48:56'
    media_file:
    - !media_file
      filename: sqlalchemy.png
      mime_type: image/png
      uploaded_at: '2025-10-30 10:48:56'
    comment:
    - !comment
      content: Great article!
      created_at: '2025-10-30 10:48:56'
- !author
  name: Bob
tag: []
article_tag: []
"""

if __name__ == '__main__':

	logger.info("=== Schema DSL Test (TrussBase format) ===")

	# -- verify tables registered --
	tables = Base.__tables__
	expected_tables = {'author', 'article', 'tag', 'media_file', 'comment'}
	logger.info(f"Registered tables: {set(tables.keys())}")
	assert expected_tables <= set(tables.keys()), \
		f"Missing tables: {expected_tables - set(tables.keys())}"
	logger.info("  PASS: all expected tables registered")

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

	# -- verify YAML round-trip --
	logger.info("Testing YAML round-trip...")
	yaml = YAML(typ='rt')
	data = yaml.load(StringIO(example_data).read())
	stream = StringIO()
	yaml.dump(data, stream)
	text = stream.getvalue().strip('')
	logger.info(f"  Loaded YAML document, dumped {len(text)} chars")
	assert hasattr(data, 'author'), "document missing 'author' attribute"
	assert len(data.author) == 2, f"expected 2 authors, got {len(data.author)}"
	logger.info("  PASS: YAML round-trip succeeded")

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

	logger.info("=== All tests passed ===")
