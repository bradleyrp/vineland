#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import io
import os
import re
import sys
import subprocess
import importlib.util
from typing import Sequence

import logging

logger = logging.getLogger(__name__)

def catalog(base,path=None):
	"""
	Traverse all paths in a nested dictionary.
	Returns a list of pairs: paths and values.
	"""
	if not path:
		path = []
	if isinstance(base,dict):
		for x in base.keys():
			local_path = path[:]+[x]
			for b in catalog(base[x],local_path):
				yield b
	# note that interpretation of sequences was added a bit later, so this might
	#   not be fully backwards-compatible with some applications
	elif isinstance(base,Sequence):
		for ii,i in enumerate(base):
			yield tuple(path+[ii]),i
	# we yield tuples in case you want to use set to comparethe results
	else:
		yield tuple(path),base

def delve(o,*k):
	"""
	Return items from a nested dict.
	"""
	return delve(o[k[0]],*k[1:]) if len(k) > 1 else o[k[0]]  # type: ignore

def delvetry(o,*k,default=None):
	"""
	Return items from a nested dict.
	"""
	try:
		return delve(o,*k)
	except Exception:
		return default

def delveset(o,*k,**kwargs):
	"""
	Utility function for adding a path to a nested dict.
	"""
	value = kwargs.pop('value',None)
	if value is None:
		raise Exception('delveset needs a value')
	if kwargs:
		raise Exception('unprocessed kwargs %s' % str(kwargs))
	if len(k) == 0:
		raise Exception('delveset needs a path')
	elif len(k) == 1:
		try:
			o[k[0]] = value
		except Exception:
			logger.error('cannot make a delveset assignment of %s to %s' % (
				k[0],str(o)))
			raise
	else:
		if k[0] not in o:
			o[k[0]] = {}
		delveset(o[k[0]],*k[1:],value=value)

def catalog_r(cat):
	"""
	Reverse a dict of a catalog into a dict.
	"""
	out = {}
	for i,j in cat.items():
		delveset(out,*i,value=j)
	return out

def dictdiff(a,b):
	"""Take the diff between nested dictionaries."""
	cat_a = dict(catalog(a))
	cat_b = dict(catalog(b))
	keys_a = set(cat_a.keys())
	keys_b = set(cat_b.keys())
	# get the common paths to log changes
	changes_paths = set(keys_a).intersection(keys_b)
	changes = {}
	for path in changes_paths:
		l = cat_a[path]  # noqa: E741
		r = cat_b[path]
		if l != r:
			changes[path] = (l,r)
	deletes = dict([(i,cat_a[i]) for i in keys_a - keys_b])
	adds = dict([(i,cat_b[i]) for i in keys_b - keys_a])
	out = {}
	if adds:
		out['+'] = adds
	if deletes:
		out['-'] = deletes
	if changes:
		out['~'] = changes
	for k,v in out.items():
		out[k] = catalog_r(v)
	return out

def clipboard(cmd,strict=False):
	"""
	Copy something to the clipboard.
	"""
	# dev: silent error on Linux because this is not completed yet
	if sys.platform == 'linux':
		if not strict:
			return
		raise NotImplementedError('clipboard is not implemented on Linux')
	if sys.platform == 'darwin':
		util = 'pbcopy'
		subprocess.run(util,universal_newlines=True,input=cmd)
		return
	raise NotImplementedError(
		'clipboard not configured for platform: %s' % sys.platform)

class classprop:
	"""
	Recent-vintage python removed the recently-added ability to stack
	`@property` and `@classmethod` so we recapitalte this here with a simple
	decorator.
	"""
	# via: qwen3-coder-30B, question:
	#   python make a @property that is also a @classmethod
	def __init__(self, func):
		self.func = func
	def __get__(self, instance, owner):
		return self.func(owner)

def import_remote(*,name,path):
	"""
	Import a script from a path under the given module name and register it in
	sys.modules, so that tools such as inspect.getfile can find the source of
	the classes it defines. A module already registered under that name is
	replaced. Use a name unique to the path when several scripts are loaded.
	"""
	# via claude sonnet 4.5
	spec = importlib.util.spec_from_file_location(name,path)
	mod = importlib.util.module_from_spec(spec)  # pyright: ignore[reportArgumentType]  # noqa: E501
	sys.modules[name] = mod
	spec.loader.exec_module(mod)  # pyright: ignore[reportOptionalMemberAccess]
	return mod

def module_name_for_path(path):
	"""
	Return a module name unique to a script path, for import_remote. The name
	combines the file stem with a short hash of the absolute path so that two
	scripts called schema.py in different directories do not collide.
	"""
	import hashlib
	resolved = os.path.abspath(os.path.expanduser(str(path)))
	stem = re.sub(r'\W', '_', os.path.splitext(os.path.basename(resolved))[0])
	digest = hashlib.sha1(resolved.encode()).hexdigest()[:8]
	return f'vineland_target_{stem}_{digest}'

def yaml_str(*,yaml,obj,**options):
	"""
	Wrapper for ruamel.yaml to make a string.
	Send along a `yaml` instance and `obj`.
	"""
	# cannot dump numpy floats by default so you must cast
	# via: https://stackoverflow.com/a/71205728
	explain = (
		'caught an error dumping an object. please check the type and '
		'add a representer if necessary (e.g. numpy.float64 cannot be '
		'natively dumped)')
	error_keys = [
		r'cannot represent an object']
	# via: https://stackoverflow.com/a/63179923
	string_stream = io.StringIO()
	try:
		yaml.dump(obj, string_stream, **options)
	except Exception as e:
		for error_key in error_keys:
			if re.findall(
				error_key,
				str(e)):
				logger.warning('warning: %s' % explain)
				raise
			else:
				raise
	output_str = string_stream.getvalue()
	string_stream.close()
	return output_str
