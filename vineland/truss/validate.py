#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Shared validation logic for truss YAML documents.

Provides tree traversal and error classification that can be used by the LSP
and by truss_load for developer-friendly error messages.
"""

# note this feature partially via anthropic opus 4.5 via claude code, however
#   it moved this feature from the author contributions in lsp.py to leverage
#   them for other uses, namely reporting validation errorts to YAML files

import copy
import logging
from collections.abc import Sequence
from ruamel.yaml import YAML
from sqlalchemy import inspect
from vineland.truss.truss import YAMLAlchemy
from vineland.truss.truss import YAMLAlchemyPlaceHolder
from vineland import delve  # pyright: ignore[reportAttributeAccessIssue]

logger = logging.getLogger(__name__)

def make_yaml_validator(base,refresh=False):
	"""
	Build a YAML instance that strips truss tags, producing plain dicts and
	lists instead of typed objects. This replicates the validator YAML used
	by the LSP. The base argument is the truss DeclarativeBase.

	The result is cached on the base object. Use refresh=True to rebuild the
	cache after new table classes or custom tags have been registered.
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
			except (AttributeError, KeyError, IndexError):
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

def _find_unrecognized_tags(raw, known_tags, path=()):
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
			yield from _find_unrecognized_tags(
				value, known_tags, path + (key,))
	elif isinstance(raw, Sequence) and not isinstance(raw, str):
		for i, item in enumerate(raw):
			yield from _find_unrecognized_tags(
				item, known_tags, path + (i,))

def collect_tag_errors(raw, base):
	"""
	Build the set of known tags from registered tables and check the raw YAML
	tree for unrecognized tags. returns a list of error dicts with kind set to
	"unrecognized_tag".
	"""
	tables = base.get_tables(include_document=True)
	known_tags = {f'!{name}' for name in tables.keys()}
	# include custom tags registered via Schema.register_tag
	schema = getattr(base, '_schema', None)
	if schema is not None:
		known_tags.update(
			tag for tag, _, _ in getattr(schema, '_custom_tags', []))
	errors = []
	for path, tag_str in _find_unrecognized_tags(raw, known_tags):
		errors.append(dict(
			kind='unrecognized_tag',
			path=path,
			tag=tag_str,
			known_tags=sorted(known_tags),))
	return errors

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

def collect_errors(catalog,base,raw=None):
	"""
	Walk catalog nodes checking for exception reports and classify each error
	into missing keys and extra keys. when raw is provided, also checks for
	unrecognized YAML tags in the raw tree.

	Returns a list of structured error dicts with keys: path, tablename,
	missing, extra, exception, data. unrecognized tag errors have kind set
	to "unrecognized_tag".
	"""
	# check for unrecognized tags in the raw tree
	tag_errors = []
	if raw is not None:
		tag_errors = collect_tag_errors(raw, base)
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
			errors.append(dict(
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
		tag_paths = [tuple(te['path']) for te in tag_errors]
		filtered = []
		for err in errors:
			err_path = tuple(err['path'])
			is_cascade = any(
				tp[:len(err_path)] == err_path
				for tp in tag_paths)
			if is_cascade and not err['missing'] and not err['extra']:
				continue
			filtered.append(err)
		errors = filtered
	return tag_errors + errors

def format_errors(errors):
	"""
	Format a list of structured error dicts into a human-readable multiline
	string suitable for terminal output or exception messages.
	"""
	lines = ['validation errors in truss document:']
	for err in errors:
		path_str = ' > '.join(str(p) for p in err['path']) or 'root'
		if err.get('kind') == 'unrecognized_tag':
			tag = err['tag']
			lines.append(f'  {tag} (path: {path_str}):')
			lines.append(
				f'    unrecognized tag "{tag}" has no corresponding'
				f' model class')
			lines.append(
				f'    available tags: {", ".join(err["known_tags"])}')
			continue
		lines.append(f'  !{err["tablename"]} (path: {path_str}):')
		if err['missing']:
			lines.append(
				f'    missing keys: {", ".join(sorted(err["missing"]))}')
		if err['extra']:
			lines.append(
				f'    invalid keys: {", ".join(sorted(err["extra"]))}')
		# always show the underlying exception for diagnostics
		lines.append(
			f'    exception: {err["exception"]["exception"]!r}')
	return '\n'.join(lines)
