# vineland contracts

Rules that code using `vineland.truss` must follow, and behaviors the package promises. Each item names where the behavior lives so it can be checked against the source.

## Two entry points, one engine

`class Base(TrussBase)` and `schema = Schema(); @schema.table; Base = schema.base()` build the same thing: a `Schema` object that generates SQLAlchemy models from annotated classes. Use `TrussBase` for plain table schemas. Use `Schema` directly when the schema needs `table_order`, custom tags, or semantic hooks, or when the tables must be registered from more than one module in a controlled order. `schema_for(base)` returns the `Schema` behind either form. (`schema.py: Schema, _TrussBaseMeta, schema_for`)

## Finalization

A base is finalized the first time any of these happens: an attribute is read on the base such as `Base.__tables__`, a table class is instantiated, a YAML document with one of its tags is loaded, `get_yaml(Base)` is called, or `schema.base()` is called. Finalization generates the models and registers the YAML tags.

- Every table must be defined before finalization. Defining a table afterward raises `RuntimeError` at the `class` statement. Import all modules that define tables before touching the base. (`schema.py: _TrussBaseMeta.__init__, Schema.table`)
- `schema.base()` returns the same base on every call. (`schema.py: Schema.base`)
- After finalization the class name in the defining module is rebound to the generated model, so `Author` in that module is the model. A reference imported into another module before finalization still points at the blueprint. Import the model after finalization, or read it from `Base.__tables__['author']`. (`schema.py: Schema.base`, phase 5)
- `make_truss_document(Base)` may be called once per base. A second call raises. It may be called after rows of the base have been instantiated or loaded, since the document link is added to already configured mappers. (`truss.py: make_truss_document`)
- `register_tag` may be called before or after finalization; a constructor given after finalization is installed immediately. (`schema.py: Schema.register_tag`)

## Column semantics

| Annotation | Column | Value in memory | Notes |
|---|---|---|---|
| `str` | `String` | str | `MaxLen(n)` gives `String(n)` |
| `int`, `float`, `bool` | `Integer`, `Float`, `Boolean` | as annotated | |
| `dt.datetime` | `DateTime(timezone=True)` | datetime or str | strings are coerced to datetime at the database boundary only |
| `dt.date` | `Date` | date or str | same |
| `list[str]` | `String` | JSON string | assigning a list stores `json.dumps(list)`; reading gives the JSON string, decode with `json.loads`; a YAML dump writes a sequence |
| `pathlib.Path` and subclasses | `String` | whatever was assigned | a value loaded from YAML is a str |
| anything else | | | `TypeError` at finalization naming the field |

- A field with `= None` or a `X | None` annotation is nullable. A field without a default is `NOT NULL` and is a required key in YAML. (`schema.py: Schema.base`, phase 5; `truss.py: get_required_columns`)
- An optional datetime or date stores NULL when not provided. `Annotated[dt.datetime | None, Now]` stores the insertion time as an aware UTC datetime. (`schema.py: Now`)
- Markers are read through `Annotated[...]` on either side of `| None`, so `Annotated[str, MaxLen(5)] | None` and `Annotated[str | None, MaxLen(5)]` are equivalent. (`schema.py: _resolve_annotation`)
- A YAML dump writes a `list[str]` column as a sequence, and loading a sequence or the JSON string an older version dumped gives the same value. A stored string that does not decode to a JSON list is written as that string. `to_dict` keeps the JSON string. (`truss.py: _decode_list_columns`; `test_dsl_contracts.py: test_list_column_*`)
- `Unique` adds a unique constraint and makes the column the natural key used by join table references and `TrussDB.upsert`. The first `Unique` column wins; `_natural_key = 'field'` on the class overrides. (`truss.py: get_natural_key`)

## Relationships

- `child: list["Child"]` on the parent with `parent: "Parent" = None` on the child is one-to-many. The child side may also be written `Optional["Parent"]` or `"Parent | None"`. The foreign key column `parent_id` is generated. The child row nests under the parent in YAML.
- `list["Other"]` on both sides is many-to-many. A join table named from the two table names in alphabetical order is generated, and its rows appear at the document root with string references by natural key. (`schema.py: Schema.base`, phases 3 and 4)
- `list["Child"]` with no back-reference on the child is one-to-many with an automatic foreign key named after the parent class. (`schema.py: Schema.base`, auto_fk)
- List relationships are optional at construction: `Parent(name='x')` is valid without `child=[]`. Type checkers treat the field as required because the DSL uses `dataclass_transform`; suppress with `# pyright: ignore[reportCallIssue]` at the call or pass an empty list.
- YAML tags are the snake case of the class name with acronyms kept together (`HTTPServer` tags as `!http_server`), or `__tablename__` when set. (`schema.py: _snake_case`)

## Documents and validation

- `truss_loads(text, Base)` and `truss_load(filename, Base)` return the loaded root object or raise `ValueError` whose message lists every missing key, invalid key, unrecognized tag, and construction error. An ancestor that failed only because a nested row failed is left out of the message, as it is from the server's diagnostics. Set `VINELAND_DEBUG=1` to re-raise the original exception instead. (`schema.py: truss_loads, _raise_validation_errors`; `validate.py: reportable_errors`)
- A loaded object that failed to construct is a `YAMLAlchemyPlaceHolder`, a dict subclass. `load_error(obj)` returns the reason. (`truss.py: YAMLAlchemy.from_yaml`; `schema.py: load_error`)
- `validate_document(text, base, known_tags=known_tags_for(base))` is the shared pipeline used by `truss_loads`, `vv truss lsp validate`, and the server. (`validate.py`)
- Dumping a loaded document with `get_yaml(Base)` writes every table in the document order and its nested rows, and loading the output gives the same rows. A join table row is written with a natural key under the name of each linked table. The key is the name the row was loaded with until `resolve_join_refs` resolves it, then the current natural key of the linked row when the row is in a session, or the loaded name outside one. A reference that did not resolve keeps its loaded name. A foreign key with no name to write, such as one set outside a session, is written as its id. `to_dict` keeps the foreign key columns. (`truss.py: make_truss_document, SerializerSpecial, _join_row_references`; `test_dsl_contracts.py: test_document_dump_*, test_join_row_dump_*`)
- `TrussDB(Base, db_path=path)` opens a file-backed SQLite database, creating missing tables and never altering existing ones; without `db_path` it is in memory. Inside the context, `db.session` is the SQLAlchemy session and `db.add_all(objects)` inserts and commits. (`db.py: TrussDB`)
- `alchemy_session(Base)` gives an in-memory SQLite session with foreign keys enforced. SQLAlchemy errors inside it are re-raised as `Exception(str(e))` unless `VINELAND_DEBUG` is set. (`truss.py: alchemy_session`)

- `use_yaml_folded_wrap(yaml, width=80)` is opt-in per YAML instance. After it, a dumped string that would put its line past `width` columns is written below its key as a folded block scalar (`>-`) wrapped at the last foldable space within `width`, or as a literal block scalar (`|`) when it holds line breaks. Strings with leading or trailing spaces, tabs, or only whitespace keep the default style. Loading the output gives the same values. (`truss.py: FoldingEmitter, use_yaml_folded_wrap`; `test_dsl_contracts.py: test_folded_wrap_*`)

## Semantic hooks

A `Schema` with `register_tag('!name', 'mapping')` and a `raw_parser` extends the language server for documents whose first non-comment line carries that tag. Hook return shapes:

- `raw_parser(line) -> dict | None`
- `data_provider(name)` decorates `f() -> data`, called once at server start; a failure is logged and the provider is absent
- `diagnostic_hook(parsed, providers) -> [{'message': str, 'severity': 'error'|'warning'|'info'|'hint'}]`
- `document_diagnostic_hook(all_parsed, providers) -> [{'message', 'severity', 'line': int}]` where `all_parsed` is `[(line_index, parsed), ...]`
- `hover_hook(parsed, providers) -> str | None` (Markdown)
- `code_action_hook(line_index, lines, providers) -> [{'title': str, 'edits': [{'start_line', 'end_line', 'text'}]}]`

The server reads hooks through `schema.hooks()` and `schema.data_providers`. (`schema.py: Schema.hooks`; `lsp.py: LSPState._hooked_schemas, _run_diagnostic_hook, hover_bare, code_action_bare`)

## Settings

- `resolve_settings(app, Base, Model, defaults=, cli=)` merges, from low to high precedence: `defaults`, `settings.yaml`, environment variables `APP_FIELD`, `cli`. Environment strings are converted to the column type; a value that does not convert raises `ValueError` naming the variable. Nested rows in `settings.yaml`, from a `list["Child"]` field, are kept under the relationship name and replace the rows of a lower layer as a whole. An empty list does not replace them, and environment variables cannot supply them. (`settings.py: resolve_settings, scan_env, _instance_to_dict`; `test_settings.py: test_nested_rows_*`)
- `get_config_path` and `load_settings` do not create directories. `save_settings` creates the directory. (`settings.py`)
- `config_dir(app, local_root=)` is the one resolver for an application's configuration directory: `<local_root>/.<app>` when that directory exists, otherwise `~/.config/<app>`. `settings.yaml` and every other file an application keeps with its settings, such as instance files or generated editor projects, live under it. (`settings.py: config_dir`; tested in `test_settings.py`)
- A project-local `.<app>/` directory replaces the global directory entirely. Keys are not merged across the two files, so a local `settings.yaml` that omits a key does not inherit it from the global one. (`settings.py: config_dir`; `test_settings.py: test_config_dir_prefers_local_and_replaces_global`)
- `find_app_root(app, start=None)` returns the nearest directory at or above `start`, the working directory by default, that holds a `.<app>/` directory, or `None`. `load_app_settings(app, Base, Model, defaults=, cli=, start=)` resolves the settings for that root with `resolve_settings` and returns `AppSettings(app_name, settings, root, path)`, where `path` is the file `get_config_path` names for the root, existing or not. `AppSettings.resolve_path` resolves a relative path against `root`, or the working directory when `root` is `None`. (`app.py`; `test_app.py`)
- `load_workspace(Base, directory, pattern='*.yaml')` loads the matching files in sorted order and returns a `Workspace` of `(path, document)` pairs; `rows(table)` concatenates a table's top-level rows. `links(table)` returns each row of a join table as a mapping from the linked table to the natural key value the row names, since those references resolve to ids only in a database. A file that fails validation raises `ValueError` prefixed with its path, and a missing directory raises `FileNotFoundError`. It calls `make_truss_document` only when the base has no document table, through `ensure_truss_document`, so it may be called any number of times. (`app.py`; `test_app.py`)

## Registry and editor configuration

- The registry is the index of projects that carry a truss schema: name, directory, schema targets, and editor options per store, and nothing an application knows about itself. It lives at `config_dir('vineland')/settings.yaml`, so a `.vineland/` directory in a project holds a project-local registry that replaces the global one for commands run in that project. Relative store paths in a local registry resolve against the project directory. (`config.py: TrussConfig, TrussStore, TrussSchema, find_config, store_root`)
- `vv truss lsp init -p DIR -n NAME -t TARGET [-t EXTRA ...] [-f GLOB ...] [-e EDITOR ...] [--sublime-update FILE] [--local]` registers a store. `vv truss editor [-p DIR | -n NAME]` writes its editor files into the store directory: `.truss-schema*.json`, a Sublime project or an in-place update of an existing one with comments preserved, `.helix/languages.toml`, `nvim-lsp.lua`, and a `makefile`. The first target is the language server's primary and receives `--no-schema-keys`; the rest are extras. (`editor.py: write_editor_configs`; `config.py: truss_update_sublime_project`; `test_editor.py`)
- Updating a Sublime project, or starting one from a base project, needs the `json5` module from json-five. When that module is missing or was overwritten by the `json5` package, which jupyterlab depends on, the writer raises `ImportError` with the remedy before it writes the Sublime project. (`config.py: _require_json_five`; `test_editor.py: test_json5_conflict_*`)
- A schema whose `files` is an empty list contributes tags but no JSON Schema, for documents whose root the generated schema does not describe. A store with `lsp: false` writes tags and schemas for LSP-yaml but no truss server command, and no Helix or Neovim files. (`editor.py: spec_from_store`)
- In a Sublime project, a `vv` inside the directory of the project file is written as `${project_path}/...`, which Sublime LSP expands when it starts the server, so the project file names no absolute path. A `vv` elsewhere is written absolute. (`editor.py: _sublime_command`)
- `vv truss nvim [FILE ...]` runs `nvim -u` with the nearest `nvim-lsp.lua` at or above the first file, or the working directory without one, and `-n` prints the command. A missing init is a usage error that names `vv truss editor -p DIR` or `vv truss lsp sandbox -p DIR` when a local registry or a `schema.py` lies on the way up, and files under different inits are refused. (`editor.py: find_nvim_init, nvim_command`; `test_editor.py: test_nvim_command_finds_project_init, test_nvim_command_errors`)
- `vv truss rename-app NEW [-p DIR] [--old myapp] [-n]` replaces the old name in its lower case, capitalized, and upper case forms, such as `myapp`, `MyappConfig`, and `MYAPP_`, with the same forms of the new name, where `lab_notes` gives `lab_notes`, `LabNotes`, and `LAB_NOTES`. It edits the contents of the tracked files and the untracked files git does not ignore, or outside git every file except `.venv`, `.git`, and build output, and then moves each path whose name holds the old name. The new name must match `[a-z][a-z0-9_]*` and not be a keyword, `vineland`, or `tests`, and an existing target path is refused before anything changes. `-n` lists the changes without making them. Unless `--no-link` is given it then links the project as `vv truss link-vineland` does. (`scaffold.py: rename_app`; `test_scaffold.py`)
- `vv truss link-vineland [-p DIR] [--vineland CHECKOUT] [--absolute] [-n]` writes one path to a vineland checkout into the three `pyproject.toml` lines that name it: the `[tool.uv.sources]` editable source, pyright `extraPaths`, and mypy `mypy_path`. The checkout is the one the running `vv` was installed from unless `--vineland` names another, and the path is relative to the project unless `--absolute` is given. Each line must occur exactly once or nothing is written. uv does not expand `~` or environment variables in a source path, as checked with uv 0.11.31, so the path is written out. (`scaffold.py: link_vineland`; `test_scaffold.py: test_link_vineland_writes_three_paths`)
- The generated makefile names the project files after the store, so `make subl` opens `NAME.sublime-project` whatever the directory is called. Its `nvim` target runs `nvim -u nvim-lsp.lua` and its `vv-nvim` target runs `vv truss nvim` with the `vv` that wrote it, both on the same document. (`editor.py: _write_makefile`; `test_editor.py: test_demo_project`)
- `vv truss lsp init`, `vv truss editor`, and `vv truss lsp sandbox` run from a `vineland[truss]` install; the language server commands need the `lsp` extra and import it when they run. (`truss/cli.py`; `target.py`)

## Preprocessing

- `resolve_refs(docs, Base)` reads each `RefList(key_field)` column, looks each string up among `docs` by `key_field`, and stores the result on `<field>_refs` as a list of matched objects with unmatched strings left in place. The column keeps its JSON string. (`preprocess.py: resolve_refs`)
- `expand_plain_lists(data, Base, expansions={'tags': ('tag', 'value')})` replaces a raw list with a list of table objects. (`preprocess.py: expand_plain_lists`)
- `resolve_join_refs(session, Base)` turns string references in join table rows into foreign key ids once the parent rows are in the session. (`preprocess.py: resolve_join_refs`)

## Language server

- Start with `vv truss lsp start -t <schema.py or package.module.Base> [-e extra ...]`. The target is a path or an import string of the form `package.module.Base`; anything else raises. `--no-schema-keys` leaves missing-key and invalid-key reporting to LSP-yaml.
- Validate one file with `vv truss lsp validate -t ... -f data.yaml`. The `start` command has no file mode.
- `lspcheck.FEATURES` names the features a reference project demonstrates. `run_feature_checks(spec, root)` builds a server from the specification's targets, applies each check's edit to the text of its file without writing it, sends the request the feature needs, and returns `(ok, detail)` per feature. A feature without a check, a check outside `FEATURES`, and a diagnostic check whose message is present before its edit each fail. A specification may carry `skip`, a mapping from a feature to the reason the project has no use for it, such as `reference_diagnostic` and `value_completion` in a schema without join tables. A skipped feature holds with the reason as its detail, and a skip without a reason, beside a check, or for a name outside `FEATURES` fails. The demo and `ref/scaffold` skip nothing and are both checked against the list. (`lspcheck.py`; `lsp.py: DEMO_FEATURE_SPEC`; `test_editor.py: test_demo_exercises_every_feature`; `test_scaffold.py`)
- Unrecognized-tag validation spans the primary and every extra schema. Missing-key and invalid-key checks apply to the primary schema, and to a document whose first non-comment line carries a table tag of an extra schema, such as a settings file holding one tagged row, which is validated against that schema. The keys of such a document are reported even with `--no-schema-keys`, since no generated JSON Schema describes a tagged root. Database checks apply to the primary schema only. (`lsp.py: LSPState.extra_base_for`)
- The raw tree used for completions and go-to-definition is kept per document uri. (`lsp.py: PullDiagnosticServer.data_raw_for`)
- The sandbox generator writes `.truss-schema.json`; the server warns at the top of a document when that file is stale. Regenerate with `vv truss lsp sandbox -p <dir>`.

## Logging and process state

- No vineland module configures logging at import. `vineland` attaches a `NullHandler`; the `vv` entry point calls `logging.basicConfig()`. Programs that import vineland configure their own logging.
- `import vineland` does not import SQLAlchemy, pygls, or oslo.concurrency; those load on first use of a truss or datastore name.
- Warnings are not filtered globally. The server suppresses ruamel's reused-anchor warning only while loading editor buffers.

## Exceptions

Public functions raise: `RuntimeError` for finalization order errors, `TypeError` for unmapped annotation types and for `schema_for` on a base without a schema, `ValueError` from `truss_loads`, `truss_load`, and environment coercion, `ImportError` or `ValueError` from `get_truss_target`, `AssertionError` from a second `make_truss_document`. `TrussDB.upsert` and `alchemy_session` raise plain `Exception` with the database message; typed errors there are future work.
