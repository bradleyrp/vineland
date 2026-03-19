#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
import logging
import contextvars
from pathlib import Path, PurePath
from vineland.truss.truss import get_yaml

# truss configuration for sublime project to implement LSP
subl_conf_def = {
	'folders': [{'path': '.'}],
	'settings': {'LSP': {'LSP-yaml': {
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
args = ["truss", "lsp", "start", "-t", "{schema_rel}"]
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
"""

# FEATURE layered config system

_load_context = contextvars.ContextVar('truss_load_context')  # type: ignore[var-annotated]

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
	Retrieve the current load context. Raises RuntimeError if
	called outside a load_context() block.
	"""
	try:
		return _load_context.get()
	except LookupError:
		raise RuntimeError(
			"No load context. Wrap truss_loads() in a "
			"load_context(config) block.")

logger = logging.getLogger(__name__)

def _ensure_path_representer(base=None):
	"""
	Register a YAML representer for Path objects (once).
	"""
	yaml = get_yaml(base)
	if getattr(yaml, '_path_representer_registered', False):
		return
	def _represent_path(representer, data):
		return representer.represent_scalar(
			'tag:yaml.org,2002:str', str(data))
	yaml.representer.add_multi_representer(PurePath, _represent_path)
	yaml._path_representer_registered = True  # pyright: ignore[reportAttributeAccessIssue]

def get_config_path(app_name):
	"""
	Return ~/.config/{app_name}/settings.yaml, mkdir if needed.
	"""
	config_dn = Path.home() / ".config" / app_name
	config_fn = config_dn / "settings.yaml"
	if not config_dn.is_dir():
		config_dn.mkdir(parents=True, exist_ok=True)
	return config_fn

def load_settings(app_name, base):
	"""
	Read existing settings.yaml. Returns None if missing.
	"""
	config_fn = get_config_path(app_name)
	if not config_fn.exists():
		return None
	# trigger finalization so YAML tags are registered
	if hasattr(base, '_finalize'):
		base._finalize()
	yaml = get_yaml(base)
	with open(config_fn) as fp:
		return yaml.load(fp.read())

def save_settings(app_name, base, instance):
	"""
	Write a config model instance to settings.yaml.
	"""
	config_fn = get_config_path(app_name)
	# trigger finalization so YAML tags are registered
	if hasattr(base, '_finalize'):
		base._finalize()
	_ensure_path_representer(base)
	yaml = get_yaml(base)
	with open(config_fn, 'w') as fp:
		yaml.dump(instance, fp)

def scan_env(app_name, model):
	"""
	Check os.environ for {APP_NAME}_{FIELD} variables matching
	model columns. Returns dict of found values.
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
	Return list of (env_var_name, field_name, current_value_or_None)
	for all recognized env vars. Used by debug commands.
	"""
	prefix = app_name.upper()
	result = []
	for field_name in _get_fields(model):
		env_name = f'{prefix}_{field_name.upper()}'
		value = os.environ.get(env_name)
		result.append((env_name, field_name, value))
	return result

def resolve_settings(app_name, base, model, *, defaults=None, cli=None):
	"""
	Resolve a config model from layered sources.

	Precedence (low -> high):
	  defaults -> settings.yaml -> env vars -> cli args

	Parameters
	----------
	app_name : str
	    Determines config path (~/.config/{app_name}/settings.yaml)
	    and env var prefix ({APP_NAME_UPPER}_{FIELD_UPPER}).
	base : TrussBase subclass
	    Ensures YAML tags are registered.
	model : class
	    Config model class to instantiate.
	defaults : dict, optional
	    Hardcoded fallback values.
	cli : dict, optional
	    CLI arg values (None entries are skipped).

	Returns
	-------
	Instance of `model` with merged values.
	"""
	merged = dict(defaults or {})
	# layer 2: settings.yaml
	existing = load_settings(app_name, base)
	if existing is not None:
		file_data = _instance_to_dict(existing)
		if not file_data:
			config_fn = get_config_path(app_name)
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
	Get field names from a model's columns (excluding id and type).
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
