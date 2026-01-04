#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import logging
from io import StringIO

from ruamel.yaml import YAML
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from vineland import yaml_str
from vineland.truss.truss import make_truss_document

from vineland.truss.test.schema import (
	Base, Author, Article, Tag, MediaFile, Comment,)

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

yaml_string = \
"""
--- !document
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
      created_at: '2025-10-30 10:48:56'
      content: Great article!
- !author
  name: Alice
"""

def try_add(session, obj):
	# ...!!!
	try:
		#! if obj.document is None:
		#! 	#! obj.document = None
		#! 	obj.document_id = 1
		session.add(obj)
		session.flush()
		logger.info(f"added: {obj}")
	except Exception as exc:
		# note including rollback creates an error with the context manager
		# ...!!! session.rollback()
		logger.info(f"FAIL: {obj}, {exc}")
		return False
	else:
		return True

def bulk_insert_isolated(session, objs):
	# ...!!!
	successes, failures = [], []
	with session.begin():
		for obj in objs:
			logger.info(f'adding object: {obj}')
			with session.begin_nested():
				if try_add(session, obj):
					successes.append(obj)
				else:
					failures.append(obj)
	return successes, failures

if __name__ == '__main__':

	do_memory = False
	yaml = YAML(typ='rt')
	fn = 'out.db'
	if do_memory:
		url = 'sqlite:///:memory:'
	else:
		if os.path.isfile(fn):
			os.remove(fn)
		url = f'sqlite:///{fn}'

	if 0:

		# make the document after creating tables by deriving from Base
		make_truss_document(Base)

		engine = create_engine(url,echo=False)
		Base.metadata.create_all(engine)
		with Session(engine) as session:

			rows = []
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
				# dev: note no comment author here
				article=article)
			session.add(comment)
			session.commit()

			if not do_memory:
				# dump the database to show that we have primary keys
				os.system(f'sqlite3 {fn} .dump')

			# TEST reading and dumping data
			data = yaml.load(StringIO(yaml_string).read())
			text = yaml_str(obj=data,yaml=yaml).strip('\n')

		# new database
		engine = create_engine(url,echo=False)
		Base.metadata.create_all(engine)
		with Session(engine) as session:
			session.add(data)
			session.commit()

		make_truss_document(Base)

		engine = create_engine(url,echo=False)
		Base.metadata.create_all(engine)

	make_truss_document(Base)
	engine = create_engine(url, echo=False, future=True)
	Base.metadata.create_all(engine)
	yaml = YAML(typ='rt')
	with Session(engine) as session:
		data = yaml.load(StringIO(yaml_string).read())
		#! # ...!!! hypothesis is the document connects everything
		#! while data.author:
		#! 	author = data.author.pop()
		#! 	author.document = None
		#! # data.author[1].document = None
		#! data.author = []
		objs = [i() for j in data.__rows__.values() for i in j]
		#! objs = [data['author'][0],data['author'][1]]
		#! for obj in objs:
		#! 	obj.document_id = 1
		success, failures = bulk_insert_isolated(session, objs)
		logger.info(f"Inserted {len(success)} rows; failed {len(failures)}")
		text = yaml_str(obj=data,yaml=yaml).strip('\n')
		#! print(text)
		#! print([i.name for i in session.query(Base.__tables__['author']).all()])
		#! x = objs[0]
		#! print(x.document)

	#! if not do_memory:
	#! 	# dump the database to show that we have primary keys
	#! 	os.system(f'sqlite3 {fn} .dump')

