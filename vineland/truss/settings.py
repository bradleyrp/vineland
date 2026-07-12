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
makefile_s = """\
CURRENT_DIR := $(shell pwd)
NAME := $(notdir $(CURRENT_DIR))
.PHONY: subl hx nvim
define WORKSPACE_FILE
{
	"expanded_folders":
	[
		"$(PWD)"
	],
}
endef
export WORKSPACE_FILE
$(NAME).sublime-workspace:
	@echo "$$WORKSPACE_FILE" > $@
subl: $(NAME).sublime-workspace
	subl -n $(NAME).sublime-project
hx:
	hx data.yaml
nvim:
	nvim -u nvim-lsp.lua data.yaml
"""

# helix per-project LSP configuration template
# the command and args are filled in by make_sandbox
helix_languages_toml = """\
[[language]]
name = "yaml"
language-servers = ["yaml-language-server", "truss-lsp"]

[language-server.truss-lsp]
command = "{vv_abs}"
# yaml-language-server reports missing and invalid keys via the JSON Schema, so
#   truss-lsp stands down on those to avoid duplicate diagnostics
args = ["truss", "lsp", "start", "--no-schema-keys", "-t", "{schema_rel}"]

[language-server.yaml-language-server.config.yaml]
schemas = {{ "./.truss-schema.json" = "*.yaml" }}
"""

# neovim minimal init for LSP without plugins
# launches truss-lsp on yaml files via vim.lsp.start (neovim 0.11+)
nvim_init_lua = """\
vim.api.nvim_create_autocmd('FileType', {{
  pattern = 'yaml',
  callback = function()
    vim.lsp.start({{
      name = 'truss-lsp',
      cmd = {{ '{vv_abs}', 'truss', 'lsp', 'start', '-t', '{schema_rel}' }},
      root_dir = vim.fn.getcwd(),
    }})
    vim.lsp.start({{
      name = 'yamlls',
      cmd = {{ 'yaml-language-server', '--stdio' }},
      root_dir = vim.fn.getcwd(),
      settings = {{
        yaml = {{
          schemas = {{ ['./.truss-schema.json'] = '*.yaml' }},
          customTags = {custom_tags_lua},
        }},
      }},
    }})
  end,
}})
-- enable completion once an LSP client attaches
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
-- diagnostic keybindings
vim.keymap.set('n', ']d', vim.diagnostic.goto_next, {{ desc = 'next diagnostic' }})
vim.keymap.set('n', '[d', vim.diagnostic.goto_prev, {{ desc = 'previous diagnostic' }})
vim.keymap.set('n', '<leader>e', vim.diagnostic.open_float, {{ desc = 'show diagnostic' }})
-- always show the error margin so text does not shift when they change
vim.opt.signcolumn = "yes"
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
      cmd = {{ 'sh', '-c', "'{vv_abs}' truss lsp start -t '" .. sandbox_dir .. "/{schema_rel_bare}' 2>/tmp/truss-lsp.log" }},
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
-- diagnostic keybindings
vim.keymap.set('n', ']d', vim.diagnostic.goto_next, {{ desc = 'next diagnostic' }})
vim.keymap.set('n', '[d', vim.diagnostic.goto_prev, {{ desc = 'previous diagnostic' }})
vim.keymap.set('n', '<leader>e', vim.diagnostic.open_float, {{ desc = 'show diagnostic' }})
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

# back-compat alias for the former private name
_ensure_path_representer = register_path_representer

def get_config_path(app_name, *, local_root=None):
	"""
	Return the path to settings.yaml.
	If local_root is given and .{app_name}/ exists there, use that
	directory. Otherwise fall back to ~/.config/{app_name}/.
	"""
	if local_root is not None:
		local_dn = Path(local_root) / f'.{app_name}'
		if local_dn.is_dir():
			return local_dn / 'settings.yaml'
	config_dn = Path.home() / ".config" / app_name
	config_fn = config_dn / "settings.yaml"
	if not config_dn.is_dir():
		config_dn.mkdir(parents=True, exist_ok=True)
	return config_fn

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
	register_path_representer(base)
	yaml = get_yaml(base)
	with open(config_fn, 'w') as fp:
		yaml.dump(instance, fp)

def scan_env(app_name, model):
	"""
	Check os.environ for {APP_NAME}_{FIELD} variables matching model columns.
	Returns dict of found values.
	"""
	prefix = app_name.upper()
	result = {}
	for field_name in _get_fields(model):
		env_name = f'{prefix}_{field_name.upper()}'
		value = os.environ.get(env_name)
		if value is not None:
			result[field_name] = value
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
	Extract field values from a model instance as a dict.
	"""
	result = {}
	for field_name in _get_fields(type(instance)):
		if hasattr(instance, field_name):
			result[field_name] = getattr(instance, field_name)
	return result

def _overlay(target, source):
	"""
	Overlay non-None values from source onto target.
	"""
	for k, v in source.items():
		if v is not None:
			target[k] = v
