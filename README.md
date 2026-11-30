# Vineland

Vineland is a small toolkit for research software. Its main feature is `vineland.truss`, a schema DSL that turns annotated Python classes into SQLAlchemy models, reads and writes them as tagged YAML, validates documents, and serves a language server so the YAML can be edited with diagnostics and completions. Vineland also includes some helpers for interactive debugging, shell calls, and file locking.

Documentation locations:

- `README.md` maps the features and locations in the code
- [`docs/contracts.md`](docs/contracts.md) explains the rules for consumers that use Vineland
- [`vineland/truss/README.md`](vineland/truss/README.md) explains the `vineland.truss` concept and language server
- [`vineland/truss/examples/README.md`](vineland/truss/examples/README.md) provides runnable minimum working examples

## Layout

| Path | Owns | Depends on |
|---|---|---|
| `vineland/__init__.py` | the public names, truss and datastore load lazily on first use | |
| `vineland/interact.py` | `interact`, `debugger_click`: re-executable scripts and post-mortem debugging for the CLI | |
| `vineland/utils.py` | `delve`, `catalog`, `classprop`, `import_remote`, `yaml_str`, small helpers | `ruamel.yaml` |
| `vineland/system.py` | `basher`: run a shell command with the environment passed through | `psutil` |
| `vineland/datastore.py` | `DataStore` locked file open, `NamedTemporaryFile` | `oslo.concurrency` (extra `truss`) |
| `vineland/cli.py`, `vineland/__main__.py` | the `vv` command group | `click` |
| `vineland/truss/schema.py` | the DSL: `TrussBase`, `Schema`, `schema_for`, markers, `truss_load`, `truss_loads`, `load_error` | `truss.truss`, `truss.validate` |
| `vineland/truss/truss.py` | the YAML and SQLAlchemy bridge: `YAMLAlchemy`, `TrussBaseRaw`, `truss_base`, `make_truss_document`, `get_yaml`, `make_isolated_yaml`, `use_yaml_folded_wrap`, `alchemy_session` | `sqlalchemy`, `sqlalchemy-serializer`, `ruamel.yaml` |
| `vineland/truss/validate.py` | document validation shared by `truss_load`, the CLI, and the server: `validate_document`, `collect_errors`, `known_tags_for`, error classes | |
| `vineland/truss/settings.py` | layered settings (`resolve_settings`, `load_settings`, `save_settings`), `load_context`, editor config templates | |
| `vineland/truss/app.py` | application helpers over the settings and documents: `find_app_root`, `load_app_settings`, `AppSettings`, `load_workspace`, `Workspace`, `ensure_truss_document` | |
| `vineland/truss/config.py` | the store registry at `config_dir('vineland')`, global or project-local: `TrussConfig`, `TrussStore`, `TrussSchema`, `truss_finder`, `truss_store_init`, `truss_update_sublime_project` | `json-five` |
| `vineland/truss/editor.py` | `write_editor_configs`, `spec_from_store`: JSON Schemas and Sublime, Helix, and Neovim files for a store | |
| `vineland/truss/target.py` | `get_truss_target`: load a base from a schema.py path or an import string without importing `pygls` | |
| `vineland/truss/preprocess.py` | `resolve_refs`, `expand_plain_lists`, `resolve_join_refs` for raw documents | |
| `vineland/truss/jsonschema.py` | `generate_json_schema` for LSP-yaml | |
| `vineland/truss/db.py` | `TrussDB` upsert and query wrapper | |
| `vineland/truss/lsp.py` | the language server, `vv truss lsp start`, `validate`, and `demo`, `make_sandbox` | `pygls` (extra `lsp`) |
| `vineland/truss/lspcheck.py` | `FEATURES` and `run_feature_checks`: checks that a project demonstrates every language server feature, used for the demo and `ref/scaffold` | `pygls` (extra `lsp`) |
| `vineland/truss/scaffold.py` | `rename_app`, `link_vineland`: rename a project cloned from `ref/scaffold` and point it at a vineland checkout, behind `vv truss rename-app` and `vv truss link-vineland` | |
| `vineland/truss/cli.py` | `vv truss` command group | |
| `vineland/truss/examples/` | runnable MWEs, each also generates an editor sandbox | |
| `vineland/truss/tests/`, `vineland/tests/` | the test suite | `pytest` (extra `test`) |

## Public API

Everything below is importable from `vineland`. Deep imports from `vineland.truss.schema`, `vineland.truss.truss`, `vineland.truss.settings`, and the other modules in the table are also supported for the names those modules define without a leading underscore. Names with a leading underscore are internal and may change without notice.

- Schema definition: `TrussBase`, `Schema`, `schema_for`, `Unique`, `MaxLen`, `RefList`, `Desc`, `Now`, `Annotated`, `validates`
- Documents: `make_truss_document`, `truss_load`, `truss_loads`, `load_error`, `inspect_models`, `truss_yaml` (alias of `get_yaml`), `make_isolated_yaml`, `use_yaml_folded_wrap`, `YAMLAlchemy`, `truss_base`
- Settings: `resolve_settings`, `load_settings`, `save_settings`, `config_dir`, `get_config_path`, `list_env`, `register_path_representer`, `load_context`, `get_load_context`, `read_config`, `write_config`
- Applications: `find_app_root`, `load_app_settings`, `AppSettings`, `load_workspace`, `Workspace`, `ensure_truss_document`
- Helpers: `interact`, `debugger_click`, `basher`, `delve`, `delvetry`, `delveset`, `catalog`, `classprop`, `import_remote`, `yaml_str`, `datastore`, `NamedTemporaryFile`

The `Schema` object reached through `schema_for(base)` exposes `hooks()`, `hook(name)`, `data_providers`, `blueprints`, `custom_tags`, `tags`, `yaml_custom_tags`, `finalized`, and `register_tag`. The language server reads hooks only through these.

## Installation

The core dependencies cover the helpers. The data layer, the language server, and the tests are extras:

``` bash
pip install "vineland[truss]"       # schema DSL, YAML, settings, TrussDB
pip install "vineland[lsp]"         # adds the language server (includes truss)
pip install "vineland[test]"        # adds pytest (includes lsp)
make install                        # local venv with truss, lsp, and test
make develop                        # adds the linters and type checkers
```

`make install` installs into `./.venv` even when another environment is active, because the makefile passes `--python .venv/bin/python` to uv, which otherwise prefers `VIRTUAL_ENV`.

vineland cannot share an environment with jupyterlab. The `truss` extra depends on json-five and jupyterlab depends on json5, and both packages install a module named `json5`, so the later install overwrites files of the earlier one. Install only `ipykernel` beside vineland, register the kernel, and run jupyterlab from its own environment, for example with `uvx`. To repair an environment that has both, uninstall json5 and reinstall json-five.

Python 3.14 or later is required. The DSL reads class annotations at finalization through the deferred evaluation of PEP 649. Relationship targets are written as quoted class names such as `list["Article"]`.

## Using vineland from another project

Projects developed alongside vineland link the working tree as an editable install through `[tool.uv.sources]`, and declare a version floor so an old checkout fails at install time rather than at runtime:

``` toml
[project]
dependencies = ["vineland[truss]>=0.2"]

[tool.uv.sources]
vineland = { path = "/absolute/path/to/vineland", editable = true }
```

Releases are git tags of the form `v0.2.0` and `setuptools_scm` derives `vineland.__version__` from the nearest tag, so the version reported by an editable install reflects the checked-out commit. A project that should not follow the working tree can pin a tag instead: `vineland[truss] @ git+https://github.com/bradleyrp/vineland.git@v0.2.0`.

The `ref/scaffold` branch is a starting project for an application that keeps its settings in `.myapp/settings.yaml` and its data in `data/`, both described by truss schemas, with a local registry and editor files. Clone it anywhere with `git clone --single-branch --branch ref/scaffold git@github.com:bradleyrp/vineland-develop.git DIR`, then rename the placeholder `myapp` and link the project to the vineland checkout that runs the command with `~/worker/vineland/.venv/bin/vv truss rename-app NEWNAME -p DIR`, and run `make install` in `DIR`. The install needs uv on the PATH, since vineland is not published on the package index and only uv reads the `[tool.uv.sources]` table that points at the checkout. Do not `git pull origin ref/scaffold` inside a vineland clone, which merges the application into the package. The "Quick start" section of the scaffold README lists the whole sequence; its `README.md` lists the names to change and walks through installing, configuring, and opening the editors. `git show ref/scaffold:README.md` prints the walkthrough from a vineland checkout.

## Commands

``` bash
# run the truss tests from any directory
vv truss test
vv truss lsp validate -t schema.py -f data.yaml
vv truss lsp start -t package.models.Base -e package.extra.Base
# demo project: three schemas, a settings file, and editor files
vv truss lsp demo -p <dir>
# regenerate editor configs for a schema.py sandbox
vv truss lsp sandbox -p <dir>
# open a document in neovim with the nvim-lsp.lua of its project
vv truss nvim <file.yaml>
# rename a project cloned from ref/scaffold and link it to this vineland, -n to list the changes first
vv truss rename-app <name> -p <dir>
# point a scaffold project at a vineland checkout after either one moves
vv truss link-vineland -p <dir>
# register a store in <dir>/.vineland/settings.yaml
vv truss lsp init -p <dir> -t package.models.Base --local
# write JSON Schemas and editor configs for a registered store
vv truss editor -p <dir>
# re-executable interactive session
vv interact script.py
# the whole suite via pytest
make test
# flake8, vulture, pylint, ruff
make lint
```

## Style

Code and comment conventions: tabs, lowercase comments, no one-line docstrings, 80 columns.
