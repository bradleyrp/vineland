# Truss

This module creates a mediated YAML interface to a database.

The `vineland.truss` (truss) module provides a simple method for using a domain-specific language (DSL) to create schema for storing data backed by a SQLAlchemy database that can be written to a YAML file with custom tags and validated with simple rules either independently or inside of a language server protocol (LSP) extension to an editor. The LSP features make it easier to work with structured data in the YAML document, thereby making it a simple client for working with a database.

**Attribution.** This code was conceived, prototyped, and refined without AI assistance. Bugfixes and testing on the DSL features were assisted by Claude Code Opus 4.6 particularly when interfacing with SQLAlchemy. In many cases, Opus 4.6 scaffolded new features by poaching existing contributions by the author. For example, `lsp.py` was the foundation for `validate.py`, which centralized these preexisting features to avoid redundancy. The author leveraged Opus 4.6 for assistance with tests and questions about extending SQLAlchemy functionality. There are various attribution tags in portions that had significant AI assistance or no independent scaffolding by the author.

## Tests

- Run the whole suite with `make test` or `pytest vineland` from the repository, or the truss tests alone with `vv truss test` from any directory.
- The [LSP sandbox](#lsp-sandbox) instructions provide a self-contained test of the LSP features and the layered settings which can be reviewed with `vv truss lsp demo`.
- `vineland.truss.lspcheck.FEATURES` lists the language server features a reference project must demonstrate. `test_editor.py: test_demo_exercises_every_feature` checks the demo against it with `DEMO_FEATURE_SPEC` in `lsp.py`, and `test_scaffold.py` clones the `ref/scaffold` branch next to a link to this checkout and runs its `make test`, whose `myapp/tests/test_editor.py` checks the scaffold against the same list. Adding a feature to the list fails both until each demonstrates it. Another project may skip a feature it has no use for by giving a reason under `skip` in its specification. The clone test needs git, make, and uv, and the dependencies in the uv cache or from the network; it is skipped without them, without a local `ref/scaffold` branch, or with `VINELAND_SKIP_SCAFFOLD` set, and `VINELAND_SCAFFOLD_REPO` names another repository to clone from.
- The rules the package promises are collected in `docs/contracts.md` at the repository root.

### Use cases

This code was designed for a general purpose but it sits upstream of a few ongoing projects that feed back features, design constraints, and naturalistic testing: a personal tracking CLI with semantic hooks, a task tracker using `RefList` cross-references, a transcript pipeline with several bases, and the `benchtest` program that captures minimum working examples (MWEs) for regression testing on an HPC cluster.

## Concept

The purpose of `vineland.truss` is to provide an elegant, human-readable serialization for a database that can be mediated by language server protocol and explained by a simple schema while also leveraging database features so it can connect to a front end, validate the data in sophisticated ways, and possibly even serve as a ground-truth database history for small databases tracked via git for configurations and metadata.

The `vineland.truss` features are focused on a *document*, a representation of a database written to YAML with custom tags. The document is a mapping with named lists acting as tables that contain objects that correspond to rows. For many-to-one relationships, the rows are nested since they do not need to be duplicated. The many-to-many relationships must be written as separate tables, also appearing as named lists in the root level of the document.

## Features

Beyond the document workflow, two features connect a schema to the environment it runs in:

1. **Configuration.** A code that uses `vineland.truss` can store its settings in `~/.config/<app_name>/settings.yaml` as a tagged object and resolve them in layers with `resolve_settings`, from defaults through the file, environment variables, and command line arguments. See the settings section of `docs/contracts.md`.
2. **Editor hooks.** The end-user, a developer or researcher using the schema for metadata or configuration management, connects the schema with a YAML document in an editor. The language server validates the document against the schema and offers completions, and semantic hooks extend it to line-oriented content.

## Defining a schema

The schema is defined by subclassing `TrussBase` and then subclassing from that base. The DSL infers SQLAlchemy columns, foreign keys, relationships, and join tables from type annotations. Multiple independent schemas can coexist in the same module by creating separate `TrussBase` subclasses, each with its own isolated YAML instance and model registry.

The same engine is available explicitly: create a `Schema()`, decorate table classes with `@schema.table`, and call `schema.base()` to obtain the base. This form takes a `table_order` argument and is where custom tags and semantic hooks are registered. `schema_for(base)` returns the `Schema` behind a base built either way.

We also retain the so-called raw or direct version of our schema in a separate test (see tests at `vineland.truss.tests.schema`) to demonstrate that it is possible to define your model directly using SQLAlchemy instead. This second form also indirectly demonstrates the benefits of the DSL, and is retained for testing purposes, by showing the reader the requirement to manually define relationships between the objects and also filter some of the explicit, cascading foreign keys in order to write them directly in SQLAlchemy and later read them from a more concise YAML document.

``` python
from vineland.truss.schema import TrussBase, Unique, MaxLen
from typing import Annotated
import datetime as dt

class Base(TrussBase):
    _table_order = ['author', 'tag', 'article_tag']

class Author(Base):
    name: Annotated[str, Unique, MaxLen(120)]
    article: list["Article"]

class Article(Base):
    title: Annotated[str, MaxLen(200)]
    body: str
    created_at: dt.datetime = None
    author: "Author" = None
    media_file: list["MediaFile"]
    comment: list["Comment"]
    tag: list["Tag"]

class Tag(Base):
    name: Annotated[str, Unique, MaxLen(80)]
    article: list["Article"]

class MediaFile(Base):
    filename: Annotated[str, MaxLen(200)]
    mime_type: Annotated[str, MaxLen(50)] = None
    uploaded_at: dt.datetime = None
    article: "Article" = None

class Comment(Base):
    content: Annotated[str, MaxLen(500)]
    created_at: dt.datetime = None
    article: "Article" = None
```

### Finalization

The DSL uses lazy finalization: it collects blueprint classes but does not generate the real SQLAlchemy models until finalization occurs. Finalization happens automatically on first attribute access, e.g. accessing `Base.__tables__`, via the metaclass `__getattr__`, on first instantiation of a table class, or on the first YAML load of a tagged object.

Every table must be defined before finalization. Defining a table class after the base is finalized raises `RuntimeError` at the class statement, so a schema split across modules must import all of them before the base is used. Finalization also rebinds each blueprint name in its defining module to the generated model; a name imported elsewhere before finalization still refers to the blueprint, so import models after finalization or read them from `Base.__tables__`.

Finalization registers YAML tag constructors and representers on the per-schema YAML instance so that tags like `!author` and `!article` are recognized during loading and dumping. Before finalization, the YAML instance exists but has no tags registered, so any load or dump would silently fail to handle custom tags.

The `get_yaml` function auto-finalizes when given a `TrussBase` subclass, so calling `get_yaml(Base)` is always safe regardless of whether finalization has already occurred. Code that accesses `base.__tables__` or other schema attributes directly, without going through `get_yaml`, should trigger finalization first. But this happens automatically through the metaclass.

### YAML instance isolation

Each truss base owns an isolated YAML instance with its own constructor and representer registries. This isolation is necessary because ruamel.yaml shares these registries at the class level. Without isolation, two schemas that both define a `!item` tag would collide.

The `get_yaml` function is the standard way to retrieve the YAML instance for a base:

``` python
from vineland.truss.truss import get_yaml

# per-schema instance with custom tags registered
yaml = get_yaml(Base)
data = yaml.load(text)

# default instance for plain YAML with no custom tags
yaml_plain = get_yaml()
```

When `base` is provided, `get_yaml` returns the per-schema instance and raises `ValueError` if the base lacks a `_yaml` attribute (i.e. it was not created by `@truss_base` or `TrussBase`). When called without a base, it returns a default YAML instance suitable for plain YAML that does not use truss tags.

To obtain a fresh instance that is not bound to any schema, use `make_isolated_yaml`. It returns a ruamel instance with private constructor and representer registries, so you can register custom tag constructors or representers on it without polluting other schemas or the shared default instance.

Every schema YAML instance, and every instance from `make_isolated_yaml`, automatically dumps `pathlib.Path` values as plain strings, since schemas commonly hold filesystem paths in configuration. To add that behavior to a YAML instance built by other means, for example the shared default instance, call `register_path_representer(base)`; it is idempotent.

### Wrapping long strings

`use_yaml_folded_wrap(yaml, width=80)` makes a YAML instance write a string below its key when the line holding the key and the string would pass `width` columns. A string without line breaks is written as a folded block scalar with `>-` and wrapped at the last space that keeps each line within `width`, and a string with line breaks is written as a literal block scalar with `|`. A string with leading or trailing spaces, tabs, or only whitespace keeps the style ruamel chooses, since a block scalar cannot hold it unchanged. A word longer than the available width stays on its own line and passes `width`. The loaded values are unchanged. The setting is opt-in and applies to later dumps with that instance, so an application calls it once on `get_yaml(base)` for each base it writes:

``` python
from vineland.truss.truss import get_yaml, use_yaml_folded_wrap
use_yaml_folded_wrap(get_yaml(Base))
```

``` yaml
task:
- !task
  name: export-csv
  instructions: >-
    add a "locality export" command that writes one row per run to a CSV file
```

Files written by hand are not reformatted. The rule applies only when vineland dumps a document, settings, or registry.

When loading may fail, `load_error(obj)` returns a human-readable reason if a loaded object failed to construct, or `None` if it loaded cleanly. This reads the construction report without reaching into private attributes, which is useful for reporting why a document or settings file could not be loaded.

## Field types

### Scalar columns

Bare Python types map to SQLAlchemy column types:

| Annotation          | SQLAlchemy Type            |
|---------------------|----------------------------|
| `str`               | `String`                   |
| `int`               | `Integer`                  |
| `float`             | `Float`                    |
| `bool`              | `Boolean`                  |
| `datetime.datetime` | `DateTime(timezone=True)`  |
| `datetime.date`     | `Date`                     |
| `list[str]`         | `String` (JSON-serialized) |
| `pathlib.Path`      | `String`                   |

Any other annotation raises `TypeError` at finalization naming the field. A `list[str]` field holds the JSON string after assignment, so read it back with `json.loads`. A YAML dump writes it as a sequence. A `Path` field holds whatever was assigned and is a string after a YAML load.

### Column markers

Markers are applied via `typing.Annotated`:

- `Unique` -- adds a unique constraint to the column and makes it the natural key
- `MaxLen(n)` -- sets the column to `String(n)`
- `RefList(key_field)` -- marks a `list[str]` column as containing string references to another table's field, resolved during preprocessing
- `Desc(text)` -- description carried into the generated JSON Schema
- `Now` -- an optional datetime or date column defaults to the insertion time in UTC

Markers are read on either side of an optional union, so `Annotated[str, MaxLen(50)] | None` and `Annotated[str | None, MaxLen(50)]` behave the same.

### Relationships

Relationships are expressed by referencing other class names:

- **Many-to-one**: `"ClassName" = None` -- creates a foreign key column (`classname_id`) on this table pointing to the referenced table; `Optional["ClassName"]` and `"ClassName | None"` are accepted as well
- **One-to-many**: `list["ClassName"]` -- creates a foreign key on the child table pointing back to this table, with cascade delete
- **Many-to-many**: when both sides declare `list["OtherClass"]`, an automatic join table is created with alphabetically sorted name (e.g. `article_tag`). A dump writes the rows of the join table with the natural keys of the rows they link.

### Defaults and nullability

- Fields with `= None` default or a `X | None` annotation are nullable
- Fields without a default are required (`NOT NULL`) and are required keys in YAML
- An optional datetime stores NULL unless marked with `Now`
- List relationships such as `article: list["Article"]` are optional at construction even though a type checker treats them as required

## Custom validators

Methods defined on blueprint classes are preserved on the generated SQLAlchemy model. This includes `@validates` decorators and any other custom methods.

`datetime` and `date` fields are handled by coercing column types (`_CoercingDateTime` and `_CoercingDate`) rather than generated validators. These parse ISO-format strings into datetime and date objects at the database boundary, so a value loaded from YAML as a string, for example a quoted timestamp, is coerced regardless of how it was assigned. Because the coercion lives on the column type it applies to optional fields as well and cannot be bypassed by a code path that sets the attribute directly.

``` python
from sqlalchemy.orm import validates

class Comment(Base):
    content: Annotated[str, MaxLen(500)]
    created_at: dt.datetime = None
    article: "Article" = None

    @validates('content')
    def validate_content(self, key, value):
        if value and len(value) > 500:
            raise ValueError('content exceeds 500 characters')
        return value
```

## Table order

The `_table_order` attribute controls which tables appear as top-level keys in the `!document` root when using `make_truss_document`. Tables not in this list are only reachable as nested children.

``` python
class Base(TrussBase):
    _table_order = ['author', 'tag', 'article_tag']
```

## YAML tags

Each table class registers a YAML tag matching its snake_case table name, or `__tablename__` when set. The tag is used during YAML serialization and deserialization to map nodes to SQLAlchemy model instances. For example, `class MediaFile` becomes a `!media_file` YAML tag and `class HTTPServer` becomes `!http_server`.

YAML field names correspond to the relationship field names declared in the schema class. For example, `comment:` in YAML maps to the `comment` field on `Article`.

### Tag validation across multiple schemas

The language server can load a primary schema plus additional schemas passed as extra targets (`-e`), and a data file is often tagged by one of those extra schemas rather than the primary. Unrecognized-tag validation therefore checks a document against the union of every loaded schema's tags, not just the primary base's tags. The `known_tags_for` helper builds the tag set for a single base, and `LSPState.known_tags` builds the union across all loaded schemas. The validator entry points require this tag set as an explicit argument so that a multi-schema caller cannot accidentally validate against only the primary schema. Note that missing-key, invalid-key, and database validation remain scoped to the owning base, since only that base can construct the tagged objects. As a result, a document rooted at an extra schema's tag receives only tag validation and any diagnostics its schema provides through hooks; missing-key, invalid-key, type, and database-constraint checks apply solely to the primary schema's own documents.

## Preprocessing

The preprocessing step transforms raw (human-authored) YAML into mature truss-compatible documents. In this approach, the processor resolves custom YAML tags and standard YAML features, for example YAML anchors and aliases, before the document is loaded into SQLAlchemy models.

### YAML anchors and aliases

Standard YAML anchors (`&`) and aliases (`*`) are supported and resolved during preprocessing.

### Preprocessing pipeline

The full preprocessing pipeline for a raw YAML document:

1. **Anchor/alias resolution.** Standard YAML aliases (`*name`) are resolved to their anchor values.
2. Option to add custom tags, for example **`!cat` expansion**, which could concatenate sequences into strings *without* writing extra Python code in the schema.
3. **Model tag construction.** Tags like `!author`, `!article`, etc. construct their corresponding SQLAlchemy model instances.
4. **Reference resolution.** `RefList` fields containing string references are resolved via `resolve_refs()`, which stores the matched objects on a `<field>_refs` attribute and leaves the column's JSON string in place.
5. **Plain list expansion.** Simple lists are optionally expanded into dedicated table objects via `expand_plain_lists()`.

## Complete example

### Schema definition

``` python
from vineland.truss.schema import TrussBase, Unique, MaxLen
from typing import Annotated
import datetime as dt

class Base(TrussBase):
    _table_order = ['author', 'tag', 'article_tag']

class Author(Base):
    name: Annotated[str, Unique, MaxLen(120)]
    article: list["Article"]

class Article(Base):
    title: Annotated[str, MaxLen(200)]
    body: str
    created_at: dt.datetime = None
    author: "Author" = None
    media_file: list["MediaFile"]
    comment: list["Comment"]
    tag: list["Tag"]

class Tag(Base):
    name: Annotated[str, Unique, MaxLen(80)]
    article: list["Article"]

class MediaFile(Base):
    filename: Annotated[str, MaxLen(200)]
    mime_type: Annotated[str, MaxLen(50)] = None
    uploaded_at: dt.datetime = None
    article: "Article" = None

class Comment(Base):
    content: Annotated[str, MaxLen(500)]
    created_at: dt.datetime = None
    article: "Article" = None
```

### Example YAML document

``` yaml
!document
author:
- !author
  name: Alice
  article:
  - !article
    title: SQLAlchemy 2.0
    body: An introduction to SQLAlchemy 2.0.
    created_at: '2025-10-30 10:48:56'
    media_file:
    - !media_file
      filename: sqlalchemy.png
      mime_type: image/png
      uploaded_at: '2025-10-30 10:48:56'
    comment:
    - !comment
      content: Great article!
      created_at: '2025-10-30 10:48:56'
- !author
  name: Bob
tag: []
article_tag: []
```

## LSP features

The LSP server provides real-time validation and editing assistance for YAML documents in Sublime Text. Features are implemented in `lsp.py` and `validate.py`.

### Pull diagnostics

The server validates the document on every open and change event via the LSP pull diagnostics protocol. Validation runs in two stages:

1. **Schema validation.** Checks each YAML object for missing required keys and unrecognized extra keys. Unrecognized YAML tags (e.g. a misspelled `!auhtor`) are detected and reported with the list of known tags. Implemented in `validate.py:collect_errors` and `validate.py:collect_tag_errors`.
2. **Database validation.** Loads the document into an in-memory SQLite database and catches constraint violations including `UNIQUE`, `NOT NULL`, and foreign key errors. Errors are refined to the specific nested object and column that caused them. Implemented in `lsp.py:LSPState.update_database` and `lsp.py:refine_db_error`.

### Tag completions

When the user types `- !` on a line, the server offers completion items for all registered table tags. Each completion inserts a full template with all fields for that table type, generated from a YAML dump of an empty model instance. Implemented in `lsp.py:completions_bare`.

### Value completions for join tables

When the cursor is on a field inside a join table row (e.g. `article:` on an `article_tag` entry), the server offers completions drawn from the natural key values of the target table found elsewhere in the document. This avoids typos in string references that would cause foreign key errors. Implemented in `lsp.py:completions_bare`.

### Command-line validation

The same validation pipeline is available without the LSP via `vv truss lsp validate -t schema.py -f data.yaml`. Implemented in `lsp.py:lsp_validate`. The `start` command serves over stdio only.

## LSP sandbox

The truss module includes an LSP server for validating YAML documents in Sublime Text, Helix, and Neovim. The `demo` command creates a self-contained project that exercises the language server and the layered settings together:

``` bash
vv truss lsp demo -p ~/worker/my-demo
```

Without `-p` the project goes to a temporary directory. It contains:

| Path | Content | Features |
|---|---|---|
| `library.py`, `data/library.yaml` | the DSL test schema and its example document, the primary target | key and tag diagnostics, database constraint diagnostics, tag completion with templates, join table value completion, go-to-definition |
| `timesheet.py`, `data/timesheet.yaml` | a copy of `examples/mwe_hooks.py` and its data, an extra target | hook diagnostics, hover, code actions |
| `config.py`, `.demo/settings.yaml` | a copy of `examples/mwe_settings.py` and a settings file for an application named `demo`, an extra target | key and tag diagnostics, tag completion |
| `.vineland/settings.yaml` | a local registry listing the three targets | |
| `demo.sublime-project`, `.helix/languages.toml`, `nvim-lsp.lua`, `makefile`, `.truss-schema.json` | editor files written from the registry | |

To open the primary document in an editor:

``` bash
make -C ~/worker/my-demo subl   # sublime text
make -C ~/worker/my-demo hx     # helix
make -C ~/worker/my-demo nvim     # neovim with nvim -u nvim-lsp.lua
make -C ~/worker/my-demo vv-nvim  # neovim through vv truss nvim
```

In Neovim, `]d` and `[d` move between diagnostics, `\e` shows the full message, `\q` lists all of them, `\a` opens the code actions for the line, `K` shows hover, `gd` jumps to the schema, and typing `- !` on a new line offers tag completions. Any document opens from the project directory with `nvim -u nvim-lsp.lua data/timesheet.yaml`, or from anywhere with `vv truss nvim ~/worker/my-demo/data/timesheet.yaml`, which finds the `nvim-lsp.lua` at or above the file and runs `nvim -u` with it, from any working directory. `vv truss nvim -n FILE` prints the command instead.

A document whose first line carries a table tag of an extra target, as `.demo/settings.yaml` does with `!demo_config`, is validated against that target, so a misspelled settings key is reported in the editor. The database checks apply to the primary target only.

Paths to the schemas are relative inside the project, so the directory can be moved freely. The editor files name the `vv` of the environment that wrote them, so if the Python venv moves, regenerate them with `vv truss editor -p <path>`, which reads the local registry. A sandbox from an example's `--sandbox` flag has a single `schema.py` and no registry, and `vv truss lsp sandbox -p <path>` regenerates it.

The sandbox includes a generated `.truss-schema.json`, a JSON Schema that LSP-yaml and yaml-language-server use for tag and key validation in Sublime Text and Helix. It is a static snapshot of the schema, so editing the schema without regenerating it leaves those editors validating against stale tags and keys. Since the truss LSP server reads the schema live, it compares the live schema against the sibling `.truss-schema.json` and warns at the top of the document when they drift, so a stale artifact does not fail silently. Regenerate with `vv truss lsp sandbox -p <path>` to clear the warning. To keep the truss server and the JSON Schema from reporting the same key errors twice, the generated Sublime and Helix configurations run the truss server with `--no-schema-keys`, which leaves missing-key and invalid-key reporting to LSP-yaml.

The LSP server validates the YAML document against the schema and provides diagnostics for missing keys, invalid keys, and database constraint violations.

You can also validate a YAML file from the command line without starting the LSP:

``` bash
vv truss lsp validate -t schema.py -f data.yaml
```

## Configuration locations

Every application built on truss keeps its configuration under one directory returned by `config_dir(app_name, local_root=None)`: `<local_root>/.<app_name>/` when that directory exists, otherwise `~/.config/<app_name>/`. `settings.yaml` lives there, and so should every other file the application keeps with its settings, such as instance files or a generated editor project, so that the local rule covers all of them. A project-local directory replaces the global one entirely; the two files are not merged.

vineland's own registry follows the same rule with the application name `vineland`, so `~/.config/vineland/settings.yaml` is the global registry and `<project>/.vineland/settings.yaml` is a project-local one that can be committed with the project. The registry is an index: it records the name, directory, schema targets, and editor options of each store, and nothing an application knows about itself. Application settings belong in the application's own file.

### Application helpers

`vineland.truss.app` packages the steps an application repeats on every run. `find_app_root(app_name, start=None)` searches from the working directory upward for a `.<app_name>/` directory, so a command run from any subdirectory of a project reads the project's settings. `load_app_settings(app_name, Base, Model, defaults=, cli=, start=)` finds the root and calls `resolve_settings` for it, and returns an `AppSettings` with the model instance as `settings`, the project `root` or `None`, and the settings file `path` that applies. `AppSettings.resolve_path(value)` turns a relative path setting such as `workspace: data` into an absolute path under the root. `load_workspace(Base, directory, pattern='*.yaml')` loads every matching file as a truss document, calling `make_truss_document` first when no caller has, and returns a `Workspace` whose `rows(table)` lists the top-level rows of a table across the files. `links(table)` lists the rows of a join table as the names they link, such as `{'article': 'Using DSLs', 'tag': 'python'}`, because join references resolve to ids only when the rows are inserted in a database. The `ref/scaffold` branch is an application built on these helpers.

``` python
from vineland import load_app_settings, load_workspace

app = load_app_settings('myapp', ConfigBase, MyappConfig,
	defaults={'workspace': 'data'}, cli={'max_rows': max_rows})
workspace = load_workspace(Base, app.resolve_path(app.settings.workspace))
experiments = workspace.rows('experiment')
```

## Registry and editor configuration

A store is a directory whose YAML files are validated by one or more schema targets. Register one with `vv truss lsp init`:

``` bash
vv truss lsp init -p . -n myproject -t package.models.Base -e sublime --local
```

The registry document is a truss document with three tables, so it gets tag completion and validation in the editor like any other. A local registry for a project with a hand-maintained Sublime project looks like this:

``` yaml
!truss_config
store:
- !truss_store
  name: myproject
  path: .
  editors: [sublime]
  sublime_update: myproject.sublime-project
  schema:
  - !truss_schema
    target: package.models.Base
    files: [data/*.yaml]
  - !truss_schema
    target: package.settings.ConfigBase
    files: []
```

`vv truss editor` then writes the editor files into the store directory. Every target contributes its YAML tags. Each target with a non-empty `files` list gets a JSON Schema, `.truss-schema.json` for the first target and `.truss-schema-<name>.json` for the rest, mapped to those globs in the editors' `yaml.schemas` setting. An empty `files` list means the target contributes tags only, which is the right choice for documents whose root the generated schema does not describe, such as a tagged mapping or a multi-document stream. The first target is the language server's primary and the rest are passed as extras.

With `sublime_update` naming an existing project file, the LSP-yaml tag list, the schema mapping, and the truss server command are updated in that file in place with its comments preserved, and no other Sublime file is written. Without it a new `<name>.sublime-project` is generated, optionally seeded from `sublime_base` and listing the extra `folders`. Helix and Neovim files are written when those editors are listed. A store with `lsp: false` writes tags and schemas for LSP-yaml but no truss server command, for data the server cannot load. A target may name a `json_schema` callable, an import string of a function that takes the finalized base and returns the JSON Schema dict, for documents that carry root keys beyond the schema tables.

Consumers that compute their store from their own settings, such as one whose data files are spread over several directories, build the same specification in memory with `EditorSpec` and `SchemaSpec` from `vineland.truss.editor` and call `write_editor_configs` directly. `make_sandbox` and `vv truss lsp demo` are the single-schema form of the same writer.

The registry and editor commands run from a `vineland[truss]` install. Starting the language server from the generated configuration needs the `lsp` extra in the environment whose `vv` the files name.

## Semantic schema hooks

The standard truss LSP validates YAML structure against a schema: missing keys, unrecognized tags, and database constraints. Schema hooks extend this to validate the *content* of text lines within YAML documents, enabling diagnostics, hover information, code actions, and computed annotations for line-oriented data formats stored in YAML. This semantic annotation complements the schema itself and makes it possible to create more regimented data types without formally tagging them.

The hook system is built on the `Schema` class rather than `TrussBase`. A schema with hooks does not need to define any table classes. It registers a custom YAML tag, a line parser, and one or more hooks that the LSP server calls for documents whose first non-comment line carries that tag. The server reads them back through `schema.hooks()`, `schema.hook(name)`, and `schema.data_providers`, which are the stable names to use from outside the package as well.

### Overview

The hooks form a pipeline. The raw parser is the foundation; the other hooks operate on the dicts it returns.

| Decorator | Signature | Purpose |
|---|---|---|
| `@schema.raw_parser` | `f(line) -> dict or None` | Parse each line into a structured dict |
| `@schema.data_provider(name)` | `f() -> data` | Load external data at LSP startup |
| `@schema.diagnostic_hook` | `f(parsed, providers) -> [diags]` | Per-line warnings and errors |
| `@schema.document_diagnostic_hook` | `f(all_parsed, providers) -> [diags]` | Cross-line computed annotations |
| `@schema.hover_hook` | `f(parsed, providers) -> str or None` | Hover text for a line |
| `@schema.code_action_hook` | `f(line_idx, lines, providers) -> [actions]` | Quick-fix code actions |

### Minimal example

This example defines a schema for an inventory log stored in YAML. Each line in the log is `item qty`. The schema validates items against a known catalog, shows prices on hover, annotates the document with a total count, and offers to remove unknown items.

#### Schema definition

``` python
from vineland.truss.schema import Schema

schema = Schema()

schema.register_tag('!inventory', 'mapping')

@schema.raw_parser
def parse_line(line):
    stripped = line.strip()
    if not stripped or stripped.startswith('#'):
        return None
    parts = stripped.split()
    if len(parts) == 2:
        return {'type': 'entry', 'name': parts[0], 'qty': parts[1]}
    return None

@schema.data_provider('catalog')
def load_catalog():
    return {'widget': 10, 'gizmo': 25}

@schema.diagnostic_hook
def check_entry(parsed, providers):
    if parsed.get('type') != 'entry':
        return []
    catalog = providers.get('catalog', {})
    if parsed['name'] not in catalog:
        return [{'message': f'{parsed["name"]!r} is not a known item',
            'severity': 'warning'}]
    return []

@schema.document_diagnostic_hook
def check_totals(all_parsed, providers):
    count = sum(1 for _, p in all_parsed if p.get('type') == 'entry')
    if count:
        return [{'message': f'{count} items', 'severity': 'info', 'line': 0}]
    return []

@schema.hover_hook
def hover_entry(parsed, providers):
    if parsed.get('type') != 'entry':
        return None
    catalog = providers.get('catalog', {})
    price = catalog.get(parsed['name'])
    if price is None:
        return None
    qty = int(parsed['qty'])
    return f"**{parsed['name']}** ${price} x {qty} = ${price * qty}"

@schema.code_action_hook
def suggest_fix(line_idx, lines, providers):
    stripped = lines[line_idx].strip()
    if not stripped or stripped.startswith('#'):
        return []
    parts = stripped.split()
    catalog = providers.get('catalog', {})
    if parts[0] not in catalog:
        return [{'title': f'Remove unknown item {parts[0]!r}',
            'edits': [{'start_line': line_idx,
                'end_line': line_idx + 1, 'text': ''}]}]
    return []

Base = schema.base()
```

#### Example YAML document

``` yaml
--- !inventory
2026.06.28:
  widget 5
  gizmo 2
  sprocket 1
```

In this example, the LSP would show a warning on `sprocket 1` because the catalog data provider does not include it, display `2 items` as an info annotation on the first line via the document diagnostic hook, show `**widget** $10 x 5 = $50` on hover, and offer a quick fix to remove the `sprocket` line.

### Template fields

A schema table class can define `__template_fields__` to control which fields appear in the LSP completion template. Without this attribute, the template includes all fields. This is useful for tables with many optional fields where only a core subset is typically filled in.

``` python
@schema.table
class Food:
    __tablename__ = "food"
    __template_fields__ = ['name', 'serving', 'energy', 'protein']
    name: str | None = None
    serving: str | None = None
    energy: str | None = None
    fat: str | None = None
    protein: str | None = None
    # ... many more optional fields
```

The LSP completion for `- !food` would insert only the four fields listed in `__template_fields__`, not the full set.

### Empty schemas

A `Schema` that registers only custom tags and hooks without defining any table classes produces a Base with no SQLAlchemy models. The JSON schema generator handles this case by returning a minimal schema with just the `$schema` key, so that `generate_json_schema` does not fail for hook-only schemas.

### Connecting to the LSP

Hook schemas are connected to the LSP server via the `extras` parameter on `make_server` or `PullDiagnosticServer`. The primary schema provides YAML structure validation; extra schemas provide hook-based features for documents whose first line contains a matching custom tag.

``` python
from vineland.truss.lsp import make_server

make_server(
    target='myapp.models',
    extras=['myapp.food'],
)
```

The LSP server loads data providers from all schemas at startup and routes diagnostic, hover, and code action requests to the appropriate hooks based on the YAML tag in the first line of each document.

### Tests

Tests for the hook API are in `vineland.truss.tests.test_schema_hooks`, and the hooks are driven through the language server in `test_lsp_hooks.py`. Contract tests for the DSL are in `test_dsl_contracts.py`.

## Known issues

### Misleading errors from `additionalProperties`

The JSON schema generated by `generate_json_schema` sets `additionalProperties: false` on each table definition. When a YAML entry contains a key that is not in the schema, the YAML LSP validator rejects the entire object, and the error marker may land on a different key than the one causing the problem. For example, adding a `detail` key to an `!alias` entry that only defines `name` and `alias` can produce an error on `alias` rather than `detail`.

This is a limitation of how JSON Schema validators report `additionalProperties` violations. The validator does not distinguish "this key is the extra one" from "this object has an extra key," so the squiggle can appear on any property in the mapping. The fix is to add the missing field to the schema class, but the error message gives no indication of which field is actually unrecognized.

A future improvement would be to replace `additionalProperties: false` with a truss-level diagnostic hook that compares each mapping's keys against the schema's known columns and reports the specific unknown key by name and line number.

## Future work

In the future, this code requires some development. We need to index all of the possible relationships that it can use. We currently store one-to-many relationships in a nested format in YAML with separate join tables for many-to-many relationships, but more rigorous testing would be important. It is also important to ensure that the LSP features could be woven into the repository that hosts the schema or accessed via the `vineland` config files.
