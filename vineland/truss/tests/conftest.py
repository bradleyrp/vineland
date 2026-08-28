#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import pytest
from sqlite3 import Connection as SQLite3Connection
from sqlalchemy import create_engine, event
from vineland.truss.truss import make_truss_document

# test_schema.py finalizes a second schema that conflicts with the DSL base
#   through SQLAlchemy's process-wide mapper configuration, and the language
#   server modules are standalone scripts, so those run in subprocesses.
#   test_schema_hooks.py defines no tables and is collected directly
collect_ignore = ['test_schema.py', 'test_lsp_parse.py',
	'test_lsp_hooks.py', 'sandbox']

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
	engines = []
	def _factory(base):
		engine = create_engine('sqlite:///:memory:', echo=False)
		@event.listens_for(engine, 'connect')
		def _set_fk_pragma(dbapi_connection, _connection_record):
			if isinstance(dbapi_connection, SQLite3Connection):
				cursor = dbapi_connection.cursor()
				cursor.execute('PRAGMA foreign_keys=ON;')
				cursor.close()
		base.metadata.create_all(engine)
		engines.append(engine)
		return engine
	yield _factory
	for engine in engines:
		engine.dispose()
