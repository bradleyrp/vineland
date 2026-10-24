#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Shared validation logic for truss YAML documents.

Provides tree traversal and error classification that can be used by the LSP and
by truss_load for developer-friendly error messages.
"""

# ATTRIBUTION: via anthropic claude code opus 4.5/4.6. this module was
#   extracted from the author's lsp.py by AI, which refactored the
#   human-authored validation logic into a reusable module

import copy
import logging
from dataclasses import dataclass
from collections.abc import Sequence
from ruamel.yaml import YAML
from sqlalchemy import inspect
from vineland.truss.truss import YAMLAlchemy
from vineland.truss.truss import YAMLAlchemyPlaceHolder
from vineland.truss.truss import get_yaml
from vineland.utils import delve

logger = logging.getLogger(__name__)

@dataclass
class ValidationError:
	"""
	Base class for a problem found while validating a truss document. Each
	subclass knows how to render itself as human-readable text so that the
	terminal and the language server share one source of truth for messages.
	"""

	path: tuple

	def render(self):
		"""
		Return a list of human-readable lines describing this error.
		"""
		raise NotImplementedError

	@property
	def path_str(self):
		"""
		Return the document path as a readable string, or "root" for the top.
		"""
		return ' > '.join(str(p) for p in self.path) or 'root'

@dataclass
class TagError(ValidationError):
	"""
	An unrecognized YAML tag that has no corresponding model class. This
	includes misspelled tags such as !projectt in place of !project.
	"""

	tag: str
	known_tags: list

	def render(self):
		return [
			f'  {self.tag} (path: {self.path_str}):',
			f'    unrecognized tag "{self.tag}" has no corresponding'
			f' model class',
			f'    available tags: {", ".join(self.known_tags)}',]

@dataclass
class SchemaError(ValidationError):
	"""
	A construction failure on a recognized tag: missing required keys, extra
	invalid keys, or a type or constraint error raised while building the
	object.
	"""

	tablename: str
	missing: set
	extra: set
	exception: dict
	data: object = None

	@property
	def is_cascade(self):
		"""
		Return True when this object failed to construct only because one of
		its children was not built into an ORM instance, either a placeholder
		left by a failed child or a raw un-constructed mapping. Such a child
		reports its own error, so the ancestor cascade should not be reported
		on top of it.

		This is detected from the shape of the construction data rather than the
		text of the exception, so it does not break when SQLAlchemy or ruamel
		change their error wording. A constructed child is a YAMLAlchemy
		instance; an un-constructed one is still a dict, since both the ruamel
		CommentedMap and YAMLAlchemyPlaceHolder subclass dict.
		"""
		return _has_unconstructed_child(self.data)

	def render(self):
		lines = [f'  !{self.tablename} (path: {self.path_str}):']
		if self.missing:
			lines.append(
				f'    missing keys: {", ".join(sorted(self.missing))}')
		if self.extra:
			lines.append(
				f'    invalid keys: {", ".join(sorted(self.extra))}')
		# always show the underlying exception for diagnostics
		lines.append(
			f'    exception: {self.exception["exception"]!r}')
		return lines

def make_yaml_validator(base,refresh=False):
	"""
	Build a YAML instance that strips truss tags, producing plain dicts and
	lists instead of typed objects. This replicates the validator YAML used by
	the LSP. The base argument is the truss DeclarativeBase. The result is
	cached on the base object. Use refresh=True to rebuild the cache after new
	table classes or custom tags have been registered.
	"""
	cached = getattr(base,'_yaml_validator',None)
	if cached is not None and not refresh:
		return cached
	yaml_validator = YAML(typ='rt')
	# deep copy so that popping constructors does not affect other instances
	yaml_validator.constructor.yaml_constructors = copy.deepcopy(
		yaml_validator.constructor.yaml_constructors)
	yaml_validator.representer.yaml_representers = copy.deepcopy(
		yaml_validator.representer.yaml_representers)
	tables = base.get_tables(include_document=True)
	for tablename,cls in tables.items():
		yaml_validator.representer.yaml_representers.pop(cls,None)
		tag = f'!{cls.__tablename__}'
		removed = yaml_validator.constructor.yaml_constructors.pop(tag,None)
		if removed is None and cached is not None:
			logger.warning(
				f'tag {tag} was not found in the yaml constructors when '
				f'refreshing the validator cache, which may indicate that '
				f'the constructor registry has changed since the cache was '
				f'first built')
	# store the table names that were stripped so we can detect staleness
	# note monkey patch requires ignore
	yaml_validator._stripped_tags = set(  # pyright: ignore[reportAttributeAccessIssue]
		f'!{cls.__tablename__}' for cls in tables.values())
	base._yaml_validator = yaml_validator
	return yaml_validator

class CatalogYAML:

	def __init__(self,raw,alt,doc=None):
		"""
		Index a YAML document and note the branches with YAMLAlchemy objects by
		their path through the tree.
		"""
		self.raw = raw
		self.alt = alt
		self.doc = doc
		if self.doc is not None:
			self.lines = self.doc.source.splitlines()
		self.leaves = {}
		self.nodes = {}
		# include the root object so we can check it for errors
		self.nodes[()] = self.alt
		self.catalog = list(self.catalog_yaml(self.raw))
		# built a list of intermediate nodes
		for path,item in self.leaves.items():
			# a handler elsewhere allows us to delve with attributes, which is
			#   critical to traversing the tree representation of our YAML doc
			try:
				self.nodes[path] = delve(self.alt,*path)
			except (AttributeError, KeyError, IndexError, TypeError):
				# join table string ref keys like 'article' and 'tag' do not
				#   exist as attributes on the ORM object so we skip them
				pass
		# map the YAML text
		if self.doc is not None:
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
				item_raw = delve(self.raw,*path) if path else self.raw
				docpos[path] = item_raw.lc
		self.annotate = dict(docpos=docpos)

	def _raw_node_lc(self,path):
		"""
		Return the ruamel line and column info for the raw node at the given
		path. Reading from the raw tree means a position can be found for any
		node, whether or not it was constructed into an ORM object, so error
		reporting does not depend on successful construction. Both an
		unrecognized tag and a nested construction failure leave a raw node in
		the tree with line and column info even though no object was built.
		"""
		node = delve(self.raw,*path) if path else self.raw
		return node.lc

	def get_item_pos(self,path):
		"""
		Identify a specific YAML object inside a YAML document so we can report
		an error that pertains to the entire object.
		"""
		try:
			line = self._raw_node_lc(path).line
		except (AttributeError, KeyError, IndexError, TypeError):
			# fall back to the top of the document if the node cannot be
			#   located, so error reporting never crashes on positioning
			line = 0
		end = len(self.lines[line]) if 0 <= line < len(self.lines) else 0
		# return the first line for the item, rather than displaying the entire
		#   item. we find this can be more concise
		return line, 0, line, end

	def get_item_key_pos(self,path,key):
		"""
		Identify a specific key within a YAML object inside a YAML document so
		we can report an error that pertains to that key.
		"""
		return self._raw_node_lc(path).data[key]

def _find_unknown_tags(raw, known_tags, path=()):
	"""
	Recursively walk the raw YAML tree (CommentedMap/CommentedSeq) and yield
	(path, tag_str) for any node whose tag is not in known_tags.
	"""
	# check tag on any node type (mapping, sequence, or scalar)
	tag = getattr(raw, 'tag', None)
	if tag is not None:
		tag_str = str(tag.value) if hasattr(tag, 'value') else str(tag)
		if tag_str.startswith('!') and tag_str not in known_tags:
			yield (path, tag_str)
	# recurse into children
	if isinstance(raw, dict):
		for key, value in raw.items():
			yield from _find_unknown_tags(
				value, known_tags, path + (key,))
	elif isinstance(raw, Sequence) and not isinstance(raw, str):
		for i, item in enumerate(raw):
			yield from _find_unknown_tags(
				item, known_tags, path + (i,))

def known_tags_for(base):
	"""
	Return the set of YAML tags a single base recognizes: one tag per table,
	including the document wrapper, plus any custom tags registered on the
	schema.

	This is the correct tag universe for a single-schema document. Callers that
	load additional schemas alongside the primary, such as the language server
	with extra targets, must instead validate against the union of every loaded
	schema's tags, otherwise tags contributed by those schemas are reported as
	unrecognized. See LSPState.known_tags for that union.
	"""
	from vineland.truss.schema import schema_for
	tables = base.get_tables(include_document=True)
	known_tags = {f'!{name}' for name in tables.keys()}
	# include custom tags registered via Schema.register_tag
	schema = schema_for(base, default=None)
	if schema is not None:
		known_tags.update(tag for tag, _, _ in schema.custom_tags)
	return known_tags

def collect_tag_errors(raw, known_tags):
	"""
	Check the raw YAML tree for tags that are not in known_tags, the set of
	recognized tags supplied by the caller. Returns a list of TagError objects.
	The tag universe is passed in rather than derived from a single base so that
	multi-schema callers cannot silently validate against only the primary
	schema's tags.
	"""
	errors = []
	for path, tag_str in _find_unknown_tags(raw, known_tags):
		errors.append(TagError(
			path=path,
			tag=tag_str,
			known_tags=sorted(known_tags),))
	return errors

def _has_unconstructed_child(data):
	"""
	Return True if the data passed to a failed constructor contains a child that
	was not built into an ORM instance. A constructed child is a YAMLAlchemy
	instance; an un-constructed one is still a dict, since both the ruamel
	CommentedMap left by an untagged mapping and the YAMLAlchemyPlaceHolder left
	by a failed child subclass dict. Sequences are searched so that a
	relationship holding a list of children is covered. Scalar column values are
	neither dicts nor YAMLAlchemy instances and are ignored.
	"""
	def scan(value):
		if isinstance(value, YAMLAlchemy):
			return False
		if isinstance(value, dict):
			return True
		if isinstance(value, (list, tuple)):
			return any(scan(item) for item in value)
		return False
	return any(scan(value) for value in (data or {}).values())

def _find_nested_placeholders(item, path, visited=None):
	"""
	Recursively find YAMLAlchemyPlaceHolder objects nested inside
	successfully-constructed YAMLAlchemy instances via relationships.
	"""
	if visited is None:
		visited = set()
	obj_id = id(item)
	if obj_id in visited:
		return
	visited.add(obj_id)
	if isinstance(item, YAMLAlchemy):
		mapper = inspect(type(item))
		assert mapper is not None
		for rel_name in mapper.relationships.keys():
			val = getattr(item, rel_name, None)
			if val is None:
				continue
			if isinstance(val, YAMLAlchemyPlaceHolder):
				yield path + (rel_name,), val
			elif isinstance(val, YAMLAlchemy):
				yield from _find_nested_placeholders(
					val, path + (rel_name,), visited)
			elif isinstance(val, (list, tuple)):
				for i, child in enumerate(val):
					child_path = path + (rel_name, i)
					if isinstance(child, YAMLAlchemyPlaceHolder):
						yield child_path, child
					elif isinstance(child, YAMLAlchemy):
						yield from _find_nested_placeholders(
							child, child_path, visited)

def collect_errors(catalog,base,*,known_tags):
	"""
	Walk catalog nodes, check for exception reports, and classify each error
	into missing keys and extra keys. Also check the catalog's raw tree for
	tags not in known_tags. Returns a list of ValidationError objects, ordered
	with TagError entries first.

	The raw tree is taken from the catalog rather than a separate argument so
	that tag validation can never be skipped by a caller that forgets to pass
	it. The known_tags set is a required argument, with no single-base default,
	so that a multi-schema caller cannot accidentally validate against only the
	primary schema's tags. Use known_tags_for to build it for a single base.
	"""
	# check for unrecognized tags in the raw tree
	raw = catalog.raw
	tag_errors = []
	if raw is not None:
		tag_errors = collect_tag_errors(raw, known_tags)
	# compute relationship keys from the base tables
	joiner = {}
	for tablename,cls in base.__tables__.items():
		mapper = inspect(cls)
		joiner[tablename] = set(mapper.relationships.keys())
	# also check for placeholders nested inside successfully-constructed
	#   objects via relationship attributes
	for path,item in list(catalog.nodes.items()):
		for nested_path, placeholder in _find_nested_placeholders(
			item, path):
			catalog.nodes[nested_path] = placeholder
	errors = []
	for path,item in catalog.nodes.items():
		exc = getattr(item,'_exception_report',None)
		if exc:
			keys_has = set(exc['data'].keys())
			keys_need = item._columns_required
			keys_opt = item._columns_all
			keys_relns = joiner.get(item.__tablename__,set())
			fk_base_names = set(getattr(item, '_fk_targets', {}).keys())
			keys_extra = keys_has - keys_need - keys_relns - keys_opt \
				- fk_base_names
			keys_miss = keys_need - keys_has
			# always report when an exception was raised during construction,
			#   even if there are no missing or extra keys, because the error
			#   may be a type mismatch or other construction failure
			errors.append(SchemaError(
				path=path,
				tablename=item.__tablename__,
				missing=keys_miss,
				extra=keys_extra,
				exception=exc,
				data=exc['data'],))
	# when unrecognized tags are present, suppress cascade errors on objects
	#   that are ancestors of or at the same path as an unrecognized tag,
	#   since these are consequences of the tag failure, not independent
	#   errors
	if tag_errors:
		tag_paths = [tuple(te.path) for te in tag_errors]
		filtered = []
		for err in errors:
			err_path = tuple(err.path)
			is_cascade = any(
				tp[:len(err_path)] == err_path
				for tp in tag_paths)
			if is_cascade and not err.missing and not err.extra:
				continue
			filtered.append(err)
		errors = filtered
	return tag_errors + errors

def reportable_errors(errors):
	"""
	Return the errors without cascades: ancestors whose only failure is a
	child that was not constructed, which reports its own error. The language
	server applies the same rule to its diagnostics. All errors are returned
	when every one of them is a cascade, so a failure is never hidden.
	"""
	kept = [err for err in errors
		if not (isinstance(err, SchemaError) and err.is_cascade
			and not err.missing and not err.extra)]
	return kept or list(errors)

def format_errors(errors):
	"""
	Format a list of ValidationError objects into a human-readable multiline
	string suitable for terminal output or exception messages. Cascade errors
	on the ancestors of a failed object are left out.
	"""
	lines = ['validation errors in truss document:']
	for err in reportable_errors(errors):
		lines.extend(err.render())
	return '\n'.join(lines)

def validate_loaded(base,data_raw,data,doc=None,*,known_tags):
	"""
	Validate an already-loaded truss document. Builds the catalog and collects
	errors. Callers that have already parsed the YAML, such as the language
	server which stashes the raw tree for completions, use this to avoid
	reparsing. Returns a pair of the catalog and the list of ValidationError
	objects.

	known_tags is the set of recognized tags to validate against, required so
	that a multi-schema caller passes the union of every loaded schema's tags.
	Single-base callers pass known_tags_for(base).
	"""
	catalog = CatalogYAML(raw=data_raw,alt=data,doc=doc)
	errors = collect_errors(catalog,base,known_tags=known_tags)
	return catalog,errors

def validate_document(text,base,doc=None,*,known_tags):
	"""
	Load and validate a truss YAML document from source text in one call. This
	is the shared entry point behind truss_load and the command line validator,
	so that every path parses, catalogs, and checks a document the same way. The
	language server pre-parses the raw tree for completions and so calls
	validate_loaded directly. Returns a pair of the catalog and the list of
	ValidationError objects.

	known_tags is required. Single-base callers pass known_tags_for(base).
	"""
	y = get_yaml(base)
	yaml_validator = make_yaml_validator(base)
	data_raw = yaml_validator.load(text)
	data = y.load(text)
	return validate_loaded(base,data_raw,data,doc=doc,known_tags=known_tags)
