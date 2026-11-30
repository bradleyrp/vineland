#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Write editor configurations for a truss store.

One writer serves the sandbox command, the editor command, and consumers that
build a specification in memory. It generates the JSON Schemas that LSP-yaml
and yaml-language-server validate against, a Sublime Text project, a Helix
per-project configuration, a Neovim init, and a makefile, all inside the
store directory. Paths are relative wherever the editor resolves them from
the store directory, so the directory can move. A Sublime project whose
first folder is elsewhere gets absolute schema URIs instead. A store that
names an existing Sublime project has that file updated in place instead,
with its comments preserved.
"""

import os
import sys
import copy
import shlex
import json
import logging
import importlib
from pathlib import Path
from dataclasses import dataclass
from dataclasses import field

from vineland.truss.settings import subl_conf_def
from vineland.truss.settings import makefile_s
from vineland.truss.settings import helix_languages_toml
from vineland.truss.settings import nvim_init_lua

logger = logging.getLogger(__name__)

# the editors a store can ask for, in the order their files are written
EDITORS = ('sublime', 'helix', 'nvim')

@dataclass
class SchemaSpec:
	"""
	One schema target and the YAML files it validates, as globs relative to
	the store directory.
	"""
	target: str
	# an empty list means no JSON Schema is written for this target
	files: list = field(default_factory=lambda: ['*.yaml'])
	title: str | None = None
	json_schema: str | None = None

@dataclass
class EditorSpec:
	"""
	Everything the writer needs for one store. The root is the directory the
	files are written into. The first schema is the primary language server
	target and the rest are extras.
	"""
	name: str
	root: Path
	schemas: list
	editors: list = field(default_factory=lambda: list(EDITORS))
	folders: list = field(default_factory=list)
	sublime_update: str | None = None
	sublime_base: str | None = None
	# whether the editors start the truss language server
	lsp: bool = True

def spec_from_store(store):
	"""
	Build an EditorSpec from a registry store. The store carries _truss_root
	when it came from truss_finder; otherwise its path is resolved directly.
	"""
	from vineland.truss.config import _json_list
	from vineland.truss.config import store_root
	root = getattr(store, '_truss_root', None)
	if root is None:
		root = store_root(store, getattr(store, '_truss_config', None))
	schemas = []
	for entry in store.schema:
		# an omitted files column means every YAML file, while an explicit
		#   empty list opts the target out of JSON Schema validation
		files = ['*.yaml'] if entry.files is None else \
			_json_list(entry.files)
		schemas.append(SchemaSpec(
			target=entry.target, files=files,
			title=entry.title, json_schema=entry.json_schema))
	if not schemas:
		raise ValueError(f'store {store.name!r} lists no schema targets')
	editors = _json_list(store.editors) or list(EDITORS)
	unknown = [e for e in editors if e not in EDITORS]
	if unknown:
		raise ValueError(
			f'unknown editors {unknown} for store {store.name!r}, '
			f'expected a subset of {list(EDITORS)}')
	return EditorSpec(
		name=store.name, root=Path(root), schemas=schemas,
		editors=editors, folders=_json_list(store.folders),
		sublime_update=store.sublime_update,
		sublime_base=store.sublime_base,
		lsp=store.lsp is None or bool(store.lsp))

def _schema_stem(target):
	"""
	Return a short name for a target: the file stem of a schema.py path or
	the module name before the class in an import string.
	"""
	if target.endswith('.py'):
		return Path(target).stem
	parts = target.split('.')
	return parts[-2] if len(parts) > 1 else parts[-1]

def _target_arg(target, root):
	"""
	Return the target as the language server should receive it. A schema.py
	inside the root is written relative to it so the directory can move;
	one elsewhere is written absolute. Import strings pass through.
	"""
	if not target.endswith('.py'):
		return target
	path = Path(target).expanduser()
	if not path.is_absolute():
		path = root / path
	path = path.resolve()
	try:
		rel = path.relative_to(root.resolve())
	except ValueError:
		return str(path)
	return os.path.join('.', str(rel))

def _load_base(target, root):
	"""
	Import a schema target and finalize it as a document so join tables and
	the document wrapper exist before tags and the JSON Schema are read.
	"""
	from vineland.truss.target import get_truss_target
	from vineland.truss.truss import make_truss_document
	if target.endswith('.py'):
		path = Path(target).expanduser()
		if not path.is_absolute():
			path = root / path
		base = get_truss_target(str(path))
	else:
		base = get_truss_target(target)
	base.__tables__  # noqa: B018
	if 'document' not in base.__tables__:
		make_truss_document(base)
	return base

def _tags_for(base):
	"""
	Return the LSP-yaml custom tag entries for a base: one mapping tag per
	table including join tables and the document wrapper, plus the custom
	tags registered on the schema with their own types.
	"""
	from vineland.truss.schema import schema_for
	tags = [f'{cls.yaml_tag} mapping' for cls in base.tables.values()]
	schema = schema_for(base, default=None)
	if schema is not None:
		tags.extend(schema.yaml_custom_tags)
	seen = set()
	unique = []
	for tag in tags:
		if tag not in seen:
			seen.add(tag)
			unique.append(tag)
	return unique

def _json_schema_for(base, entry, title):
	"""
	Return the JSON Schema dict for a target, from the callable named by the
	entry when given, otherwise from generate_json_schema.
	"""
	if entry.json_schema:
		module_name, _, attr = entry.json_schema.rpartition('.')
		if not module_name:
			raise ValueError(
				f'json_schema {entry.json_schema!r} must be an import string '
				f'of the form package.module.function')
		func = getattr(importlib.import_module(module_name), attr)
		return func(base)
	from vineland.truss.jsonschema import generate_json_schema
	return generate_json_schema(base, title=title)

def _globs(files):
	"""
	Return a yaml.schemas value: the single glob as a string, or the list.
	"""
	files = list(files)
	return files[0] if len(files) == 1 else files

def _deep_merge(target, source):
	"""
	Merge source into target in place, recursing into dicts. Lists and
	scalars from source replace the target value.
	"""
	for key, value in source.items():
		if isinstance(value, dict) and isinstance(target.get(key), dict):
			_deep_merge(target[key], value)
		else:
			target[key] = value
	return target

def _shell_quote(text):
	"""
	Quote a string for sh -c inside a Lua double-quoted string.
	"""
	return "'" + text.replace("'", "'\\''") + "'"

def _collect_schemas(spec, root):
	"""
	Load every target of a specification and return the tag list, the map of
	JSON Schema files to globs, the written schema paths, and the language
	server arguments. The first target's schema is named .truss-schema.json
	so the language server's drift check finds it when that target is a
	schema.py in the root; the rest are named after their target.
	"""
	tags = []
	schema_map = {}
	written = {}
	targets = []
	used_names = set()
	for i, entry in enumerate(spec.schemas):
		base = _load_base(entry.target, root)
		for tag in _tags_for(base):
			if tag not in tags:
				tags.append(tag)
		targets.append(_target_arg(entry.target, root))
		if not entry.files:
			continue
		stem = _schema_stem(entry.target)
		title = entry.title or (
			spec.name if i == 0 else f'{spec.name}-{stem}')
		name = '.truss-schema.json' if i == 0 else \
			f'.truss-schema-{stem}.json'
		if name in used_names:
			name = f'.truss-schema-{stem}-{i}.json'
		used_names.add(name)
		schema_fn = root / name
		schema_fn.write_text(
			json.dumps(_json_schema_for(base, entry, title), indent='\t'))
		written[f'schema:{stem}'] = schema_fn
		schema_map[os.path.join('.', name)] = _globs(entry.files)
	lsp_args = ['truss', 'lsp', 'start', '-t', targets[0]]
	for extra in targets[1:]:
		lsp_args.extend(['-e', extra])
	return tags, schema_map, written, lsp_args

def _paired_args(lsp_args, schema_map):
	"""
	Return the server arguments for an editor that also runs LSP-yaml or
	yaml-language-server against the JSON Schemas. Those report missing and
	invalid keys themselves, so the truss server stands down on them to
	avoid duplicate diagnostics. Without a JSON Schema there is nothing to
	pair with and the truss server keeps reporting keys. Neovim runs the
	truss server alone and never gets this form.
	"""
	if not schema_map:
		return list(lsp_args)
	return lsp_args[:3] + ['--no-schema-keys'] + lsp_args[3:]

def _sublime_schemas(schema_map, root, folders, project_dn):
	"""
	Return the yaml.schemas mapping for a Sublime project. Sublime sends the
	first project folder as the workspace root, and yaml-language-server
	joins a relative schema path onto that folder, not onto the directory of
	the project file. A schema inside the first folder is written relative
	to it so the tree can move as a whole. Any other schema is written as an
	absolute file URI, which resolves regardless of the workspace.
	"""
	workspace_dn = None
	if folders:
		path = Path(folders[0].get('path', '.')).expanduser()
		workspace_dn = (project_dn / path).resolve()
	result = {}
	for name, globs in schema_map.items():
		schema_fn = (root / name).resolve()
		if workspace_dn is not None and \
				schema_fn.is_relative_to(workspace_dn):
			key = './' + schema_fn.relative_to(workspace_dn).as_posix()
		else:
			key = schema_fn.as_uri()
		result[key] = globs
	return result

def _sublime_command(lsp_command, project_dn):
	"""
	Return the server command for a Sublime project. Sublime LSP expands
	${project_path}, the directory of the project file, in a client command,
	so a vv inside that directory, such as one in the project venv, is written
	relative to it and a tracked project file does not record the path of
	one machine. A vv elsewhere stays absolute.
	"""
	vv = Path(lsp_command[0])
	# resolve the directory only, since the venv may link vv elsewhere
	vv = vv.parent.resolve() / vv.name
	try:
		rel = vv.relative_to(Path(project_dn).resolve())
	except ValueError:
		return list(lsp_command)
	return ['${project_path}/' + rel.as_posix()] + list(lsp_command[1:])

def _update_sublime(spec, root, tags, schema_map, lsp_command):
	"""
	Update the existing Sublime project named by the specification in place
	and return its path. Schema paths are resolved against the first folder
	of that project, which is where the language server looks for them.
	"""
	from vineland.truss.config import _require_json_five
	from vineland.truss.config import truss_update_sublime_project
	_require_json_five()
	import json5
	project_fn = Path(spec.sublime_update).expanduser()
	if not project_fn.is_absolute():
		project_fn = root / project_fn
	project_dn = project_fn.resolve().parent
	folders = json5.loads(project_fn.read_text()).get('folders', [])
	schemas = _sublime_schemas(schema_map, root, folders, project_dn)
	truss_update_sublime_project(
		tags, project_fn, schemas=schemas or None,
		lsp_command=_sublime_command(lsp_command, project_dn)
			if spec.lsp else None)
	return project_fn

def _write_sublime(spec, root, tags, schema_map, lsp_command):
	"""
	Write a new Sublime project for the store and return its path. The
	project starts from the package template, or from the base project the
	specification names, and keeps that project's own folders.
	"""
	if spec.sublime_base:
		from vineland.truss.config import _require_json_five
		_require_json_five()
		import json5
		base_fn = Path(spec.sublime_base).expanduser()
		if not base_fn.is_absolute():
			base_fn = root / base_fn
		project = json5.loads(base_fn.read_text())
		# the base project may refer to its own directory as ".", which is
		#   wrong once the generated file lives elsewhere
		base_dn = str(base_fn.resolve().parent)
		for folder in project.get('folders', []):
			if folder.get('path') == '.' and base_dn != str(root):
				folder['path'] = base_dn
	else:
		project = copy.deepcopy(subl_conf_def)
	folders = project.setdefault('folders', [])
	if not folders:
		folders.append({'path': '.'})
	have = {f.get('path') for f in folders}
	for folder in spec.folders:
		if folder not in have:
			folders.append({'path': folder})
	schemas = _sublime_schemas(schema_map, root, folders, root)
	lsp_block = {'custom-lsp': {
		'enabled': True,
		'command': _sublime_command(lsp_command, root),
		'selector': 'source.yaml'}} if spec.lsp else {}
	_deep_merge(project, {'settings': {
		'inhibit_word_completions': True,
		'auto_complete_selector': '-',
		'auto_complete_triggers': [
			{'selector': 'source.yaml', 'characters': '! '}],
		'LSP': {
			'LSP-yaml': {
				'enabled': True,
				# the truss server owns completion, definition, and rename
				#   for YAML, so LSP-yaml stands down on those and keeps
				#   validation and hover
				'disabled_capabilities': {
					'completionProvider': True,
					'definitionProvider': True,
					'renameProvider': True},
				'settings': {
					'yaml.completion': True,
					'yaml.validate': True,
					'yaml.customTags': tags,
					**({'yaml.schemas': schemas}
						if schemas else {})},
				'selector': 'source.yaml'},
			**lsp_block}}})
	project_fn = root / f'{spec.name}.sublime-project'
	project_fn.write_text(json.dumps(project, indent='\t'))
	return project_fn

def _write_helix(root, vv_abs, lsp_args, paired_args, schema_map, tags):
	"""
	Write the Helix per-project configuration and return its path. Helix
	runs yaml-language-server from the PATH, so the truss server is paired
	with it and stands down on key errors only when that server is
	installed and a JSON Schema was written; otherwise the truss server runs
	alone and reports keys itself.
	"""
	import shutil
	from vineland.truss.settings import helix_schemas_section
	helix_dn = root / '.helix'
	helix_dn.mkdir(exist_ok=True)
	paired = bool(schema_map) and shutil.which(
		'yaml-language-server') is not None
	if paired:
		servers = ['yaml-language-server', 'truss-lsp']
		args = paired_args
		args_note = (
			'# yaml-language-server reports missing and invalid keys via '
			'the JSON Schema, so\n#   truss-lsp stands down on those to '
			'avoid duplicate diagnostics\n')
		schemas_toml = ', '.join(
			f'{json.dumps(name)} = {json.dumps(globs)}'
			for name, globs in schema_map.items())
		schemas_section = helix_schemas_section.format(
			tags=json.dumps(tags), schemas=schemas_toml)
	else:
		servers = ['truss-lsp']
		args = lsp_args
		args_note = (
			'# yaml-language-server was not found on the PATH when this '
			'file was written, so\n#   truss-lsp reports missing and '
			'invalid keys itself. install it and regenerate\n#   to add '
			'schema hover and validation\n')
		schemas_section = ''
	helix_fn = helix_dn / 'languages.toml'
	helix_fn.write_text(helix_languages_toml.format(
		servers=json.dumps(servers), vv_abs=vv_abs, args_note=args_note,
		args=json.dumps(args), schemas_section=schemas_section))
	return helix_fn

def _write_nvim(root, vv_abs, lsp_args):
	"""
	Write the Neovim init and return its path. Schema.py targets are joined
	to the init file's own directory at runtime so the directory can move;
	import strings pass through.
	"""
	parts = [_shell_quote(vv_abs)]
	for arg in lsp_args:
		if arg.startswith('./'):
			parts.append("'\" .. sandbox_dir .. \"/" + arg[2:] + "'")
		else:
			parts.append(_shell_quote(arg))
	cmd_lua = '"' + ' '.join(parts) + ' 2>/tmp/truss-lsp.log"'
	nvim_fn = root / 'nvim-lsp.lua'
	nvim_fn.write_text(nvim_init_lua.format(cmd_lua=cmd_lua))
	return nvim_fn

def find_nvim_init(start):
	"""
	Return the nearest nvim-lsp.lua in the directory of start, a file or a
	directory that need not exist yet, or in a directory above it. Raises
	ValueError when there is none, naming the command that writes one when
	a local registry or a sandbox schema.py lies on the way up.
	"""
	here = Path(start).expanduser().resolve()
	if not here.is_dir():
		here = here.parent
	hint = None
	for path in (here, *here.parents):
		init = path / 'nvim-lsp.lua'
		if init.is_file():
			return init
		if hint is None and (path / '.vineland' / 'settings.yaml').is_file():
			hint = f'write it with "vv truss editor -p {path}"'
		elif hint is None and (path / 'schema.py').is_file():
			hint = f'write it with "vv truss lsp sandbox -p {path}"'
	message = f'no nvim-lsp.lua at or above {here}'
	raise ValueError(f'{message}; {hint}' if hint else message)

def nvim_command(files, cwd=None):
	"""
	Return the command that opens files in Neovim with the init of their
	project, found by find_nvim_init from the first file, or from cwd when
	no file is given. The init locates the project from its own path, so the
	command works from any working directory. Raises ValueError when the
	files belong to different projects.
	"""
	files = [Path(f) for f in files]
	starts = files or [Path(cwd or Path.cwd())]
	inits = {find_nvim_init(f) for f in starts}
	if len(inits) > 1:
		raise ValueError('the files belong to projects with different '
			'nvim-lsp.lua files: ' + ', '.join(sorted(map(str, inits))))
	return ['nvim', '-u', str(inits.pop()), *map(str, files)]

def _write_makefile(spec, root, vv_abs):
	"""
	Write the makefile that opens the store in each editor and return its
	path. The data file it opens is the first glob of the first schema when
	that names one file, otherwise data.yaml. The vv-nvim target runs the
	vv of the environment that wrote the makefile, as the editor files do.
	"""
	first = spec.schemas[0].files[0] if spec.schemas[0].files else \
		'data.yaml'
	data = first if '*' not in first else 'data.yaml'
	makefile_fn = root / 'makefile'
	makefile_fn.write_text(makefile_s.format(
		data=data, name=spec.name, vv=shlex.quote(vv_abs)))
	return makefile_fn

def write_editor_configs(spec):
	"""
	Write the editor files for a specification and return a dict mapping a
	short label to each path written. The JSON Schemas are always written
	since every editor reads them. The makefile only belongs with a generated
	project that also carries the Helix or Neovim files.
	"""
	root = Path(spec.root).expanduser().resolve()
	if not root.is_dir():
		raise FileNotFoundError(f'store directory {root} does not exist')
	vv_abs = os.path.join(os.path.dirname(sys.executable), 'vv')
	tags, schema_map, written, lsp_args = _collect_schemas(spec, root)
	paired_args = _paired_args(lsp_args, schema_map)
	lsp_command = [vv_abs] + paired_args
	if 'sublime' in spec.editors:
		if spec.sublime_update:
			written['sublime'] = _update_sublime(
				spec, root, tags, schema_map, lsp_command)
		else:
			written['sublime'] = _write_sublime(
				spec, root, tags, schema_map, lsp_command)
	if 'helix' in spec.editors and spec.lsp:
		written['helix'] = _write_helix(
			root, vv_abs, lsp_args, paired_args, schema_map, tags)
	if 'nvim' in spec.editors and spec.lsp:
		written['nvim'] = _write_nvim(root, vv_abs, lsp_args)
	terminal = {'helix', 'nvim'} & set(spec.editors)
	if terminal and spec.lsp and not spec.sublime_update:
		written['makefile'] = _write_makefile(spec, root, vv_abs)
	logger.info(f'editor configuration ready at {root}')
	logger.info(
		f'manual test: cd {root} && {" ".join([vv_abs] + lsp_args)}')
	return written
