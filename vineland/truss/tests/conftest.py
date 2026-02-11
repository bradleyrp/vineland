#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# test_schema.py shares __tables__ with test_schema_dsl.py so it must
#   run in a subprocess via test_raw_schema.py, not collected directly
collect_ignore = ['test_schema.py']

import pytest
from sqlite3 import Connection as SQLite3Connection
from sqlalchemy import create_engine, event
from vineland.truss.truss import make_truss_document

@pytest.fixture(scope='session')
def dsl_base():
	from vineland.truss.tests.test_schema_dsl import Base
	# make_truss_document may already have been called if the raw schema
	#   was imported first, since both schemas share __tables__
	if 'document' not in Base.__tables__:
		make_truss_document(Base)
	return Base

@pytest.fixture
def in_memory_engine():
	def _factory(base):
		engine = create_engine('sqlite:///:memory:', echo=False)
		@event.listens_for(engine, 'connect')
		def _set_fk_pragma(dbapi_connection, _connection_record):
			if isinstance(dbapi_connection, SQLite3Connection):
				cursor = dbapi_connection.cursor()
				cursor.execute('PRAGMA foreign_keys=ON;')
				cursor.close()
		base.metadata.create_all(engine)
		return engine
	return _factory
