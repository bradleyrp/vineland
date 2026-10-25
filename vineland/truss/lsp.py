#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import io
import os
import re
import json
import logging
import warnings
import contextlib
from typing import Any
from pathlib import Path
from pygls.lsp.server import LanguageServer
from lsprotocol import types
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.exc import SAWarning
from pygls.workspace import TextDocument
from ruamel.yaml.comments import CommentedMap
from vineland.truss.truss import YAMLAlchemy
from vineland.truss.truss import make_truss_document
from vineland.truss.truss import get_natural_key
from vineland.truss.validate import validate_loaded
from vineland.truss.validate import validate_document
from vineland.truss.validate import TagError
from vineland.truss.validate import make_yaml_validator
from vineland.truss.schema import _snake_case
from vineland.truss.schema import schema_for
from vineland.truss.target import get_truss_target  # noqa: F401
import traceback

from typing import TYPE_CHECKING
if TYPE_CHECKING:
	from pygls.server import ServerErrors

# ATTRIBUTION: via anthropic claude code opus 4.6. the hooks integration,
#   including hover_bare, code_action_bare, _run_diagnostic_hook,
#   _hooked_schemas, _load_data_providers, and _make_diagnostic, was
#   contributed by AI. the pull-diagnostic LSP server, completions, and
#   definition features are human-authored

_SEVERITY_MAP = {
	'error': types.DiagnosticSeverity.Error,
	'warning': types.DiagnosticSeverity.Warning,
	'info': types.DiagnosticSeverity.Information,
	'hint': types.DiagnosticSeverity.Hint,
}

### SETTINGS

debug_yaml_keys_annotation = False
debug_database_dump = False
dev_row_completions = False
# default for whether the server emits missing-key and invalid-key diagnostics.
#   this is the per-server default, overridable via the constructor and the
#   --no-schema-keys command line flag. when the editor also runs LSP-yaml
#   against the generated JSON Schema, as in the Sublime setup, LSP-yaml reports
#   these keys and the truss server should be told to stand down to avoid
#   duplicate diagnostics. editors that run only the truss server, as in the
#   neovim setup, must leave this on
report_schema_keys_default = True

### GLOBALS

logger = logging.getLogger(__name__)

@contextlib.contextmanager
def _quiet_yaml_warnings():
	"""
	Suppress the ruamel warning for reused anchors while loading an editor
	buffer. A document being edited is reparsed on every change, so the
	warning would repeat on each keystroke and it says nothing the
	diagnostics do not already show.
	"""
	from ruamel.yaml.error import ReusedAnchorWarning
	with warnings.catch_warnings():
		warnings.simplefilter('ignore', category=ReusedAnchorWarning)
		yield

### CLI

def lsp_start(*,target_ask,extras=(),debug_mode=False,
		report_schema_keys=report_schema_keys_default):
	"""
	Build the language server for a schema target and serve it over stdio
	until the client disconnects. Use lsp_validate to check a single file from
	the command line instead.
	"""
	make_server(debug_mode=debug_mode,target=target_ask,extras=extras,
		report_schema_keys=report_schema_keys)
	if debug_mode:
		logger.setLevel(logging.DEBUG)
	server.start_io()

def lsp_validate(*,target,filename,debug_mode=False):
	"""
	Validate a YAML file against a truss schema from the command line.
	Runs the same validation pipeline as the LSP server and prints diagnostics
	to the terminal.
	"""
	from vineland.truss.validate import format_errors
	state = LSPState(target=target,debug_mode=debug_mode)
	if state.base is None:
		print(f'failed to load schema from {target}')
		return
	filename = Path(filename).expanduser().resolve()
	with open(filename) as fp:
		text = fp.read()
	doc = MockLSPServerDocument(filename)
	# step 1: parse and validate the document against the schema. the tag
	#   universe spans the primary and any extra targets so a document tagged by
	#   an extra schema is not reported as an unrecognized tag
	try:
		catalog,errors = validate_document(
			text,state.base,doc=doc,known_tags=state.known_tags)
	except Exception as e:
		print(f'failed to parse YAML: {e}')
		return
	# step 2: report schema errors (missing keys, invalid keys, bad tags)
	if errors:
		print(format_errors(errors))
	# step 3: database validation (unique constraints, foreign keys)
	validate_err = []
	if not errors:
		validate_err = state.update_database(catalog_y=catalog)
		if validate_err:
			print('database validation errors:')
			for item in validate_err:
				refined_path,key = refine_db_error(item,catalog)
				path_str = ' > '.join(str(p) for p in refined_path) or 'root'
				key_str = f'.{key}' if key else ''
				print(f'  (path: {path_str}{key_str}):\n    {item["detail"]}')
	if not errors and not validate_err:
		print('no errors')

### UTILITY

def _header_tokens(lines):
	"""
	Return the whitespace-delimited tokens of the first line that is not blank
	and not a comment. Tags are matched as whole tokens rather than as
	substrings, otherwise a tag that is a prefix of another tag matches the
	wrong document, such as !food on a !foodlog header.
	"""
	for line in lines:
		stripped = line.strip()
		if stripped and not stripped.startswith('#'):
			return set(line.split())
	return set()

def try_add(session, obj):
	"""
	Atomic database add and flush. Works with `bulk_insert_isolated`.
	"""
	regex_e = (
		r"Object of type <.*?> not in session, "
		r"add operation along '.*?.document' won't proceed")
	try:
		session.add(obj)
		with warnings.catch_warnings():
			warnings.filterwarnings(
				"ignore",
				category=SAWarning,
				message=regex_e)
			session.flush()
	except Exception as exc:
		session.rollback()
		return False, exc
	else:
		return True, None

def bulk_insert_isolated(session, objs):
	"""
	Add individual rows and report individual errors
	"""
	# via gpt-oss-20B
	added, failed = [], []
	# note that we originally included `with session.begin()` here but this
	#   triggers: SAWarning: Object of type <Document> not in session, add
	#     operation along 'Author.document' won't proceed
	for obj in objs:
		with session.begin_nested():
			is_add, exc = try_add(session, obj)
			if is_add:
				added.append(obj)
			else:
				failed.append((obj,exc))
	return added, failed

def refine_db_error(err,catalog_y):
	"""
	Narrow the database error to the object.
	Try to narrow a database error to the specific nested object and key that
	caused it, rather than reporting on the top-level parent. Parses constraint
	error messages of the form "table.column" and searches the catalog subtree
	for the offending object.
	Returns (path, key) where path is the refined catalog path and key is the
	column name (or None if we cannot refine).
	"""
	parent_path = err['path']
	detail = str(getattr(err['error'],'orig',err['error']))
	match = re.match(
		r'(?:NOT NULL|UNIQUE) constraint failed: (\w+)\.(\w+)',detail)
	if not match:
		return parent_path, None
	table_name,column_name = match.groups()
	# if the error is on the same table as the parent, refine to the key
	if err['item'].__tablename__ == table_name:
		return parent_path, column_name
	# search the catalog for nested objects of this table type under the parent
	#   path. for NOT NULL errors, check which object actually has the null
	#   value, since there may be multiple objects of the same type
	candidates = []
	for node_path,node in catalog_y.nodes.items():
		if (isinstance(node,YAMLAlchemy)
			and node.__tablename__ == table_name
			and len(node_path) > len(parent_path)
			and node_path[:len(parent_path)] == parent_path):
			candidates.append((node_path,node))
	if len(candidates) == 1:
		return candidates[0][0], column_name
	# when there are multiple candidates, find the one with a null value
	#   for the offending column
	for node_path,node in candidates:
		val = getattr(node,column_name,None)
		if val is None:
			return node_path, column_name
	# fall back to the first candidate if we cannot determine the culprit
	if candidates:
		return candidates[0][0], column_name
	return parent_path, None

def _collect_values(data, table_key, nk):
	"""
	Recursively collect natural key values from raw YAML data for a given table
	key. handles nested tables (e.g. articles under authors).
	"""
	found = []
	if isinstance(data, dict):
		for k, v in data.items():
			if k == table_key and isinstance(v, list):
				for entry in v:
					if isinstance(entry, dict):
						val = entry.get(nk)
						if val is not None:
							found.append(str(val))
			else:
				found.extend(_collect_values(v, table_key, nk))
	elif isinstance(data, list):
		for entry in data:
			found.extend(_collect_values(entry, table_key, nk))
	return found

def _find_root_cause(data):
	"""
	Dig through nested data from a failed construction to find the innermost
	placeholder with a useful error message. Returns the error string or None.
	"""
	from vineland.truss.truss import YAMLAlchemyPlaceHolder
	if isinstance(data, dict):
		for v in data.values():
			if isinstance(v, YAMLAlchemyPlaceHolder):
				exc = getattr(v, '_exception_report', None)
				if exc:
					inner = _find_root_cause(exc['data'])
					if inner:
						return inner
					msg = str(exc['exception'])
					if '_sa_instance_state' not in msg:
						return msg
			elif isinstance(v, list):
				for item in v:
					if isinstance(item, YAMLAlchemyPlaceHolder):
						exc = getattr(item, '_exception_report', None)
						if exc:
							inner = _find_root_cause(exc['data'])
							if inner:
								return inner
							msg = str(exc['exception'])
							if '_sa_instance_state' not in msg:
								return msg
	return None

def _find_parent_table(data, cursor_line):
	"""
	Find the table containing the cursor by walking the structured YAML data and
	checking ruamel.yaml line positions. returns the table key (e.g.
	'article_tag') or None.
	"""
	# collect (start_line, table_key) for every entry in the document
	entries = []
	_collect_entry_lines(data, entries)
	entries.sort(key=lambda x: x[0])
	# the parent is the last entry whose start line is at or before the cursor
	parent = None
	for start_line, table_key in entries:
		if start_line <= cursor_line:
			parent = table_key
		else:
			break
	return parent

def _collect_entry_lines(data, out, parent_key=None):
	"""
	Walk the YAML structure and collect (line, table_key) pairs for every dict
	entry found under a list.
	"""
	if isinstance(data, dict):
		for k, v in data.items():
			if isinstance(v, list):
				for entry in v:
					if isinstance(entry, CommentedMap):
						out.append((entry.lc.line, k))
					_collect_entry_lines(entry, out, k)
			else:
				_collect_entry_lines(v, out, k)
	elif isinstance(data, list):
		for entry in data:
			_collect_entry_lines(entry, out, parent_key)

### CLASSES

class LSPState:
	"""
	Class that hosts the current state of the database.
	"""
	def __init__(self,*,target,filename=None,debug_mode=False):
		self.debug_mode = debug_mode
		self.target = target
		self.tables = {}
		self.base: Any = None
		self.engine: Any = None
		self.joiner = {}
		self.index = {}
		self.coords2to1: Any = None
		self.do_exist_check = False
		self.extra_indexes = []
		# bases of the extra targets, used to validate a document whose root
		#   is tagged by one of their tables
		self.extra_bases = []
		# additions for semantic hooks
		self.extra_schemas = []
		self.provider_data = {}
		self.get_truss(self.target)
		# quiet failure to protect the LSP server if we cannot load the Base
		#   without this protection. it spams the user with repetitive failures
		if self.base is None:
			return
		self.get_engine()
		self.get_tables()
		# on subsequent, ensuing iterations, we clear the database
		self.ensuing = False

	def get_truss(self,target):
		"""
		Attach the truss objects to YAML.
		"""
		if target is None:
			raise AssertionError
		try:
			self.base = get_truss_target(target)
		except Exception as exc:
			logger.critical(
				f'quiet failure to prevent repetitive LSP crashes because we '
				f'cannot import module {target}, exception: {exc}')
			self.base = None
			return
		# trigger lazy finalization before make_truss_document so DSL
		#   wrappers resolve to a real SQLAlchemy DeclarativeBase
		self.base.__tables__  # noqa: B018
		make_truss_document(self.base)
		# after we get truss objects we build YAML instances
		from vineland.truss.truss import get_yaml
		self.yaml = get_yaml(self.base)
		self.yaml_validator = make_yaml_validator(self.base)

	def add_extra_target(self, target):
		"""
		Load an additional schema target and merge its templates into the index.
		Extracts templates for autocompletion without creating a document
		wrapper, avoiding conflicts with the primary target.
		"""
		try:
			base = get_truss_target(target)
		except Exception as exc:
			logger.critical(
				f'quiet failure loading extra target {target}: {exc}')
			return
		base.__tables__  # noqa: B018
		self.extra_bases.append(base)
		extra_index = {}
		for name, cls in base.__tables__.items():
			key = getattr(cls, '__tablename__', name)
			if key == 'document':
				continue
			extra_index[key] = dict(cls=cls)
			table = base.metadata.tables.get(key)
			if table is None:
				continue
			cols = [c.name for c in table.columns
				if c.name not in ('id', 'document_id')
				and not c.foreign_keys]
			fk_targets = getattr(cls, '_fk_targets', {})
			if fk_targets:
				fk_col_to_base = {
					fk_col: base_name
					for base_name, (fk_col, _)
					in fk_targets.items()}
				cols = [fk_col_to_base.get(c, c)
					for c in cols]
			lines = [f'- !{key}']
			for col in cols:
				lines.append(f'  {col}:')
			for rel in cls.__mapper__.relationships:
				if rel.direction.name != 'ONETOMANY':
					continue
				rel_table = rel.mapper.class_.__tablename__
				if rel_table not in base.__tables__:
					continue
				lines.append(f'  {rel.key}:')
				lines.append(f'  - !{rel_table}')
				child_table = base.metadata.tables.get(
					rel_table)
				if child_table is not None:
					child_cols = [
						c.name for c in child_table.columns
						if c.name not in (
							'id', 'document_id')
						and not c.foreign_keys]
					for cc in child_cols:
						lines.append(f'    {cc}:')
			text_out = '\n'.join(lines) + '\n'
			extra_index[key]['template'] = text_out
		self.index.update(extra_index)
		extra_schema = schema_for(base, default=None)
		if extra_schema is not None:
			self.extra_schemas.append(extra_schema)

	@property
	def schema(self):
		"""
		Return the Schema object attached to the Base, or None.
		"""
		return schema_for(self.base, default=None)

	@property
	def all_schemas(self):
		"""
		Return the primary schema plus any extra schemas that have hooks
		registered.
		"""
		schemas = []
		primary = self.schema
		if primary is not None:
			schemas.append(primary)
		schemas.extend(self.extra_schemas)
		return schemas

	@property
	def known_tags(self):
		"""
		Return the union of YAML tags recognized across every loaded schema.

		The language server may load a primary schema plus extra targets, and a
		document is often tagged by one of those extra schemas. Tag validation
		must therefore span all of them, not just the primary base, otherwise a
		document tagged by an extra schema reports a spurious unrecognized-tag
		error. self.index already holds one entry per table across the primary
		and every extra target, including the document wrapper, so it supplies
		the table tags. Custom tags come from each schema directly.
		"""
		tags = {f'!{name}' for name in self.index}
		for schema in self.all_schemas:
			for tag in schema.yaml_custom_tags:
				tags.add(tag.split()[0])
		return tags

	def schema_artifact_drift(self):
		"""
		Return a warning message when the generated .truss-schema.json next to
		the schema file is out of date with the live schema, otherwise None.

		The JSON Schema that LSP-yaml validates against is a static snapshot
		generated from the schema, so editing the schema without regenerating it
		leaves the editor validating against stale tags and keys with no other
		signal. The live schema loaded by this server is the source of truth, so
		comparing it against the on-disk artifact detects that drift. The result
		is cached by the artifact's modification time so repeated parses do not
		regenerate the schema, and so the warning clears once the artifact is
		regenerated. Import-string targets and sandboxes without the artifact
		are skipped.
		"""
		target = self.target
		if not (isinstance(target, str) and target.endswith('.py')):
			return None
		schema_dir = os.path.dirname(
			os.path.abspath(os.path.expanduser(target)))
		artifact = os.path.join(schema_dir, '.truss-schema.json')
		try:
			mtime = os.path.getmtime(artifact)
		except OSError:
			return None
		cache = getattr(self, '_artifact_drift_cache', None)
		if cache is not None and cache[0] == mtime:
			return cache[1]
		message = None
		try:
			with open(artifact) as fp:
				on_disk = json.load(fp)
			from vineland.truss.jsonschema import generate_json_schema
			current = generate_json_schema(
				self.base, title=on_disk.get('title'))
			if current != on_disk:
				message = (
					'.truss-schema.json is out of date with the schema; '
					'regenerate the editor configuration with '
					'"vv truss lsp sandbox" so tag and key validation stay '
					'in sync')
		except Exception:
			# a drift check must never crash the server, so fall back to no
			#   warning if the artifact cannot be read or the schema cannot be
			#   regenerated for comparison
			message = None
		self._artifact_drift_cache = (mtime, message)
		return message

	def _hooked_schemas(self, document, hook_name):
		"""
		Return schemas whose tag appears in the header line of the document and
		that have both a raw_parser and the named hook. The header line is the
		first line that is not blank and not a comment, so a leading comment
		does not disable the hooks. hook_name is one of Schema.HOOK_NAMES.
		"""
		first_tokens = _header_tokens(document.lines)
		return [s for s in self.all_schemas
			if s.hook('raw_parser')
			and s.hook(hook_name)
			and any(t.split()[0] in first_tokens
				for t in s.yaml_custom_tags)]

	def extra_base_for(self, document):
		"""
		Return the extra base whose table tag opens the document, or None. A
		document rooted in a table of an extra schema, such as a settings file
		holding one tagged row, is validated against that schema instead of the
		primary, since the primary YAML instance does not construct its tags.
		"""
		tokens = _header_tokens(document.lines)
		for base in self.extra_bases:
			for name, cls in base.__tables__.items():
				key = getattr(cls, '__tablename__', name)
				if key != 'document' and f'!{key}' in tokens:
					return base
		return None

	def _load_data_providers(self):
		"""
		Run registered data provider functions from all schemas and store
		results for use by hover and diagnostic hooks.
		"""
		for schema in self.all_schemas:
			for name, func in schema.data_providers.items():
				try:
					self.provider_data[name] = func()
				except Exception as exc:
					logger.warning(
						f'data provider {name!r} failed: {exc}')

	def get_tables(self):
		"""
		Unpack tables from the schema
		"""
		# index the tables
		self.tables = self.base.metadata.tables
		self.index = {}
		for name,item in self.base.get_tables(include_document=True).items():
			# build an empty instance so the YAML dump below produces a
			#   template listing every field for the completion snippet. this
			#   instance is never added to a session
			obj = item()
			key = obj.__tablename__
			# save the class object
			self.index[key] = dict(cls=item)
			string_stream = io.StringIO()
			try:
				self.yaml.dump([obj],string_stream)
			except Exception:
				# join tables (sqlalchemy.Table) cannot be dumped by the YAML
				#   representer because their columns are bare foreign keys.
				#   generate a fallback template from the table's column names
				table = self.tables.get(key)
				if table is not None:
					cols = [c.name for c in table.columns
						if c.name not in ('id','document_id')]
					# for join tables, use base names instead of FK column names
					#   so the template shows e.g. `article:` instead of
					#     `article_id:`
					fk_targets = getattr(item, '_fk_targets', {})
					if fk_targets:
						fk_col_to_base = {fk_col: base_name
							for base_name, (fk_col, _) in fk_targets.items()}
						cols = [fk_col_to_base.get(c, c) for c in cols]
					lines = [f'- !{key}']
					for col in cols:
						lines.append(f'  {col}:')
					text_out = '\n'.join(lines) + '\n'
					self.index[key]['template'] = text_out
				continue
			text_out = string_stream.getvalue()
			string_stream.close()
			# replace FK column names with base names so the template
			#   shows e.g. `article:` instead of `article_id:`
			fk_targets = getattr(item, '_fk_targets', {})
			for base_name, (fk_col, _) in fk_targets.items():
				text_out = text_out.replace(
					f'  {fk_col}:', f'  {base_name}:')
			template_fields = getattr(item, '__template_fields__', None)
			if template_fields is not None:
				allowed = set(template_fields)
				filtered = []
				for tl in text_out.split('\n'):
					if tl.startswith('- !') or not tl.strip():
						filtered.append(tl)
						continue
					field = tl.split(':')[0].strip()
					if field in allowed:
						filtered.append(tl)
				text_out = '\n'.join(filtered)
			self.index[key]['template'] = text_out

	def get_engine(self):
		"""
		Get an in-memory engine for database validation.
		"""

		# dev: set a file which can be useful for dumping the data during
		#   development or debugging, to inspect the database
		if self.debug_mode:
			import tempfile
			self.db_debug_fn = os.path.join(
				tempfile.gettempdir(), 'truss-lsp-debug.db')
			if os.path.isfile(self.db_debug_fn):
				os.remove(self.db_debug_fn)
			self.engine = create_engine(
				f'sqlite+pysqlite:///{self.db_debug_fn}',
				echo=False)
		else:
			self.engine = create_engine(
				'sqlite+pysqlite:///:memory:',
				echo=False,)
		logger.debug(f'engine id: id({id(self.engine)})')
		# enforce foreign keys in order to handle validation
		# via: https://stackoverflow.com/a/15542046
		# note that this only emits warnings and not errors, hence it can work
		#   with the LSP, however it does these in sequence as data is loaded
		#   into the database. what this means is that you can load a join table
		#   row before the targets of its foreign key exist, but as soon as you
		#   get an error, it will stop loading the data
		# after adding this feature, we have to catch different exceptions
		#   during the audit_database and update_database steps and convey them
		#   to the LSP so they show up in the editor
		# listen on this engine instance rather than the Engine class so the
		#   listener is disposed with the engine instead of accumulating on
		#   every rebuild
		from sqlalchemy import event
		from sqlite3 import Connection as SQLite3Connection
		@event.listens_for(self.engine, "connect")
		def _set_sqlite_pragma(dbapi_connection, _connection_record):
			if isinstance(dbapi_connection, SQLite3Connection):
				cursor = dbapi_connection.cursor()
				cursor.execute("PRAGMA foreign_keys=ON;")
				cursor.close()
		self.base.metadata.create_all(self.engine)

	def update_database(self,catalog_y):
		"""
		Update the database to validate individual objects.
		"""
		# on subsequent execution, we expunge the database. note that this pairs
		#   with the code that runs above which also removes the weakref in each
		#   subclass of the DeclarativeBase, see self.ensuing where we delete
		#   the data from __rows__
		if self.ensuing:
			with Session(self.engine,
				expire_on_commit=False).no_autoflush as session:
				session.expunge_all()
			self.engine.dispose()
			self.get_engine()

		validate_err = []
		logger.debug('starting database update')
		# collect all YAMLAlchemy nodes from the catalog and build a reverse
		#   map from object to path for error reporting
		heap_items = [(path,item) for path,item in catalog_y.nodes.items()
			if isinstance(item,YAMLAlchemy)]
		heap_items_r = dict([(j,i) for i,j in heap_items])
		# only insert top-level objects (direct children of the document
		#   keys, at path depth 2 e.g. ('author', 0)) and let SQLAlchemy
		#   cascade handle nested objects. inserting all rows from __rows__
		#   causes duplicate insertions because cascade already processes
		#   children when a parent is added to the session
		heap_alt = [item for path,item in heap_items
			if len(path) == 2 and item.__tablename__ != 'document']
		# separate join table items from regular items so we can insert
		#   regular items first, resolve string references, then insert
		#   join table items
		heap_regular = [item for item in heap_alt
			if not getattr(type(item), '_is_join_table', False)]
		heap_join = [item for item in heap_alt
			if getattr(type(item), '_is_join_table', False)]
		logger.debug(
			f'top-level rows: {len(heap_regular)} regular, '
			f'{len(heap_join)} join')
		with Session(self.engine,
			expire_on_commit=False).no_autoflush as session:
			# insert regular items first
			added,failed = bulk_insert_isolated(
				session=session,objs=heap_regular)
			for item, exc in failed:
				path = heap_items_r[item]
				detail = getattr(exc, '_sql_message', lambda: str(exc))()
				# refine placeholder errors into user-facing messages
				if 'YAMLAlchemyPlaceHolder' in detail:
					detail = (
						'a nested object failed to construct '
						'(check for typos or missing fields)')
				validate_err.append(dict(
					path=path,
					item=item,
					error=exc,
					detail=detail,))
			# resolve string references in join table entries now that parent
			#   objects have IDs
			if heap_join:
				from vineland.truss.preprocess import resolve_join_refs
				ref_errors = resolve_join_refs(session, self.base)
				for ref_err in ref_errors:
					inst = ref_err['instance']
					path = heap_items_r.get(inst, ())
					validate_err.append(dict(
						path=path,
						item=inst,
						error=Exception(ref_err['message']),
						detail=ref_err['message'],))
			# insert join table items independently so each constraint
			#   violation is reported even when regular items also fail
			if heap_join:
				added_j, failed_j = bulk_insert_isolated(
					session=session, objs=heap_join)
				added.extend(added_j)
				for item, exc in failed_j:
					path = heap_items_r[item]
					detail = getattr(
						exc, '_sql_message', lambda: str(exc))()
					validate_err.append(dict(
						path=path,
						item=item,
						error=exc,
						detail=detail,))

		# previously filtered subsequent errors but now we implemented a
		#   rollback strategy instead:
		#     getattr(i['error'],'code',None) != '7s2a'
		logger.debug(f'added: {added}')
		if failed:
			logger.debug(f'failed: {failed}')
		if not self.ensuing:
			self.ensuing = True
		return validate_err

	def audit_database(self):
		"""
		Dump the database to YAML for inspection.
		"""
		with Session(self.engine,expire_on_commit=False):
			doc = self.base.tables['document']
			# dump to yaml for review
			string_stream = io.StringIO()
			# dev: cannot use state.yaml here for some reason, or we get an
			#   error "ValueError: I/O operation on closed file" so we get
			#   another YAML instance
			self.yaml.dump(doc,string_stream)
			text_out = string_stream.getvalue()
			logger.debug(f'dumping data:\n{text_out}')
			string_stream.close()

class MockLSPServerDocument:
	def __init__(self,path):
		"""
		Mock the `document` sent to the `LanguageServer` for testing.
		"""
		if path is None:
			raise AssertionError
		self.uri = Path(path).expanduser().resolve()
		with open(path) as fp:
			text = fp.read()
		self.source = text
		self.lines = text.splitlines()
		self.version = None

def make_server(target,extras=(),**kwargs):
	"""
	Prepare the global `server` variable to decorate LSP utility functions.
	"""
	global server
	# pull server biolerplate via:
	#   pygls.readthedocs.io/en/latest/servers/examples/pull-diagnostics.html
	server = PullDiagnosticServer(
		"diagnostic-server", "v1",
		target=target,
		extras=extras,
		debug_mode=kwargs.get('debug_mode',False),
		report_schema_keys=kwargs.get(
			'report_schema_keys',report_schema_keys_default),)
	global did_open
	global did_change
	global document_diagnostic
	global workspace_diagnostic
	global completions
	did_open = server.feature(
		types.TEXT_DOCUMENT_DID_OPEN)(
			did_open_bare)
	did_change = server.feature(
		types.TEXT_DOCUMENT_DID_CHANGE)(
			did_change_bare)
	document_diagnostic = server.feature(
		types.TEXT_DOCUMENT_DIAGNOSTIC,
		types.DiagnosticOptions(
			identifier="pull-diagnostics",
			inter_file_dependencies=False,
			workspace_diagnostics=True,),)(
				document_diagnostic_bare)
	workspace_diagnostic = server.feature(
		types.WORKSPACE_DIAGNOSTIC)(
			workspace_diagnostic_bare)
	completions = server.feature(
		types.TEXT_DOCUMENT_COMPLETION,
		types.CompletionOptions(trigger_characters=['!', ':', ' ']),)(
			completions_bare)
	global definition
	definition = server.feature(
		types.TEXT_DOCUMENT_DEFINITION)(
			definition_bare)
	global hover
	hover = server.feature(
		types.TEXT_DOCUMENT_HOVER)(
			hover_bare)
	global code_action
	code_action = server.feature(
		types.TEXT_DOCUMENT_CODE_ACTION)(
			code_action_bare)

### LSP PULL SERVER

class PullDiagnosticServer(LanguageServer):

	def __init__(self, *args, target=None, extras=(), **kwargs):
		logger.debug('building PullDiagnosticServer')
		self.debug_mode = kwargs.pop('debug_mode',False)
		# whether this server reports missing-key and invalid-key diagnostics.
		#   turn off when an LSP-yaml peer already reports them to avoid
		#   duplicates
		self.report_schema_keys = kwargs.pop(
			'report_schema_keys',report_schema_keys_default)
		super().__init__(*args, **kwargs)
		self.diagnostics = {}
		self.state = LSPState(target=target,debug_mode=self.debug_mode)
		for extra in extras:
			self.state.add_extra_target(extra)
		self.state._load_data_providers()
		# the raw tree of each parsed document keyed by uri, read by the
		#   completion and definition handlers for the document they serve
		self.data_raw_by_uri = {}
		logger.debug('building PullDiagnosticServer done')

	def data_raw_for(self, uri):
		"""
		Return the last successfully parsed raw YAML tree for a document, or
		None when the document has not parsed yet.
		"""
		return self.data_raw_by_uri.get(uri)

	def report_server_error(
		self, error: Exception,
		source: ServerErrors):
		# report full traceback to the LSP log panel in Sublime
		traceback.print_exc()
		# original reporting method
		self.window_show_message(
			types.ShowMessageParams(
				message=f"Error in server: {error}",
				type=types.MessageType.Error,))

	def parse(self, document: TextDocument | Any):
		"""
		Validate the raw YAML file before sending it to the database.
		"""
		# quiet failure to protect the LSP server if we cannot load the Base
		if self.state.base is None:
			logger.critical('cannot parse because we cannot load the schema')
			return
		logger.debug('starting parse')
		# the data_raw variable holds the YAML independent of the database
		_, previous = self.diagnostics.get(document.uri, (0, []))
		diagnostics = []
		try:
			with _quiet_yaml_warnings():
				data_raw = self.state.yaml_validator.load(document.source)
		except Exception as e:
			logger.warning(f'failed to parse YAML with exception: {e}')
			lines = document.lines
			n_lines = len(lines)
			last_len = len(lines[-1]) if lines else 0
			diagnostics.append(
				types.Diagnostic(
					message=f'failed to parse YAML, exception: {e}',
					severity=types.DiagnosticSeverity.Error,
					range=types.Range(
						start=types.Position(
							line=0, character=0),
						end=types.Position(
							line=max(n_lines - 1, 0),
							character=max(last_len - 1, 0)))))
		else:
			self.data_raw_by_uri[document.uri] = data_raw
			# once we process the yaml, we send it to the validator
			diagnostics = self.parse_validate(
				document=document,
				diagnostics=diagnostics,
				data_raw=data_raw,
				debug_mode=self.debug_mode)
		diagnostics = self._run_diagnostic_hook(document, diagnostics)
		# warn once, at the top of the file, when the generated JSON Schema no
		#   longer matches the live schema, since a stale artifact silently
		#   validates against out-of-date tags and keys
		drift = self.state.schema_artifact_drift()
		if drift:
			diagnostics = [types.Diagnostic(
				message=drift,
				severity=types.DiagnosticSeverity.Warning,
				range=types.Range(
					start=types.Position(line=0, character=0),
					end=types.Position(line=0, character=0)))] + diagnostics
		if previous != diagnostics:
			self.diagnostics[document.uri] = (document.version, diagnostics)
		return diagnostics

	def _make_diagnostic(self, message, severity_str, line_idx,
			line_text, default_severity='warning'):
		"""
		Build a types.Diagnostic from hook output fields.
		"""
		severity = _SEVERITY_MAP.get(
			severity_str or default_severity,
			_SEVERITY_MAP[default_severity])
		return types.Diagnostic(
			message=message,
			severity=severity,
			range=types.Range(
				start=types.Position(
					line=line_idx, character=0),
				end=types.Position(
					line=line_idx,
					character=len(line_text))))

	def _run_diagnostic_hook(self, document, diagnostics):
		"""
		Run per-line and document-level diagnostic hooks, parsing each line once
		per schema.
		"""
		hooked = self.state._hooked_schemas(
			document, 'diagnostic_hook')
		doc_hooked = self.state._hooked_schemas(
			document, 'document_diagnostic_hook')
		if not hooked and not doc_hooked:
			return diagnostics
		# schemas that need parsed lines for either hook type
		need_parse = set(id(s) for s in hooked) | set(
			id(s) for s in doc_hooked)
		all_schemas = {id(s): s for s in hooked + doc_hooked}
		all_parsed = {id(s): [] for s in doc_hooked}
		for line_idx, line in enumerate(document.lines):
			for sid, schema in all_schemas.items():
				if sid not in need_parse:
					continue
				parsed = schema.hook('raw_parser')(line)
				if parsed is None:
					continue
				if schema in hooked:
					results = schema.hook('diagnostic_hook')(
						parsed, self.state.provider_data)
					for item in (results or []):
						diagnostics.append(
							self._make_diagnostic(
								item['message'],
								item.get('severity'),
								line_idx, line))
				if sid in all_parsed:
					all_parsed[sid].append(
						(line_idx, parsed))
		for schema in doc_hooked:
			results = schema.hook('document_diagnostic_hook')(
				all_parsed[id(schema)],
				self.state.provider_data)
			for item in (results or []):
				li = item.get('line', 0)
				line_text = (document.lines[li]
					if li < len(document.lines) else '')
				diagnostics.append(
					self._make_diagnostic(
						item['message'],
						item.get('severity'),
						li, line_text,
						default_severity='hint'))
		return diagnostics

	def parse_validate(  # noqa: C901
		self,*,document,diagnostics,data_raw,debug_mode=False):
		"""
		Parse and validate the loaded, raw YAML document for compatibility with
		our database.
		"""
		diagnostics = []
		# previously tried to wrap all of the constructors in a function to
		#   validate the data, but this strategy was displaced with a more
		#   direct method in which we try to read the YAML and load it into the
		#   database and then collect exceptions along the way
		global session

		# clean the database rows attached to the Tables, subclassed from our
		#   DeclarativeBase, each time the LSP runs
		if self.state.ensuing:
			for name in self.state.index:
				cls = self.state.index[name]['cls']
				# note that this was the site of an interesting issue in which
				#   rows were retained in our __rows__ dictionary for each Table
				#   in a stochastic fashion when we deleted only the dead
				#   weakref objects in this loop. this suggests that there was
				#   some kind of in-memory persistence between these objects and
				#   the database and its session. I still don't understand the
				#   stochasticity but it is easy enough to clear things here
				for i in self.state.base.__rows__[cls]:
					del i
				self.state.base.__rows__[cls] = []

		logger.debug('starting yaml_validator load')
		with Session(self.state.engine,expire_on_commit=True) as session:
			logger.debug(document.source)
			with _quiet_yaml_warnings():
				data = self.state.yaml.load(document.source)
			logger.debug(data)
			logger.debug('done loading YAML')

		# STEP 1: build the catalog and collect schema errors using the shared
		#   validation entry point, so the server, the command line validator,
		#   and truss_load all check documents the same way. the tag universe is
		#   the union across the primary and every extra target, so a document
		#   tagged by an extra schema is not reported as an unrecognized tag
		# a document rooted in a table of an extra schema is validated against
		#   that schema. no JSON Schema describes a tagged root, so its keys are
		#   reported even when report_schema_keys defers them to LSP-yaml, and
		#   the database stage, which covers the primary schema, is skipped
		extra_base = self.state.extra_base_for(document)
		report_keys = self.report_schema_keys
		if extra_base is not None:
			report_keys = True
			with _quiet_yaml_warnings():
				catalog_y,errs = validate_document(
					document.source,extra_base,doc=document,
					known_tags=self.state.known_tags)
		else:
			catalog_y,errs = validate_loaded(
				self.state.base,data_raw,data,doc=document,
				known_tags=self.state.known_tags)
		reported_ids = set()
		for err in errs:
			# report unrecognized tags, which have no corresponding model
			#   class and therefore carry no missing or extra key information
			if isinstance(err, TagError):
				# the tagged node was not constructed into an object, so its
				#   position comes from the raw tree via the shared helper
				#   rather than a separate inline lookup
				ii,jj,kk,ll = catalog_y.get_item_pos(err.path)
				diagnostics.append(
					types.Diagnostic(
						message=(
							f'unrecognized tag "{err.tag}" has no '
							f'corresponding model class; available tags: '
							f'{", ".join(err.known_tags)}'),
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,character=jj),
							end=types.Position(
								line=kk,character=ll))))
				continue
			# skip if we already reported this placeholder object
			exc = err.exception
			if exc:
				obj_id = id(exc.get('data'))
				if obj_id in reported_ids:
					continue
				reported_ids.add(obj_id)
			path = err.path
			keys_miss = err.missing
			keys_extra = err.extra
			logger.debug(dict(
				keys_miss=keys_miss,
				keys_extra=keys_extra,))
			# report missing and invalid key errors only when
			#   report_schema_keys is set; otherwise JSON Schema handles
			#   these via LSP-yaml with better messages
			if report_keys and keys_miss:
				ii,jj,kk,ll = catalog_y.get_item_pos(path)
				diagnostics.append(
					types.Diagnostic(
						message='\n'.join(
							f'missing key: {k}'
							for k in sorted(keys_miss)),
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,
								character=jj),
							end=types.Position(
								line=kk,
								character=ll))))
			if report_keys and keys_extra:
				for k in sorted(keys_extra):
					try:
						kl,kc = catalog_y.get_item_key_pos(path,k)[:2]
						line_text = catalog_y.lines[kl]
					except (KeyError, IndexError):
						kl,kc = catalog_y.get_item_pos(path)[:2]
						line_text = catalog_y.lines[kl]
					diagnostics.append(
						types.Diagnostic(
							message=f'invalid key: {k}',
							severity=types.DiagnosticSeverity.Error,
							range=types.Range(
								start=types.Position(
									line=kl,
									character=kc),
								end=types.Position(
									line=kl,
									character=len(line_text.rstrip('\n'))))))
			# skip cascade errors where the only problem is an un-constructed
			#   child; that child reports its own error. this is detected from
			#   the construction data rather than the exception text so it does
			#   not break when SQLAlchemy or ruamel change their error wording
			if not keys_miss and not keys_extra:
				if err.is_cascade:
					continue
				msg = str(err.exception['exception'])
				ii,jj,kk,ll = catalog_y.get_item_pos(path)
				diagnostics.append(
					types.Diagnostic(
						message=msg,
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,
								character=jj),
							end=types.Position(
								line=kk,
								character=ll))))

		# guard: check for any placeholders so we can skip step 2, which would
		#   crash when SQLAlchemy cascades into them. missing and extra key
		#   diagnostics are handled by JSON Schema via LSP-yaml
		from vineland.truss.truss import YAMLAlchemyPlaceHolder
		has_placeholders = any(
			isinstance(item, YAMLAlchemyPlaceHolder)
			for item in catalog_y.nodes.values())

		# STEP 2: enter the data into the database
		# withhold checking database errors until you resolve exception reports
		if extra_base is None and not diagnostics and not has_placeholders:

			validate_err = self.state.update_database(catalog_y=catalog_y)
			for item in validate_err:
				refined_path,key = refine_db_error(item,catalog_y)
				if key and refined_path in catalog_y.annotate['docpos']:
					try:
						ii,jj,kk,ll = catalog_y.get_item_key_pos(
							refined_path,key)
					except KeyError:
						ii,jj,kk,ll = catalog_y.get_item_pos(refined_path)
				else:
					ii,jj,kk,ll = catalog_y.get_item_pos(item['path'])
				diagnostics.append(
					types.Diagnostic(
						message=str(item['detail']),
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,
								character=jj),
							end=types.Position(
								line=kk,
								character=ll))))

		# deduplicate diagnostics by message and position
		seen = set()
		unique = []
		for d in diagnostics:
			key = (d.message, d.range.start.line, d.range.start.character)
			if key not in seen:
				seen.add(key)
				unique.append(d)
		return unique

### FEATURES

def _parse_with_progress(ls, doc):
	"""
	Run parse() with a work-done progress indicator so editors can show a
	spinner or status message during validation.
	"""
	import uuid
	token = str(uuid.uuid4())
	try:
		ls.work_done_progress.create(token)
	except Exception:
		# client may not support progress; fall back silently
		diagnostics = ls.parse(doc)
		ls.text_document_publish_diagnostics(
			types.PublishDiagnosticsParams(
				uri=doc.uri, diagnostics=diagnostics or []))
		return
	ls.work_done_progress.begin(token, types.WorkDoneProgressBegin(
		title='truss', message='validating...'))
	try:
		diagnostics = ls.parse(doc)
	finally:
		ls.work_done_progress.end(token, types.WorkDoneProgressEnd(
			message='done'))
	ls.text_document_publish_diagnostics(
		types.PublishDiagnosticsParams(
			uri=doc.uri, diagnostics=diagnostics or []))

def did_open_bare(
	ls: PullDiagnosticServer,
	params: types.DidOpenTextDocumentParams):
	"""
	Parse each document when it is opened.
	"""
	doc = ls.workspace.get_text_document(params.text_document.uri)
	_parse_with_progress(ls, doc)

def did_change_bare(
	ls: PullDiagnosticServer,
	params: types.DidOpenTextDocumentParams):
	"""
	Parse each document when it is changed.
	"""
	doc = ls.workspace.get_text_document(params.text_document.uri)
	_parse_with_progress(ls, doc)

def document_diagnostic_bare(
	ls: PullDiagnosticServer,
	params: types.DocumentDiagnosticParams):
	"""
	Handle pull diagnostic requests. Returns empty because diagnostics are
	delivered via push (publishDiagnostics) in the did_open and did_change
	handlers, which works across all editors.
	"""
	return types.FullDocumentDiagnosticReport(
		items=[], result_id="")

def workspace_diagnostic_bare(
	ls: PullDiagnosticServer,
	params: types.WorkspaceDiagnosticParams):
	"""
	Handle workspace diagnostic requests. Returns empty because diagnostics are
	delivered via push (publishDiagnostics).
	"""
	return types.WorkspaceDiagnosticReport(items=[])

def hover_bare(
	ls: PullDiagnosticServer,
	params: types.HoverParams):
	"""
	Provide hover information for raw entry strings. Tries each schema's
	raw_parser and hover_hook until one matches.
	"""
	doc = ls.workspace.get_text_document(params.text_document.uri)
	line_idx = params.position.line
	if line_idx >= len(doc.lines):
		return None
	line = doc.lines[line_idx]
	for schema in ls.state._hooked_schemas(doc, 'hover_hook'):
		parsed = schema.hook('raw_parser')(line)
		if parsed is None:
			continue
		text = schema.hook('hover_hook')(parsed, ls.state.provider_data)
		if text is None:
			continue
		return types.Hover(
			contents=types.MarkupContent(
				kind=types.MarkupKind.Markdown,
				value=text),
			range=types.Range(
				start=types.Position(line=line_idx, character=0),
				end=types.Position(
					line=line_idx, character=len(line))))
	return None

def code_action_bare(
	ls: PullDiagnosticServer,
	params: types.CodeActionParams):
	"""
	Provide code actions from schema hooks. Each hook receives the cursor line
	index, the document lines, and provider data, and returns actions with text
	edits.
	"""
	doc = ls.workspace.get_text_document(params.text_document.uri)
	line_idx = params.range.start.line
	if not doc.lines:
		return []
	actions = []
	for schema in ls.state._hooked_schemas(
			doc, 'code_action_hook'):
		results = schema.hook('code_action_hook')(
			line_idx, doc.lines, ls.state.provider_data)
		for item in (results or []):
			edits = []
			for edit in item.get('edits', []):
				edits.append(types.TextEdit(
					range=types.Range(
						start=types.Position(
							line=edit['start_line'],
							character=0),
						end=types.Position(
							line=edit['end_line'],
							character=0)),
					new_text=edit['text']))
			actions.append(types.CodeAction(
				title=item['title'],
				kind=types.CodeActionKind.QuickFix,
				edit=types.WorkspaceEdit(
					changes={
						params.text_document.uri: edits})))
	return actions

def completions_bare(  # noqa: C901
	ls: PullDiagnosticServer,
	params: types.CompletionParams):
	"""
	Offer completions for YAML tags and row lookups.
	"""
	document = ls.workspace.get_text_document(params.text_document.uri)
	current_line = document.lines[params.position.line].rstrip('\n')
	logger.debug(f'completions: current_line={repr(current_line)}')
	# FEATURE: autocomplete a yaml tag with a template
	# note that LSP-yaml will provide autocomplete options for these tags
	#   since they appear in yaml.customTags however those will not write
	#   the template into the file. the constructor type marks these with
	#   a "c" symbol to distinguish it
	# apparently using an identical label as the LSP-yaml autocomplete will
	#   override the identical autocomplete and allow us to use the template
	trigger_text = '- !'
	if current_line.endswith(trigger_text):
		logger.debug(f'completions: triggered on {repr(trigger_text)}')
		logger.debug(
			f'completions: index keys={list(ls.state.index.keys())}')
		# the edit range starts at the "!" the user just typed and extends to
		#   the current cursor position. as the user continues typing, the
		#   client stretches the end of this range to cover the additional text
		edit_start = types.Position(
			line=params.position.line,
			character=params.position.character - 1)
		items = []
		for key,entry in ls.state.index.items():
			if key == 'document':
				logger.debug('completions: skipping document table')
				continue
			template = entry.get('template')
			if template is None:
				logger.debug(f'completions: {key} has no template, skipping')
				continue
			# the template is a yaml dump of [obj] so it starts with "- !tag"
			#   and we strip the leading "- !" since the user has already typed
			#   it, then strip the trailing newline from the dump
			body = template.removeprefix(trigger_text).rstrip('\n')
			new_text = f'!{body}'
			logger.debug(
				f'completions: {key} template={repr(template)} '
				f'new_text={repr(new_text)}')
			items.append(types.CompletionItem(
				label=f'!{key}',
				text_edit=types.TextEdit(
					range=types.Range(
						start=edit_start,
						end=params.position),
					new_text=new_text),
				kind=types.CompletionItemKind.Constructor,
				insert_text_format=types.InsertTextFormat.Snippet))
		logger.debug(f'completions: returning {len(items)} items')
		return items
	# FEATURE: value completions for join table FK references
	# when the user types `article: ` on a join table row, offer
	#   completions from the natural key values of the target table.
	#   sublime triggers on space via auto_complete_triggers in the
	#   project settings rather than LSP trigger_characters
	stripped = current_line.strip()
	if (current_line.endswith(' ')
		and stripped.endswith(':') and not stripped.startswith('-')):
		field_name = stripped[:-1].strip()
		if field_name.isidentifier():
			logger.debug(f'value completions: field_name={field_name}')
			# find the parent table from the structured YAML data
			data_raw = ls.data_raw_for(document.uri)
			parent_tag = None
			if data_raw is not None:
				parent_tag = _find_parent_table(
					data_raw, params.position.line)
			logger.debug(f'value completions: parent_tag={parent_tag}')
			if parent_tag and parent_tag in ls.state.index:
				cls = ls.state.index[parent_tag]['cls']
				fk_targets = getattr(cls, '_fk_targets', {})
				if field_name in fk_targets:
					_, target_table = fk_targets[field_name]
					# find the ORM class for the target table
					target_cls = None
					for entry in ls.state.index.values():
						candidate = entry['cls']
						if candidate.__tablename__ == target_table:
							target_cls = candidate
							break
					if target_cls is not None:
						nk = get_natural_key(target_cls)
						if nk is not None:
							# collect natural key values from the raw data
							values = _collect_values(
								data_raw, target_table, nk)
							seen = set()
							items = []
							for val in values:
								if val not in seen:
									seen.add(val)
									items.append(types.CompletionItem(
										label=val,
										insert_text=val,
										filter_text=val,
										kind=(
											types.CompletionItemKind
											.Value),
										insert_text_format=(
											types.InsertTextFormat
											.PlainText)))
							logger.debug(
								f'value completions: returning '
								f'{len(items)} items')
							return items
	return []

def definition_bare(
	ls: PullDiagnosticServer,
	params: types.DefinitionParams):
	"""
	Jump from a YAML key to its definition in the Python schema source.
	"""
	import inspect
	document = ls.workspace.get_text_document(params.text_document.uri)
	current_line = document.lines[params.position.line].rstrip('\n')
	stripped = current_line.strip()
	# extract the key name from a line like "  roaster: value"
	if ':' not in stripped or stripped.startswith('-'):
		return None
	key_name = stripped.split(':')[0].strip()
	if not key_name.isidentifier():
		return None
	# find which table this key belongs to
	data_raw = ls.data_raw_for(document.uri)
	parent_tag = None
	if data_raw is not None:
		parent_tag = _find_parent_table(
			data_raw, params.position.line)
	if not parent_tag:
		# standalone flat schema: use the single table if there is one
		tables = [k for k in ls.state.index
			if k != 'document']
		if len(tables) == 1:
			parent_tag = tables[0]
	if not parent_tag or parent_tag not in ls.state.index:
		return None
	# find the blueprint class for this table
	schema_obj = schema_for(ls.state.base, default=None)
	if schema_obj is None:
		return None
	blueprint = None
	for bp_name, bp in schema_obj.blueprints.items():
		bp_table = bp.__dict__.get(
			'__tablename__', _snake_case(bp_name))
		if bp_table == parent_tag:
			blueprint = bp
			break
	if blueprint is None:
		return None
	# find the source line for this field
	try:
		source_file = inspect.getfile(blueprint)
		source_lines, start_line = inspect.getsourcelines(blueprint)
	except (TypeError, OSError):
		return None
	target_line = None
	for i, line in enumerate(source_lines):
		# match "field_name:" or "field_name =" at class body indent
		line_stripped = line.strip()
		if (line_stripped.startswith(f'{key_name}:')
			or line_stripped.startswith(f'{key_name} :')):
			target_line = start_line + i - 1
			break
	if target_line is None:
		return None
	return types.Location(
		uri=Path(source_file).as_uri(),
		range=types.Range(
			start=types.Position(
				line=target_line, character=0),
			end=types.Position(
				line=target_line, character=0)))

### SANDBOX

def make_sandbox(*,path,config=None,schema_file='schema.py'):
	"""
	Create a folder with editor configurations for working with a YAML file via
	the truss LSP. This is the single-schema form of the editor writer: the
	schema file in the directory is the only target and every YAML file in
	the directory is validated against it. Generates a Sublime Text project,
	a Helix per-project config, a Neovim init, a JSON Schema for LSP-yaml, and
	a makefile, with relative paths so the directory is relocatable.
	"""
	from vineland.truss.editor import EditorSpec
	from vineland.truss.editor import SchemaSpec
	from vineland.truss.editor import write_editor_configs
	path_script = os.path.join(path,schema_file)
	if not os.path.isfile(path_script):
		raise Exception(f'cannot find {path_script}')
	spec = EditorSpec(
		name=os.path.basename(os.path.abspath(path)),
		root=Path(path),
		schemas=[SchemaSpec(target=schema_file)])
	return write_editor_configs(spec)

_DEMO_REGISTRY = """\
# truss store registry for the demo project, read by "vv truss editor" to
#   write the editor files. library.py is the primary target, so the language
#   server checks keys and database constraints in data/library.yaml. the
#   timesheet and the settings file have tagged roots that the generated JSON
#   Schema does not describe, so those targets contribute tags only
!truss_config
store:
- !truss_store
  name: demo
  path: .
  schema:
  - !truss_schema
    target: library.py
    files: [data/library.yaml]
  - !truss_schema
    target: timesheet.py
    files: []
  - !truss_schema
    target: config.py
    files: []
"""

# the edits that exercise each language server feature in the demo project,
#   checked by vineland.truss.lspcheck against the same feature list as the
#   ref/scaffold application. paths are relative to the demo directory
DEMO_FEATURE_SPEC = {
	'target': 'library.py',
	'extras': ['timesheet.py', 'config.py'],
	'checks': {
		'key_diagnostic': {'file': 'data/library.yaml',
			'replace': ['  name: Alice', '  nmae: Alice'],
			'expect': 'invalid key: nmae'},
		'tag_diagnostic': {'file': 'data/library.yaml',
			'replace': ['- !tag\n  name: python', '- !tagg\n  name: python'],
			'expect': 'unrecognized tag'},
		'unique_diagnostic': {'file': 'data/library.yaml',
			'replace': ['name: Bob', 'name: Alice'],
			'expect': 'UNIQUE constraint failed: author.name'},
		'reference_diagnostic': {'file': 'data/library.yaml',
			'replace': ['article: Using DSLs', 'article: Using DSL'],
			'expect': "cannot find article where title='Using DSL'"},
		'hook_diagnostic': {'file': 'data/timesheet.yaml',
			'expect': "unknown task: 'debugging'"},
		'document_hook_diagnostic': {'file': 'data/timesheet.yaml',
			'expect': 'total: 10.5h'},
		'settings_key_diagnostic': {'file': '.demo/settings.yaml',
			'replace': ['author: Ada', 'auther: Ada'],
			'expect': 'invalid key: auther'},
		'tag_completion': {'file': 'data/library.yaml',
			'append': '- !', 'line': '- !', 'expect': '!author'},
		'value_completion': {'file': 'data/library.yaml',
			'replace': ['article: SQLAlchemy 2.0', 'article: '],
			'line': 'article: ', 'expect': 'Using DSLs'},
		'definition': {'file': 'data/library.yaml',
			'line': 'title: SQLAlchemy 2.0', 'expect': 'library.py'},
		'hover': {'file': 'data/timesheet.yaml',
			'line': 'coding 4', 'expect': '$150/h x 4.0h'},
		'code_action': {'file': 'data/timesheet.yaml',
			'line': 'debugging 3',
			'expect': "Remove unknown task 'debugging'"},
	},
}

def _module_string(path, name):
	"""
	Return a module-level string constant from a Python file without
	importing it, so a schema module is not finalized in this process before
	the editor writer loads its copy.
	"""
	import ast
	tree = ast.parse(Path(path).read_text())
	for node in tree.body:
		if (isinstance(node, ast.Assign) and len(node.targets) == 1
				and getattr(node.targets[0], 'id', None) == name):
			return ast.literal_eval(node.value)
	raise ValueError(f'no string {name} in {path}')

def lsp_demo(*, path=None):
	"""
	Create a self-contained demo project for the truss language server and
	layered settings. The project has three schemas registered in a local
	.vineland/settings.yaml: the DSL test schema for data/library.yaml, the
	hooks example for data/timesheet.yaml, and the settings example for
	.demo/settings.yaml. Editor files for Sublime Text, Helix, and Neovim
	are written from that registry. Regenerate them with "vv truss editor".
	"""
	import shutil
	import tempfile
	from vineland.truss.config import truss_finder
	from vineland.truss.editor import spec_from_store, write_editor_configs
	from vineland.truss.tests.settings import yaml_document_example
	if path is None:
		path = tempfile.mkdtemp(prefix='truss-demo-')
	root = Path(path).expanduser().resolve()
	here = Path(__file__).parent
	examples = here / 'examples'
	(root / 'data').mkdir(parents=True, exist_ok=True)
	(root / '.demo').mkdir(exist_ok=True)
	(root / '.vineland').mkdir(exist_ok=True)
	# copy the schemas; the DSL test schema is the one the suite runs
	shutil.copy2(here / 'tests' / 'test_schema_dsl.py', root / 'library.py')
	shutil.copy2(examples / 'mwe_hooks.py', root / 'timesheet.py')
	shutil.copy2(examples / 'mwe_settings.py', root / 'config.py')
	# write the documents
	(root / 'data' / 'library.yaml').write_text(yaml_document_example)
	(root / 'data' / 'timesheet.yaml').write_text(
		_module_string(examples / 'mwe_hooks.py', 'yaml_text'))
	(root / '.demo' / 'settings.yaml').write_text(
		_module_string(examples / 'mwe_settings.py', 'yaml_text'))
	(root / '.vineland' / 'settings.yaml').write_text(_DEMO_REGISTRY)
	# write the editor files from the local registry
	store = truss_finder(path=root, local_root=root)
	write_editor_configs(spec_from_store(store))
	# print instructions using ROOT so the user can substitute a new path
	print(f'# STATUS vineland.truss demo project created at: {root}')
	print('# USAGE validate from the command line and in editors')
	print(f'ROOT={root}')
	print('vv truss lsp validate -t $ROOT/library.py '
		'-f $ROOT/data/library.yaml')
	print('vv truss lsp validate -t $ROOT/config.py '
		'-f $ROOT/.demo/settings.yaml')
	print('make -C $ROOT subl')
	print('make -C $ROOT hx')
	print('make -C $ROOT nvim')
	print('make -C $ROOT vv-nvim')
	print('nvim -u $ROOT/nvim-lsp.lua $ROOT/data/timesheet.yaml')
	print('vv truss nvim $ROOT/data/timesheet.yaml')
	print('# USAGE regenerate the editor files after a schema change')
	print('vv truss editor -p $ROOT')
