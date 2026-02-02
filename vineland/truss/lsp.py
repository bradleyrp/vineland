#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import io
import os
import sys
import json
import copy
import shutil
import logging
import warnings
import importlib
import numpy as np
import importlib.util
from typing import Any
from typing import Sequence
from ruamel.yaml import YAML
from pathlib import Path
from pygls.lsp.server import LanguageServer
from lsprotocol import types
from sqlalchemy import create_engine
from sqlalchemy import inspect
from sqlalchemy.orm import Session
from sqlalchemy.exc import SAWarning
from pygls.workspace import TextDocument
from vineland.truss.truss import YAMLAlchemy
from vineland.truss.truss import YAMLAlchemyPlaceHolder
from vineland.truss.truss import use_yaml_null_explicit
from vineland.truss.truss import make_truss_document
from vineland import delve  # pyright: ignore[reportAttributeAccessIssue]
from vineland.truss.settings import subl_conf_def
from vineland.truss.settings import makefile_s
from vineland import import_remote
from pygls.exceptions import PyglsError, JsonRpcException
from typing import Union
import traceback

### SETTINGS

debug_yaml_keys_annotation = False
debug_database_dump = False
dev_row_completions = False

### GLOBALS

logger = logging.getLogger(__name__)

# we retain these for the completions_bare function
global state
state = None
global data_raw
data_raw = None

### CLI

def get_sandbox():
	"""
	Define the sandbox location
	"""
	sandbox_dn = os.path.join(os.path.dirname(__file__),'test','sandbox')
	if not os.path.isdir(sandbox_dn):
		os.makedirs(sandbox_dn)
	return sandbox_dn

def get_truss_target(target):
	"""
	Load a DelcarativeBase module for a truss from a path or import statement.
	"""
	if isinstance(target,str) and target.endswith('.py'):
		target = Path(target).expanduser().absolute()
	if isinstance(target,Path):
		if target.exists():
			module = import_remote(name='schema',path=target._str)
			return module.Base
		else:
			raise Exception(f'path {target} does not exist')
	elif isinstance(target,str):
		import_s = '.'.join(target.split('.')[:-1])
		import_base_s = target.split('.')[-1]
		# in this case we might have something like 'module.schema.Base' in
		#   which case we can import it directly
		try:
			module = importlib.import_module(import_s)
		except Exception:
			# when testing we sometimes need the current directory to import
			#   the target module
			sys.path.insert(0,'')
			module = importlib.import_module(target)
		base = getattr(module,import_base_s)
		return base
	else:
		raise AssertionError(f'cannot understand target type: {target}')

def lsp_start(*,target_ask,filename=None,debug_mode=False):
	global state
	global target
	make_server(debug_mode=debug_mode,target=target_ask)
	if filename is None:
		server.start_io()
	else:
		server.parse(TextDocument(uri=filename))

def lsp_test(*,target_ask=None,target_fn=None,debug_mode=False):
	"""
	Independent test of the LSP server with mock data.
	"""
	logger.setLevel(logging.DEBUG)

	if (target_ask is None) != (target_fn is None):
		raise AssertionError('target_ask and target_fn must be set together')
	elif target_ask is None and target_fn is None:
		schema_fn = Path(
			os.path.join(os.path.dirname(__file__),'test','schema.py'))
		target_fn = Path(
			os.path.join(get_sandbox(),'data.yaml'))
		mod = import_remote(name='schema',path=schema_fn)
		# note that you can test a sequence of yaml files to simulate changes to
		#   a file under an LSP by invoking parse below
		path = get_sandbox()
		# link the schema and copy the data
		shutil.copy2(schema_fn,path)
		target_fn = Path(
			os.path.join(get_sandbox(),'data.yaml'))
		with open(target_fn,'w') as fp:
			fp.write(mod.example_data)
		# build the sandbox inside our code
		make_sandbox(path=get_sandbox())
	elif target_ask is not None and target_fn is not None:
		raise NotImplementedError(
			'testing with external files is not ready, however you can use '
			'`vv truss lsp init` and `vv truss lsp sandbox` to test on your '
			'own files elsewhere')
	else:
		raise AssertionError

	logger.debug(__name__+':test:starting')
	logger_serializer = logging.getLogger('sqlalchemy_serializer')
	logger_serializer.setLevel(logger.level)
	make_server(debug_mode=debug_mode,target=schema_fn)
	server.parse(  # pyright: ignore[reportAttributeAccessIssue]
		MockLSPServerDocument(target_fn))

### UTILITIES

def parse_yaml_tree_doc(*,data,cat_raw):
	"""
	Collect all YAMLAlchemy objects from a document object.
	"""
	paths = list(set([i for i,j in cat_raw]))
	tree = {}
	for path in paths:
		logger.info(f'delve: path: {path}')
		this = delve(data,*path)
		if isinstance(this,YAMLAlchemy):
			tree[path] = this
	return tree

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
		self.get_truss(self.target)
		# quiet failure to protect the LSP server if we cannot load the Base
		# without this protection, it spams the user with repetitive failures
		if self.base is None:
			return
		self.get_engine()
		self.get_tables()
		# on subsequent, ensuing iterations, we clear the database
		self.ensuing = False

	def get_yaml(self):
		"""
		Prepare YAML instances.
		"""
		# create the base yaml instance
		yaml = YAML(typ='rt')
		# create an instance that uses explicit NULL for templating new blank
		#   table objects as YAML
		yaml_template = YAML(typ='rt')
		# create a yaml instance that pops all tags for use as a validator
		# note that we prune this after collecting tables, see `get_tables`
		yaml_validator = YAML(typ='rt')
		# duplicate constructors. note that this should be eventually possible
		#   with ruamel.yaml, see ticket:
		#     https://sourceforge.net/p/ruamel-yaml/tickets/341/
		yaml_validator.representer.yaml_representers = copy.deepcopy(
			yaml.representer.yaml_representers)
		yaml_validator.constructor.yaml_constructors = copy.deepcopy(
			yaml.constructor.yaml_constructors)
		yaml_template.representer.yaml_representers = copy.deepcopy(
			yaml.representer.yaml_representers)
		yaml_template.constructor.yaml_constructors = copy.deepcopy(
			yaml.constructor.yaml_constructors)
		# give the template a different NULL representer
		use_yaml_null_explicit(yaml_template)
		self.yaml = yaml
		self.yaml_validator = yaml_validator
		self.yaml_template = yaml_template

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
		make_truss_document(self.base)
		# after we get truss objects we build YAML instances
		self.get_yaml()

	def get_tables(self):
		"""
		Unpack tables from the schema
		"""
		# index the tables
		self.tables = self.base.metadata.tables
		# dereference the weakref here
		self.index = {}
		# note, previously: self.base.__refs__[type(self.base)]
		for name,item in self.base.get_tables(include_document=True).items():
			# dereference the weakref here
			obj = item()
			key = obj.__tablename__
			# save the class object
			self.index[key] = dict(cls=item)
			string_stream = io.StringIO()
			try:
				self.yaml.dump([obj],string_stream)
			except Exception:
				# dev: we need to figure out why this will not dump the
				#   sqlalchemy.Table objects from our schema
				continue
			text_out = string_stream.getvalue()
			string_stream.close()
			self.index[key]['template'] = text_out

		# prune tables from the validator
		for table_name in self.index:
			cls = self.index[table_name]['cls']
			self.yaml_validator.representer.yaml_representers.pop(cls)
			self.yaml_validator.constructor.yaml_constructors.pop(
				f'!{cls.__tablename__}')

		# deprecated method for understanding the relationships
		#   self.joiner = {}
		#   for table_name in self.index:
		#   	cls = self.index[table_name]['cls']
		#   	columns = []
		#   	for column_name in cls.__annotations__:
		#   		# the following criterion is marking everything
		#   		#   getattr(cls,column_name).property._is_relationship
		#   		fk = getattr(getattr(cls,column_name),'foreign_keys',None)
		#   		if fk:
		#   			columns.append(column_name)
		#   	if columns:
		#   		self.joiner[table_name] = columns

		self.joiner = {}
		for tablename in self.index:
			mapper = inspect(self.index[tablename]['cls'])
			self.joiner[tablename] = set(mapper.relationships.keys())

	def get_engine(self):
		# dev: set a file which can be useful for dumping the data during
		#   development or debugging, to inspect the database
		if self.debug_mode:
			self.db_debug_fn = 'out.db'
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
		from sqlalchemy import event
		from sqlalchemy.engine import Engine
		from sqlite3 import Connection as SQLite3Connection
		@event.listens_for(Engine, "connect")
		def _set_sqlite_pragma(dbapi_connection, _connection_record):
			if isinstance(dbapi_connection, SQLite3Connection):
				cursor = dbapi_connection.cursor()
				cursor.execute("PRAGMA foreign_keys=ON;")
				cursor.close()
		self.base.metadata.create_all(self.engine)

	def update_database(self,catalog_y):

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
		logger.info('starting database update')
		# create a single document necessary to host all of the objects that
		#   refer to it as their host in order to have a hierarchical
		#   structure inside the YAML document
		heap_items = [(path,item) for path,item in catalog_y.nodes.items()
			if isinstance(item,YAMLAlchemy)]
		heap_items_r = dict([(j,i) for i,j in heap_items])
		heap_alt = []
		items = [i for j in self.base.__rows__.values() for i in j]
		logger.info(f'number of rows: {len(items)}')
		for i in items:
			this = i()
			if this is None:
				logger.error(f'instantiating returned None for: {this}')
				continue
			if this.__tablename__ != 'document':
				heap_alt.append(this)
		# stripping all relationships. see truss.py for a more durable
		#   solution in which we simply prefent cascading backreferences.
		#   note, however, that this strategy ensures that only the latest
		#   row that creates e.g. a unique error will be displayed in the
		#   LSP output
		#       for obj in heap_alt:
		#       	cls = obj.__class__
		#       	for rel in inspect(cls).relationships:
		#       		obj.__dict__.pop(rel.key,None)
		with Session(self.engine,
			expire_on_commit=False).no_autoflush as session:
			added,failed = bulk_insert_isolated(session=session,objs=heap_alt)
			for item, exc in failed:
				path = heap_items_r[item]
				validate_err.append(dict(
					path=path,
					item=item,
					error=exc,
					detail=exc._sql_message(),))

		# previously filtered subsequent errors but now we implemented a
		#   rollback strategy instead
		#     getattr(i['error'],'code',None) != '7s2a'
		logger.debug(f'added: {added}')
		if failed:
			logger.debug(f'failed: {failed}')
		if not self.ensuing:
			self.ensuing = True
		return validate_err

	def audit_database(self):
		with Session(self.engine,expire_on_commit=False):
			doc = self.base.tables['document']
			# dump to yaml for review
			string_stream = io.StringIO()
			# dev: cannot use state.yaml here for some reason, or we get
			#   an error "ValueError: I/O operation on closed file" so we
			#   get another YAML instance
			self.yaml.dump(doc,string_stream)
			text_out = string_stream.getvalue()
			logger.info(f'dumping data:\n{text_out}')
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

def make_server(target,**kwargs):
	"""
	Prepare the global `server` variable to decorate LSP utility functions.
	"""
	global server
	# pull server biolerplate via:
	#   pygls.readthedocs.io/en/latest/servers/examples/pull-diagnostics.html
	server = PullDiagnosticServer(
		"diagnostic-server", "v1",
		target=target,
		debug_mode=kwargs.get('debug_mode',False),)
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
		types.CompletionOptions(trigger_characters=['!',':']),)(
			completions_bare)

### FUNCTIONS

def make_yaml_map_flat(*,data,raw):
	"""
	Parse the YAML in order to map validation messages onto it
	Note that this function was designed for a YAML document composed of a
	single list of YAML objects. It will be superceded by an alternative in
	which we use a YAMLAlchemy object as a mapping to serve as the parent
	document, which will thereby all you to use arbitrary YAML objects and
	validate them with LSP.
	"""
	bounds = make_yaml_map_flat_bounds(data=data,raw=raw)
	# infer the buffer space before each entry, since this likely holds the tag
	n_lines = max([i for j in [
		[v['s'],v['e']] for v in bounds.values()] for i in j])
	# annotate the lines by the index number for the record using a very simple
	#   ad hoc method in which we walk backwards through the text
	annotate = [-1 for i in range(n_lines+1)]
	for key,val in bounds.items():
		for ii in range(val['s'],val['e']+1):
			annotate[ii] = key
	for key in sorted(bounds.keys(),reverse=True):
		idx = annotate.index(key) - 1
		while idx >= 0:
			annotate[idx] = key
			idx -= 1
			if annotate[idx] != -1:
				break
	# in this method we find the positions of the keys using row.lc.data and
	#   then also save markers
	# build a forward mapping from line, column onto the raw text coordinates
	lines = raw.splitlines()
	linelen = [len(i)+1 for i in lines]
	linelen_c = np.concatenate([[0],np.cumsum(linelen)])
	def coords2to1(ll,c):
		return linelen_c[ll]+c
	markers = []
	for row in data:
		markers.append((row.lc.line,row.lc.col))
	# add a final marker and account for the trailing newline
	markers.append((len(linelen),len(lines[-1])+(1 if raw[-1] == '\n' else 0)))
	# example method for getting the 1-D coordinates in the text for a marker
	#   m1,m2 = markers[4],markers[5]
	#   pos = raw[coords2to1(*m1):coords2to1(*m2)]
	linemap = []
	for rnum,row in enumerate(data):
		for key in row:
			linemap.append((rnum,key,row.lc.data[key]))
	return dict(
		linemap=linemap,
		markers=markers,
		annotate=annotate,
		coords2to1=coords2to1)

def make_yaml_map_flat_bounds(*,data,raw):
	# unpack lines and columns
	bounds = {}
	for ii,row in enumerate(data):
		bounds[ii] = {'l':[],'c':[]}
		if isinstance(row,str):
			logger.warning(f'row is: {row}, {type(row)}')
			logger.warning(data)
			logger.warning(raw)
		# note that this is the site of an "Error in server" message from pygls
		#   whenever the document is not structured properly, but this error
		#   does not propagate
		# note that the type error was hard to trace, and inspired our
		#   overloaded function, report_server_error below, which writes the
		#   whole traceback into the LSP debug log console
		row_lc_vals = \
			row.lc.data.values()  # pyright: ignore[reportAttributeAccessIssue]
		for val in row_lc_vals:
			l1,c1,l2,c2 = val
			bounds[ii]['l'].extend([l1,l2])
	for key in bounds:
		ll,c = [bounds[key][i] for i in 'lc']
		bounds[key] = {'s':min(ll),'e':max(ll),}
	return bounds

class CatalogYAML:

	def __init__(self,raw,alt,doc):
		"""
		Index a YAML document and note the branches with YAMLAlchemy objects by
		their path through the tree.
		"""
		self.raw = raw
		self.alt = alt
		self.doc = doc
		self.lines = self.doc.source.splitlines()
		self.leaves = {}
		self.nodes = {}
		self.catalog = list(self.catalog_yaml(self.raw))
		# built a list of intermediate nodes
		for path,item in self.leaves.items():
			# a handler elsewhere allows us to delve with attributes, which is
			#   critical to traversing the tree representation of our YAML doc
			self.nodes[path] = delve(self.alt,*path)
		# map the YAML text
		self.make_yaml_map()

	def catalog_yaml(self,base,path=None):
		"""
		Traverse all paths in a nested dictionary.
		Returns a list of pairs: paths and values.
		"""
		if not path:
			path = []
		if (isinstance(base,Sequence) and
			not isinstance(base,str)):
			for ii,item in enumerate(base):
				local_path = path[:] + [ii]
				self.leaves[tuple(local_path)] = item
				for b in self.catalog_yaml(
					base=item,
					path=local_path):
					yield b
		elif isinstance(base,dict):
			for x in base.keys():
				local_path = path[:] + [x]
				self.leaves[tuple(local_path)] = base[x]
				for b in self.catalog_yaml(
					base=base[x],
					path=local_path):
					yield b
		else:
			yield tuple(path),base

	def make_yaml_map(self):
		"""
		Make a map of the YAML file for reporting errors.
		"""
		docpos = {}
		# loop over all nodes in the tree
		for path,item in self.nodes.items():
			if isinstance(item,(YAMLAlchemy,YAMLAlchemyPlaceHolder)):
				item_raw = delve(self.raw,*path)
				docpos[path] = item_raw.lc
		self.annotate = dict(docpos=docpos)

	def get_item_pos(self,path):
		"""
		Identify a specific YAML object inside a YAML document so we can report
		an error that pertains to the entire object.
		"""
		lc = self.annotate['docpos'][path]
		# return the first line for the item, rather than displaying the entire
		#   item. we find this can be more concise
		return lc.line, 0, lc.line, len(self.lines[lc.line])

	def get_item_key_pos(self,path,key):
		"""
		Identify a specific key within a YAML object inside a YAML document so
		we can report an error that pertains to that key.
		"""
		lc = self.annotate['docpos'][path]
		return lc.data[key]

### LSP PULL SERVER

class PullDiagnosticServer(LanguageServer):

	def __init__(self, *args, target=None, **kwargs):
		logger.debug('building PullDiagnosticServer')
		self.debug_mode = kwargs.pop('debug_mode',False)
		super().__init__(*args, **kwargs)
		self.diagnostics = {}
		self.state = LSPState(target=target,debug_mode=self.debug_mode)
		self.data_raw = None
		logger.debug('building PullDiagnosticServer done')

	def report_server_error(  # pyright: ignore[reportIncompatibleMethodOverride]  # noqa: E501
		self, error: Exception,
		source: Union[PyglsError, JsonRpcException]):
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
			# note that we cannot assign to the state and still see these items
			#   inside the completions function, perhaps due to the way the
			#   document is parsed by the language server
			self.data_raw = self.state.yaml_validator.load(
				document.source)
		except Exception as e:
			logger.warning(f'failed to parse YAML with exception: {e}')
			lines = document.lines
			n_lines = len(lines)
			diagnostics.append(
				types.Diagnostic(
					message=f'failed to parse YAML, exception: {e}',
					severity=types.DiagnosticSeverity.Error,
					range=types.Range(
						start=types.Position(
							line=0, character=0),
						end=types.Position(
							line=n_lines,character=len(lines[-1])-1))))
		else:
			# once we process the yaml, we send it to the validator
			# previously validated the document as a list
			diagnostics = self.parse_validate(
				document=document,
				diagnostics=diagnostics,
				data_raw=self.data_raw,
				debug_mode=self.debug_mode)
		if previous != diagnostics:
			self.diagnostics[document.uri] = (document.version, diagnostics)
		return diagnostics

	def parse_validate(self,*,document,diagnostics,data_raw,debug_mode=False):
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
			logger.critical(document.source)
			data = self.state.yaml.load(
				document.source)
			logger.critical(data)
			logger.critical('DUNZO')

		# build an index or special catalog of the document
		catalog_y = CatalogYAML(raw=data_raw,alt=data,doc=document)

		# collect a list of path, item, exception
		errs = []

		# alternative method for finding exceptions before using the database.
		#   note that this strategy allows us to validate the schema for each
		#   object, otherwise, adding to the database will fail, of course, but
		#   it does not provide useful feedback
		for path,item in catalog_y.nodes.items():
			exc = getattr(item,'_exception_report',None)
			if exc:
				errs.append((path,item,exc))

		# STEP 1: check the schema by checking for missing or extra keys
		for path,item,exc in errs:
			keys_has = set(exc['data'].keys())
			# deprecated: keys_need = set(item.to_dict().keys())
			keys_need = item._columns_required
			keys_opt = item._columns_all
			keys_relns = self.state.joiner[item.__tablename__]
			keys_extra = keys_has - keys_need - keys_relns - keys_opt
			keys_miss = keys_need - keys_has
			logger.info(dict(
				keys_need=keys_need,
				keys_extra=keys_extra,
				keys_relns=keys_relns,
				keys_miss=keys_miss,))

			if keys_miss:
				ii,jj,kk,ll = catalog_y.get_item_pos(path)
				diagnostics.append(
					types.Diagnostic(
						message='\n'.join([
							f'missing key: {k}' for k in keys_miss]),
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,
								character=jj),
							end=types.Position(
								line=kk,
								character=ll))))
			for key in keys_extra:
				ii,jj,kk,ll = catalog_y.get_item_key_pos(path,key)
				diagnostics.append(
					types.Diagnostic(
						message=f'invalid key: {key}',
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,
								character=jj),
							end=types.Position(
								line=kk,
								character=ll))))

		# STEP 2: enter the data into the database
		# withhold checking database errors until you resolve exception reports
		if not diagnostics:

			validate_err = self.state.update_database(catalog_y=catalog_y)
			for item in validate_err:
				path = item['path']
				ii,jj,kk,ll = catalog_y.get_item_pos(path)
				err = item['detail']
				diagnostics.append(
					types.Diagnostic(
						message=str(err),
						severity=types.DiagnosticSeverity.Error,
						range=types.Range(
							start=types.Position(
								line=ii,
								character=jj),
							end=types.Position(
								line=kk,
								character=ll))))

		return diagnostics

### FEATURES

def did_open_bare(
	ls: PullDiagnosticServer,
	params: types.DidOpenTextDocumentParams):
	"""
	Parse each document when it is opened.
	"""
	doc = ls.workspace.get_text_document(params.text_document.uri)
	ls.parse(doc)

def did_change_bare(
	ls: PullDiagnosticServer,
	params: types.DidOpenTextDocumentParams):
	"""
	Parse each document when it is changed.
	"""
	doc = ls.workspace.get_text_document(params.text_document.uri)
	ls.parse(doc)

def document_diagnostic_bare(
	ls: PullDiagnosticServer,
	params: types.DocumentDiagnosticParams):
	"""
	Return diagnostics for the requested document.
	"""
	# dev: not sure what this function does. needs documented
	logging.info("%s", params)

	if (uri := params.text_document.uri) not in ls.diagnostics:
		return

	version, diagnostics = ls.diagnostics[uri]
	result_id = f"{uri}@{version}"

	if result_id == params.previous_result_id:
		return types.UnchangedDocumentDiagnosticReport(result_id)

	return types.FullDocumentDiagnosticReport(
		items=diagnostics,
		result_id=result_id)

def workspace_diagnostic_bare(
	ls: PullDiagnosticServer,
	params: types.WorkspaceDiagnosticParams):
	"""
	Return diagnostics for the workspace.
	"""
	# dev: not sure what this function does. needs documented
	logging.info("%s", params)
	items = []
	previous_ids = {result.value for result in params.previous_result_ids}
	for uri, (version, diagnostics) in ls.diagnostics.items():
		result_id = f"{uri}@{version}"
		if result_id in previous_ids:
			items.append(
				types.WorkspaceUnchangedDocumentDiagnosticReport(
					uri=uri,result_id=result_id,version=version,),)
		else:
			items.append(
				types.WorkspaceFullDocumentDiagnosticReport(
					uri=uri,
					version=version,
					items=diagnostics,),)
	return types.WorkspaceDiagnosticReport(items=items)

def completions_bare(params: types.CompletionParams):
	"""
	Lookup database rows to help with completions.
	"""
	document = server.workspace.get_text_document(params.text_document.uri)
	current_line = document.lines[params.position.line].rstrip('\n')
	# FEATURE: autocomplete a yaml tag with a template
	trigger_text = '- !'
	if current_line.endswith(trigger_text):
		global state
		# return all possible table names
		# note that LSP-yaml will provide autocomplete options for these tags
		#   since they appear in yaml.customTags however these will not write
		#   the template into the file. the constructor type marks these with
		#   a "c" symbol to distinguish it
		# apparently using an identical label as the LSP-yaml autocomplete will
		#   override the identity autocomplete and allow us to use the template

		logger.critical(f'HIIIIIIIII triggered: {state.index}')

		return [types.CompletionItem(
			label=f'!{key}',
			# create a blank object for each type
			insert_text=f'!{state.index[key]['template'].lstrip(trigger_text)}',
			kind=types.CompletionItemKind.Constructor,
			insert_text_format=types.InsertTextFormat.Snippet,
			insert_text_mode=types.InsertTextMode.AsIs)
			for key in list(state.tables.keys())]
	# FEATURE: lookup rows
	# note that we previously tried to look this up with a regex but this was
	#   extremely clunky, and the data are available in the data_raw parsing of
	#   our yaml document
	trigger_text = ': '
	if dev_row_completions and current_line.endswith(trigger_text):
		raw = document.source
		# this cursor position is 0-indexed
		pos = params.position.line, params.position.character
		# build a forward mapping from line, column onto the raw text
		#   coordinates, in-place in this function
		lines = document.source.rstrip('\n+').splitlines()
		linelen = [len(i)+1 for i in lines]
		linelen_c = np.concatenate([[0],np.cumsum(linelen)])
		def coords2to1(ll,c):
			return linelen_c[ll]+c
		keymap = np.concatenate([
			np.array([[ii] + i
			for i in list(row.lc.data.values())])
			for ii,row in enumerate(data_raw)])
		# get the index for this key. note that these should be unique
		try:
			idx, = np.where(np.all(keymap[:,3:5] == pos,axis=1))[0]
		except Exception as e:
			logger.info(pos)
			logger.info(keymap)
			logger.info(
				f'this trigger was not the tail of an existing key {e}')
			return []
		itemno,l0,c0,l1,c1 = keymap[idx]
		if l0 != l1:
			raise AssertionError
		key_tail = raw[coords2to1(l0,c0):coords2to1(l1,c1)]
		if not key_tail.endswith(trigger_text):
			raise AssertionError(
				f'this key does not end with the trigger: {key_tail}')
		key = raw[coords2to1(l0,c0):coords2to1(l1,c1)].rstrip(trigger_text)
		logger.info(f'found completion key: {key}')
		# now we need the overall index of the row items in the yaml document
		#   so we can find out the type
		# dev: pausing here due to unrelated YAML parsing problems
	return []

### SANDBOX
### save a document for editing with an LSP

def make_sandbox(*,path,config=None,schema_file='schema.py'):
	"""
	Create a folder with a Sublime Text sandbox for working with a YAML file.
	"""
	# dev: config is not used here because we are supplying a path. we might
	#   want to make a centralized handler for name vs path that checks the
	#   store
	path_script = os.path.join(path,schema_file)
	if not os.path.isfile(path_script):
		raise Exception(f'cannot find {path_script}')
	mod = import_remote(name='schema',path=path_script)
	Base = mod.Base
	basename = os.path.basename(path)
	project_fn_abs = os.path.join(path,f'{basename}.sublime-project')
	project = subl_conf_def
	# set the YAML tags
	# all tables are marked as the mapping type
	# DEV this rolls up all tables, including the e.g. vineland_truss_store
	#   and not just the ones in the current schema. might want to separate them
	# DEV no formal connection to vineland.truss.truss.make_truss_document,
	#   which makes the !document tag, so we simply include it as a tag here
	project['settings']['LSP']['LSP-yaml']['settings']['yaml.customTags'] = \
		[f'{v.yaml_tag} mapping' for v in Base.tables.values()] + \
		['!document mapping']
	python_fn_rel = os.path.relpath(sys.executable,path)
	vv_rel = os.path.join(os.path.dirname(python_fn_rel),'vv')
	project['settings']['LSP']['custom-lsp']['command'] = [
		vv_rel,"truss","lsp","start","-t",path_script]
	import vineland.truss.lsp
	lsp_fn_rel = os.path.relpath(vineland.truss.lsp.__file__,path)
	cmd = ' '.join([python_fn_rel, lsp_fn_rel,
		# this connects the target to the LSP
		'start', '-t', path_script],)
	with open(project_fn_abs,'w') as fp:
		fp.write(json.dumps(project,indent='\t'))
	dn_rel = os.path.relpath(path,os.getcwd())
	with open(os.path.join(path,'makefile'),'w') as fp:
		fp.write(makefile_s)
	logger.info(f'test the server manually first from {dn_rel}: {cmd}')
