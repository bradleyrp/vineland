#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
High-level database interface for Truss Schema DSL.

Wraps SQLAlchemy so that callers never touch sessions or engines directly.

Usage:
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
from sqlalchemy import exc as sqlalchemy_exc
from sqlalchemy.orm import Session
from sqlalchemy.orm import class_mapper

logger = logging.getLogger(__name__)

class TrussResult(list):
	"""
	List subclass returned by `TrussQuery.filter` with convenience accessors for
	common single-result patterns.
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
		"""
		Return matching rows as a TrussResult list.
		"""
		rows = (self._session
			.query(self._cls)
			.filter_by(**kwargs)
			.all())
		return TrussResult(rows)

	def first(self):
		"""
		Return the first row with no filter, or None.
		"""
		return self._session.query(self._cls).first()

class TrussDB:
	"""
	Context manager that provides a high-level database interface over a
	SQLite engine. Supports both in-memory and persistent file-backed databases.
	"""

	def __init__(self, Base, root=None, *, db_path=None):
		self._Base = Base
		# the root object that we add to the session under a TrussBase instance
		self._root = root
		self._config_fn = getattr(root, '_truss_config_fn', None) \
			if root is not None else None
		self._db_path = db_path
		self._engine = None
		self._session: Session | None = None

	def __enter__(self):
		if self._db_path is not None:
			url = f'sqlite:///{self._db_path}'
		else:
			url = 'sqlite:///:memory:'
		self._engine = create_engine(url, echo=False)
		self._Base.metadata.create_all(self._engine)
		self._session = Session(self._engine, expire_on_commit=False)
		if self._root is not None:
			self._session.add(self._root)
			self._session.commit()
		return self

	def __exit__(self, exc_type, _exc_val, exc_tb):
		if self._session is not None:
			self._session.close()
		if self._engine is not None:
			self._engine.dispose()
		return False

	def upsert(self, obj, *, parent, field):  # noqa: C901
		"""
		Insert or update an object using its _unique_fields metadata.
		If a row matching the unique fields already exists, non-unique non-FK
		columns are updated in place. Otherwise the object is appended to the
		`getattr(parent,field)` object.
		"""
		assert self._session is not None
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
			.query(cls)  # pyright: ignore[reportOptionalMemberAccess]
			.filter_by(**filter_kwargs)
			.first())

		if existing:
			# update non-unique, non-FK columns
			mapper = class_mapper(cls)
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

		try:
			self._session.commit()  # pyright: ignore[reportOptionalMemberAccess]
		except sqlalchemy_exc.IntegrityError as e:
			self._session.rollback()  # pyright: ignore[reportOptionalMemberAccess]
			source = self._config_fn or 'unknown'
			# infer which column caused the conflict from the sqlite error
			#   message, which has the form:
			#     UNIQUE constraint failed: table.column
			detail = ''
			orig_msg = str(e.orig) if e.orig else ''
			if 'UNIQUE constraint failed:' in orig_msg:
				suffix = orig_msg.split('UNIQUE constraint failed:')[1]
				# parse table.column pairs
				conflict_cols = [
					part.strip().split('.')[-1]
					for part in suffix.split(',')]
				# query for the existing row that holds the conflicting value
				for col_name in conflict_cols:
					new_val = getattr(obj, col_name, None)
					if new_val is None:
						continue
					match = (self._session
						.query(cls)  # pyright: ignore[reportOptionalMemberAccess]
						.filter_by(**{col_name: new_val})
						.first())
					if match is None:
						continue
					# report which fields differ between the existing
					#   row and the incoming object
					diffs = []
					mapper = cls.__mapper__
					for col in mapper.columns:
						ck = col.key
						if ck == 'id' or ck.endswith('_id'):
							continue
						old_v = getattr(match, ck, None)
						new_v = getattr(obj, ck, None)
						if old_v != new_v:
							diffs.append(
								f'{ck}: {old_v!r} -> {new_v!r}')
					if diffs:
						detail = (
							f' (conflict on {col_name}={new_val!r},'
							f' existing row differs: {", ".join(diffs)})')
					else:
						detail = (
							f' (conflict on {col_name}={new_val!r},'
							f' row already exists with identical values)')
					break
			raise Exception(
				f'integrity error in {source}{detail}: {e}') from None

	@property
	def session(self):
		"""
		Return the raw SQLAlchemy session for advanced queries.
		"""
		return self._session

	def add_all(self, objects):
		"""
		Batch-insert a list of objects and commit.
		"""
		assert self._session is not None
		self._session.add_all(objects)
		self._session.commit()

	def query(self, cls):
		"""
		Return a TrussQuery for the given model class.
		"""
		return TrussQuery(self._session, cls)
