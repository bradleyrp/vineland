#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import logging
import contextvars
from typing import Any
from pathlib import Path, PurePath
from vineland.truss.truss import get_yaml

# ATTRIBUTION: via anthropic claude code opus 4.6. this code had significant
#   contributions from AI, which connected the vineland.truss tooling to
#   specific editors listed below. see truss/README.md for more detail

# truss configuration for sublime project to implement LSP
subl_conf_def = {
	'folders': [{'path': '.'}],
	'settings': {
		'inhibit_word_completions': True,
		'auto_complete_selector': '-',
		'auto_complete_triggers': [
			{'selector': 'source.yaml', 'characters': '! '}],
		'LSP': {'LSP-yaml': {
			'enabled': True,
			'disabled_capabilities': {
				'completionProvider': True,},
			'settings': {
				'yaml.completion': True,
				'yaml.validate': True,},
			'selector': 'source.yaml',},
			'custom-lsp': {
				'enabled': True,
				'selector': 'source.yaml'}}}}

# makefile for an LSP sandbox
# the name is the one the writer gave the sublime project, which can differ
#   from the directory name, as in the demo project
makefile_s = """\
NAME := {name}
DATA ?= {data}
.PHONY: subl hx nvim vv-nvim
define WORKSPACE_FILE
{{
	"expanded_folders":
	[
		"$(PWD)"
	],
}}
endef
export WORKSPACE_FILE
$(NAME).sublime-workspace:
	@echo "$$WORKSPACE_FILE" > $@
subl: $(NAME).sublime-workspace
	subl -n $(NAME).sublime-project
hx:
	hx $(DATA)
nvim:
	nvim -u nvim-lsp.lua $(DATA)
vv-nvim:
	{vv} truss nvim $(DATA)
"""

# helix per-project LSP configuration template
# the servers, command, args, and schema section are filled in by the editor
#   writer, which pairs truss-lsp with yaml-language-server only when that
#   server is installed
helix_languages_toml = """\
[[language]]
name = "yaml"
language-servers = {servers}

[language-server.truss-lsp]
command = "{vv_abs}"
{args_note}args = {args}
{schemas_section}"""

helix_schemas_section = """
[language-server.yaml-language-server.config.yaml]
# the truss tags, so yaml-language-server does not report them as unresolved
customTags = {tags}
schemas = {{ {schemas} }}
"""

# neovim minimal init for LSP without plugins
# launches truss-lsp on yaml files via vim.lsp.start (neovim 0.11+)
nvim_init_lua = """\
local sandbox_dir = vim.fn.fnamemodify(debug.getinfo(1, 'S').source:sub(2), ':p:h')
vim.api.nvim_create_autocmd('FileType', {{
  pattern = 'yaml',
  callback = function()
    vim.lsp.start({{
      name = 'truss-lsp',
      cmd = {{ 'sh', '-c', {cmd_lua} }},
      root_dir = sandbox_dir,
    }})
  end,
}})
-- enable completion once the LSP client attaches
vim.api.nvim_create_autocmd('LspAttach', {{
  callback = function(ev)
    vim.lsp.completion.enable(true, ev.data.client_id, ev.buf, {{ autotrigger = true }})
  end,
}})
-- confirm completion with Enter when the popup menu is visible
local function t(s) return vim.api.nvim_replace_termcodes(s, true, true, true) end
vim.keymap.set('i', '<CR>', function()
  return vim.fn.pumvisible() == 1 and t('<C-y>') or t('<CR>')
end, {{ expr = true }})
-- show diagnostic messages inline after the offending line, since neovim
--   0.11 shows only the sign and underline by default
vim.diagnostic.config({{ virtual_text = true, severity_sort = true }})
-- diagnostic keybindings: ]d and [d jump between diagnostics, <leader>e
--   opens the full message for the cursor line in a float, and <leader>q
--   lists every diagnostic in the location list. <leader> is backslash
--   unless mapleader is set
vim.keymap.set('n', ']d', vim.diagnostic.goto_next, {{ desc = 'next diagnostic' }})
vim.keymap.set('n', '[d', vim.diagnostic.goto_prev, {{ desc = 'previous diagnostic' }})
vim.keymap.set('n', '<leader>e', vim.diagnostic.open_float, {{ desc = 'show diagnostic' }})
vim.keymap.set('n', '<leader>q', vim.diagnostic.setloclist, {{ desc = 'list diagnostics' }})
-- lsp keybindings for the remaining server features. <leader>a opens the
--   code action menu for the cursor line or the visual selection, K shows
--   hover, and gd jumps from a key to its schema definition. neovim 0.11
--   also maps gra (code action) and <C-]> (definition) by default
vim.keymap.set({{ 'n', 'x' }}, '<leader>a', vim.lsp.buf.code_action, {{ desc = 'code action' }})
vim.keymap.set('n', 'K', vim.lsp.buf.hover, {{ desc = 'hover' }})
vim.keymap.set('n', 'gd', vim.lsp.buf.definition, {{ desc = 'go to definition' }})
-- always show the error margin so text does not shift when they change
vim.opt.signcolumn = "yes"
-- do not auto-select the first completion item
vim.opt.completeopt = {{ 'menuone', 'noselect', 'popup' }}
-- show LSP progress messages in the command line
vim.api.nvim_create_autocmd('LspProgress', {{
  callback = function(ev)
    local data = ev.data
    if data and data.params and data.params.value then
      local val = data.params.value
      local msg = val.message or val.title or ''
      if val.kind == 'end' then
        vim.cmd('echo ""')
      else
        vim.cmd('redraw')
        print(msg)
      end
    end
  end,
}})
-- statusline with LSP name and diagnostic counts
vim.opt.statusline = "%f %m%= %{{v:lua.truss_status()}} %l:%c"
function truss_status()
  local clients = vim.lsp.get_clients({{ bufnr = 0 }})
  if #clients == 0 then return '' end
  local names = {{}}
  for _, c in ipairs(clients) do names[#names+1] = c.name end
  local e = #vim.diagnostic.get(0, {{ severity = vim.diagnostic.severity.ERROR }})
  local w = #vim.diagnostic.get(0, {{ severity = vim.diagnostic.severity.WARN }})
  local parts = table.concat(names, ',')
  if e > 0 then parts = parts .. ' E:' .. e end
  if w > 0 then parts = parts .. ' W:' .. w end
  if e == 0 and w == 0 then parts = parts .. ' ok' end
  return '[' .. parts .. ']'
end
"""

# FEATURE layered config system

_load_context: contextvars.ContextVar[Any] = \
	contextvars.ContextVar('truss_load_context')

class load_context:
	"""
	Context manager that makes config available during YAML loading.
	"""
	def __init__(self, config):
		self._config = config
	def __enter__(self):
		self._token = _load_context.set(self._config)
		return self._config
	def __exit__(self, *exc):
		_load_context.reset(self._token)

def get_load_context():
	"""
	Retrieve the current load context.
	Raises RuntimeError if called outside a load_context() block.
	"""
	try:
		return _load_context.get()
	except LookupError:
		raise RuntimeError(
			"No load context. Wrap truss_loads() in a "
			"load_context(config) block.")

logger = logging.getLogger(__name__)

def register_path_representer(base=None):
	"""
	Register a YAML representer so pathlib.Path values dump as plain strings.

	Schema YAML instances built by make_isolated_yaml already have this, so a
	call is only needed for the shared default instance (base=None) or a YAML
	instance built by other means. It is idempotent.
	"""
	yaml = get_yaml(base)
	if getattr(yaml, '_path_representer_registered', False):
		return
	def _represent_path(representer, data):
		return representer.represent_scalar(
			'tag:yaml.org,2002:str', str(data))
	yaml.representer.add_multi_representer(PurePath, _represent_path)
	# note monkey patch requires ignore
	yaml._path_representer_registered = True  # pyright: ignore[reportAttributeAccessIssue]

def config_dir(app_name, *, local_root=None):
	"""
	Return the directory that holds an application's configuration without
	touching the filesystem. When local_root is given and a .{app_name}
	directory exists there, that directory is the configuration directory and
	the global location is ignored entirely, so a project-local configuration
	replaces the global one rather than layering over it. Otherwise the global
	location ~/.config/{app_name} is returned. Every file an application keeps
	alongside its settings, such as instance files or generated editor
	projects, should be placed relative to this directory so that the local
	rule covers all of them.
	"""
	if local_root is not None:
		local_dn = Path(local_root).expanduser() / f'.{app_name}'
		if local_dn.is_dir():
			return local_dn
	return Path.home() / ".config" / app_name

def get_config_path(app_name, *, local_root=None):
	"""
	Return the path to settings.yaml without touching the filesystem. The
	directory comes from config_dir, so a project-local .{app_name}/ under
	local_root wins over ~/.config/{app_name}/. The directory is created by
	save_settings when a file is first written.
	"""
	return config_dir(app_name, local_root=local_root) / 'settings.yaml'

def load_settings(app_name, base, *, local_root=None):
	"""
	Read existing settings.yaml. Returns None if missing.
	"""
	config_fn = get_config_path(app_name, local_root=local_root)
	if not config_fn.exists():
		return None
	yaml = get_yaml(base)
	with open(config_fn) as fp:
		return yaml.load(fp.read())

def save_settings(app_name, base, instance, *, local_root=None):
	"""
	Write a config model instance to settings.yaml.
	"""
	config_fn = get_config_path(app_name, local_root=local_root)
	config_fn.parent.mkdir(parents=True, exist_ok=True)
	register_path_representer(base)
	yaml = get_yaml(base)
	with open(config_fn, 'w') as fp:
		yaml.dump(instance, fp)

_TRUE_WORDS = {'1', 'true', 'yes', 'on'}
_FALSE_WORDS = {'0', 'false', 'no', 'off'}

def _coerce_env_value(field_name, value, python_type):
	"""
	Convert an environment variable string to the field's Python type. Raises
	ValueError with the field name when the text cannot be converted.
	"""
	if python_type is bool:
		word = value.strip().lower()
		if word in _TRUE_WORDS:
			return True
		if word in _FALSE_WORDS:
			return False
		raise ValueError(
			f'{field_name}: expected a boolean word such as true or false, '
			f'got {value!r}')
	if python_type in (int, float):
		try:
			return python_type(value)
		except ValueError:
			raise ValueError(
				f'{field_name}: expected {python_type.__name__}, '
				f'got {value!r}') from None
	return value

def _field_types(model):
	"""
	Map field names to Python types for a config model, using the mapped
	columns when the model is finalized and the annotations otherwise. Fields
	whose type is not a scalar map to str.
	"""
	from sqlalchemy import Integer, Float, Boolean
	result = {}
	try:
		from sqlalchemy import inspect as sa_inspect
		mapper = sa_inspect(model)
	except Exception:
		mapper = None
	if mapper is not None:
		for col in mapper.columns:
			kind = str
			if isinstance(col.type, Boolean):
				kind = bool
			elif isinstance(col.type, Integer):
				kind = int
			elif isinstance(col.type, Float):
				kind = float
			result[col.key] = kind
		return result
	for field_name in _get_fields(model):
		ann = None
		for cls in model.__mro__:
			ann = getattr(cls, '__annotations__', {}).get(field_name)
			if ann is not None:
				break
		inner = _scalar_annotation(ann)
		kind = str
		for candidate in (bool, int, float):
			if inner is candidate or (
				isinstance(inner, str) and inner == candidate.__name__):
				kind = candidate
		result[field_name] = kind
	return result

def _scalar_annotation(ann):
	"""
	Return the type inside an optional or Annotated annotation, so that
	int | None, Annotated[int, ...], and Annotated[int | None, ...] | None
	all give int.
	"""
	from typing import Annotated, get_args, get_origin
	from vineland.truss.schema import _unwrap_optional
	inner, _ = _unwrap_optional(ann)
	if get_origin(inner) is Annotated:
		inner, _ = _unwrap_optional(get_args(inner)[0])
	return inner

def scan_env(app_name, model):
	"""
	Check os.environ for {APP_NAME}_{FIELD} variables matching model columns.
	Returns a dict of found values converted to the column type, so an
	integer column receives an int and a boolean column receives a bool.
	"""
	prefix = app_name.upper()
	result = {}
	field_types = _field_types(model)
	for field_name in _get_fields(model):
		env_name = f'{prefix}_{field_name.upper()}'
		value = os.environ.get(env_name)
		if value is not None:
			result[field_name] = _coerce_env_value(
				env_name, value, field_types.get(field_name, str))
	return result

def list_env(app_name, model):
	"""
	Return list of (env_var_name, field_name, current_value_or_None) for all
	recognized env vars. Used by debug commands.
	"""
	prefix = app_name.upper()
	result = []
	for field_name in _get_fields(model):
		env_name = f'{prefix}_{field_name.upper()}'
		value = os.environ.get(env_name)
		result.append((env_name, field_name, value))
	return result

def resolve_settings(app_name, base, model, *,
	defaults=None, cli=None, local_root=None):
	"""
	Resolve a config model from layered sources.
	Precedence (from low to high): defaults, settings.yaml, env vars, cli args.

	Parameters
	----------
	app_name : str
	    Determines config path and env var prefix.
	base : TrussBase subclass
	    Ensures YAML tags are registered.
	model : class
	    Config model class to instantiate.
	defaults : dict, optional
	    Hardcoded fallback values.
	cli : dict, optional
	    CLI arg values (None entries are skipped).
	local_root : str or Path, optional
	    If given and .{app_name}/ exists there, use that for settings.

	Returns
	-------
	Instance of `model` with merged values.
	"""
	merged = dict(defaults or {})
	# layer 2: settings.yaml
	existing = load_settings(app_name, base, local_root=local_root)
	if existing is not None:
		file_data = _instance_to_dict(existing)
		if not file_data:
			config_fn = get_config_path(app_name, local_root=local_root)
			report = getattr(existing, '_exception_report', None)
			if report:
				raise RuntimeError(
					f'failed to load {config_fn}: {report["exception"]}')
			raise RuntimeError(
				f'{config_fn} exists but produced no usable fields '
				f'(loaded type: {type(existing).__name__}). '
				f're-run init to regenerate the file.')
		_overlay(merged, file_data)
	# layer 3: env vars
	_overlay(merged, scan_env(app_name, model))
	# layer 4: cli args
	if cli is not None:
		_overlay(merged, cli)
	return model(**merged)

def _get_fields(model):
	"""
	Get field names from a model columns (excluding id and type).
	"""
	try:
		from sqlalchemy import inspect as sa_inspect
		mapper = sa_inspect(model)
		return [c.key for c in mapper.columns
			if c.key not in ('id', 'type')]
	except Exception:
		# fallback for non-finalized models: walk annotations
		# stopping before TrussBase internals
		fields = []
		for cls in model.__mro__:
			if cls.__name__ in ('TrussBase', 'object', 'SerializerMixin',
				'YAMLAlchemy', 'DeclarativeBase', 'TrussBaseRaw'):
				break
			for k in getattr(cls, '__annotations__', {}):
				if not k.startswith('_') and k not in fields:
					fields.append(k)
		return fields

def _instance_to_dict(instance):
	"""
	Extract field values from a model instance as a dict. Nested rows are
	included under the name of their relationship when there are any, so that
	an empty list does not replace a lower layer.
	"""
	from sqlalchemy import inspect as sa_inspect
	result = {}
	for field_name in _get_fields(type(instance)):
		if hasattr(instance, field_name):
			result[field_name] = getattr(instance, field_name)
	# _get_fields names columns only, since an environment variable cannot
	#   supply nested rows
	mapper = sa_inspect(type(instance), raiseerr=False)
	for rel in getattr(mapper, 'relationships', ()):
		if rel.uselist:
			rows = list(getattr(instance, rel.key))
			if rows:
				result[rel.key] = rows
	return result

def _overlay(target, source):
	"""
	Overlay non-None values from source onto target.
	"""
	for k, v in source.items():
		if v is not None:
			target[k] = v
