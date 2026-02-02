#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
High-level database interface for Truss Schema DSL.

Wraps SQLAlchemy so that callers never touch sessions or engines directly.

Usage::

  from vineland.truss.db import TrussDB

  with TrussDB(Base, config) as db:
      db.upsert(
          TrussStore(path='/tmp/sandbox', name='sandbox'),
          parent=config,
          field='store')
      results = db.query(TrussStore).filter(name='sandbox')
"""

import logging
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class TrussResult(list):
	"""
	List subclass returned by TrussQuery.filter with convenience
	  accessors for common single-result patterns.
	"""

	def first(self):
		"""return the first element, or None if empty."""
		return self[0] if self else None

	def unique(self):
		"""
		Return exactly one result.
		Raises ValueError if zero or more than one match.
		"""
		if len(self) == 0:
			raise ValueError('expected exactly one result, got zero')
		if len(self) > 1:
			raise ValueError(
				f'expected exactly one result, got {len(self)}')
		return self[0]


class TrussQuery:
	"""
	Chainable query wrapper around a SQLAlchemy session and model class.
	"""

	def __init__(self, session, cls):
		self._session = session
		self._cls = cls

	def filter(self, **kwargs):
		"""return matching rows as a TrussResult list."""
		rows = (self._session
			.query(self._cls)
			.filter_by(**kwargs)
			.all())
		return TrussResult(rows)

	def first(self):
		"""return the first row with no filter, or None."""
		return self._session.query(self._cls).first()


class TrussDB:
	"""
	Context manager that provides a high-level database interface
	  over an in-memory SQLite engine.

	Parameters
	----------
	Base : TrussBase subclass
	  The declarative base whose metadata will be used.
	root : object
	  The root object to add to the session on entry.
	"""

	def __init__(self, Base, root):
		self._Base = Base
		self._root = root
		self._engine = None
		self._session = None

	def __enter__(self):
		self._engine = create_engine('sqlite:///:memory:', echo=False)
		self._Base.metadata.create_all(self._engine)
		self._session = Session(self._engine, expire_on_commit=False)
		self._session.add(self._root)
		self._session.commit()
		return self

	def __exit__(self, exc_type, exc_val, exc_tb):
		if self._session is not None:
			self._session.close()
		if self._engine is not None:
			self._engine.dispose()
		return False

	def upsert(self, obj, *, parent, field):
		"""
		Insert or update an object using its _unique_fields metadata.

		If a row matching the unique fields already exists, non-unique
		  non-FK columns are updated in place. Otherwise the object is
		  appended to getattr(parent, field).
		"""
		cls = type(obj)
		unique_fields = getattr(cls, '_unique_fields', [])
		if not unique_fields:
			# no unique fields defined, just append
			getattr(parent, field).append(obj)
			self._session.commit()
			return

		# build filter from unique field values on the incoming object
		filter_kwargs = {f: getattr(obj, f) for f in unique_fields}
		existing = (self._session
			.query(cls)
			.filter_by(**filter_kwargs)
			.first())

		if existing:
			# update non-unique, non-FK columns
			mapper = cls.__mapper__  # pyright: ignore[reportAttributeAccessIssue]
			for col in mapper.columns:
				col_name = col.key
				if col_name in unique_fields:
					continue
				if col_name == 'id':
					continue
				if col_name.endswith('_id'):
					continue
				setattr(existing, col_name, getattr(obj, col_name))
		else:
			getattr(parent, field).append(obj)

		self._session.commit()

	def query(self, cls):
		"""return a TrussQuery for the given model class."""
		return TrussQuery(self._session, cls)
