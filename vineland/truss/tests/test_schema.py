#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Test the raw SQLAlchemy schema using @truss_base.

Both test schemas (raw and DSL) register classes into the same global __tables__
dict on TrussBaseRaw, so they cannot coexist in the same process. This file runs
as a standalone script (via __main__ or via test_raw_schema which invokes it in
a subprocess).
"""

import logging
import datetime as dt
from typing import List
from io import StringIO

from sqlalchemy import Column
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import String
from sqlalchemy import Table
from sqlalchemy import create_engine
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import Session
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.orm import validates

from vineland import truss_base, yaml_str
from vineland.truss.truss import make_truss_document, get_yaml
from vineland.truss.tests.settings import yaml_document_example as example_data

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

@truss_base
class Base:
	_table_order: List[str] = [
		'author','tag','article_tag']

class Author(Base):
	# note that we use singular everywhere to avoid confusion
	__tablename__ = "author"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	name: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
	# 1-M: Author → Articles
	article: Mapped[list["Article"]] = relationship(
		back_populates="author",
		cascade="all, delete-orphan",)
	serialize_rules = ('-id',)

article_tag = Table(
	"article_tag",
	Base.metadata,
	Column("article_id", ForeignKey("article.id"), primary_key=True),
	Column("tag_id", ForeignKey("tag.id"), primary_key=True),)

class Article(Base):
	__tablename__ = "article"
	_natural_key = 'title'
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	title: Mapped[str] = mapped_column(String(200), nullable=False)
	body: Mapped[str] = mapped_column(String, nullable=False)
	created_at: Mapped[dt.datetime] = mapped_column(
		DateTime(timezone=True), default=dt.datetime.utcnow,)
	# FK to Author (1‑M)
	author_id: Mapped[int] = mapped_column(
		ForeignKey("author.id"), nullable=True,)
	author: Mapped["Author"] = relationship(back_populates="article")
	# 1‑M: Article → MediaFiles
	media_file: Mapped[list["MediaFile"]] = relationship(
		back_populates="article", cascade="all, delete-orphan",)
	# 1‑M: Article → Comments
	comment: Mapped[list["Comment"]] = relationship(
		back_populates="article", cascade="all, delete-orphan",)
	# M‑N: Article <--> Tags (via article_tags)
	tag: Mapped[list["Tag"]] = relationship(
		secondary=article_tag,
		back_populates="article",)
	serialize_rules = ('-id','-author','-author_id','-tag',)

	@validates('created_at')
	def validates_created_at(self, key, value):
		try:
			return dt.datetime.strptime(value,'%Y-%m-%d %H:%M:%S')
		except Exception:
			return value

class Tag(Base):
	__tablename__ = "tag"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	name: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
	# M‑N: Tag <--> Articles
	article: Mapped[list["Article"]] = relationship(
		secondary=article_tag,
		back_populates="tag",)
	# added
	serialize_rules = ('-id','-article',)

class MediaFile(Base):
	__tablename__ = "media_file"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	filename: Mapped[str] = mapped_column(String(200), nullable=False)
	mime_type: Mapped[str] = mapped_column(String(50))
	uploaded_at: Mapped[dt.datetime] = mapped_column(
		DateTime(timezone=True),
		# dev: alternate option is to set the default as a string
		#   dt.datetime.now(dt.UTC),'%Y-%m-%d %H:%M:%S'))
		default=dt.datetime.now(dt.UTC),)
	# FK to Article (1‑M)
	article_id: Mapped[int] = mapped_column(
		ForeignKey("article.id"), nullable=True,)
	article: Mapped["Article"] = relationship(back_populates="media_file")
	# added
	serialize_rules = ('-id','-article','-article_id')

	@validates('uploaded_at')
	def validates_uploaded_at(self, key, value):
		try:
			return dt.datetime.strptime(value,'%Y-%m-%d %H:%M:%S')
		except Exception:
			return value

class Comment(Base):
	__tablename__ = "comment"
	id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
	content: Mapped[str] = mapped_column(String(500), nullable=False)
	created_at: Mapped[dt.datetime] = mapped_column(
		DateTime(timezone=True), default=dt.datetime.utcnow,)
	# FK to Article (1‑M)
	article_id: Mapped[int] = mapped_column(
		ForeignKey("article.id"), nullable=True,)
	article: Mapped["Article"] = relationship(back_populates="comment")
	serialize_rules = ('-id','-article','-article_id','-author','-author_id')

	@validates('uploaded_at')
	def validates_uploaded_at(self, key, value):
		try:
			return dt.datetime.strptime(value,'%Y-%m-%d %H:%M:%S')
		except Exception:
			return value

	@validates('created_at')
	def validates_created_at(self, key, value):
		try:
			return dt.datetime.strptime(value,'%Y-%m-%d %H:%M:%S')
		except Exception:
			return value

# TEST FUNCTIONS

def test_database_operations():
	"""
	An example in-memory database interaction.
	"""
	make_truss_document(Base)
	engine = create_engine('sqlite:///:memory:', echo=False)
	Base.metadata.create_all(engine)
	with Session(engine) as session:
		alice = Author(name="Alice")
		session.add(alice)
		tech_tag = Tag(name="Technology")
		session.add(tech_tag)
		article = Article(
			title="SQLAlchemy 2.0",
			body="An introduction to SQLAlchemy 2.0.",
			author=alice,
			tag=[tech_tag],)
		session.add(article)
		image = MediaFile(
			filename="sqlalchemy.png",
			mime_type="image/png",
			article=article)
		session.add(image)
		comment = Comment(
			content="Great article!",
			article=article)
		session.add(comment)
		session.commit()
		result = session.query(Author).first()
		assert result is not None
		assert result.name == "Alice"
		assert len(result.article) == 1
		assert result.article[0].title == "SQLAlchemy 2.0"

def test_yaml_load():
	yaml = get_yaml(Base)
	data = yaml.load(StringIO(example_data).read())
	text = yaml_str(obj=data, yaml=yaml).strip('\n')
	assert text, "yaml round-trip produced empty output"

def _run_all():
	tests = [test_database_operations, test_yaml_load]
	for fn in tests:
		logger.info(f"running {fn.__name__}...")
		fn()
		logger.info(f"  PASS: {fn.__name__}")
	logger.info("--- All tests passed ---")

if __name__ == '__main__':
	_run_all()
