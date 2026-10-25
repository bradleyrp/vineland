# Truss MWEs

Minimum working examples for applying `vineland.truss` to a new project. Each file is self-contained and runnable in two modes: demo (prints to stdout) and sandbox (generates an editor-ready directory with LSP support).

## Editor sandbox

Generate a sandbox and open in your editor:

``` bash
# generate
python -m vineland.truss.examples.mwe_schema_yaml --sandbox /tmp/demo

# open in neovim with LSP
nvim -u /tmp/demo/nvim-lsp.lua /tmp/demo/data.yaml
# or the same through vv, which finds nvim-lsp.lua from the file
vv truss nvim /tmp/demo/data.yaml

# or open in sublime text
make -C /tmp/demo subl

# or open in helix
make -C /tmp/demo hx
```

Edit `data.yaml` in the editor. The LSP provides:
- Diagnostics for missing required keys, invalid keys, and unrecognized tags
- Database constraint validation (unique, not-null, foreign key)
- Tag completions when you type `- !`
- Value completions for join table references
- Go-to-definition from YAML keys to the Python schema source

You can also validate from the command line:

``` bash
vv truss lsp validate -t /tmp/demo/schema.py -f /tmp/demo/data.yaml
```

## Examples

| File | Sandbox | What it covers |
|---|---|---|
| `mwe_schema_yaml.py` | 1-M relationships | Define schema, load and dump YAML with custom tags |
| `mwe_validation.py` | Valid + invalid data | Supervised loading: missing keys, extra keys, error messages |
| `mwe_many_to_many.py` | M-N join tables | Many-to-many with string references |
| `mwe_trussdb.py` | Upsert/query | TrussDB context manager for database operations |
| `mwe_hooks.py` | Line-oriented data | Semantic hooks: diagnostics, hover, code actions |
| `mwe_jsonschema.py` | Fleet inventory | JSON Schema generation for LSP-yaml |
| `mwe_preprocessing.py` | RefList cross-refs | Cross-referencing objects by key field |
| `mwe_settings.py` | Settings document | Layered settings: defaults, a project-local `.demo/settings.yaml`, `DEMO_*` environment variables, command line values |

`vv truss lsp demo -p <dir>` combines the DSL test schema, `mwe_hooks.py`, and `mwe_settings.py` in one project with a local registry; see the LSP sandbox section of `vineland/truss/README.md`.

## Demo mode

Run without `--sandbox` to see the Python API in action:

``` bash
python -m vineland.truss.examples.mwe_schema_yaml
```

## Recipe: new truss project

1. Pick the MWE closest to your use case
2. Generate a sandbox: `python -m vineland.truss.examples.mwe_schema_yaml --sandbox ~/my-project`
3. Edit `schema.py` to define your tables
4. Edit `data.yaml` to enter your data
5. Regenerate editor configs after schema changes: `vv truss lsp sandbox -p ~/my-project`
