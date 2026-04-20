# Truss

This module creates a mediated YAML interface to a database.

The `vineland.truss` (truss) module provides a simple method for using a domain-specific language (DSL) to create schema for storing data backed by a SQLAlchemy database that can be written to a YAML file with custom tags and validated with simple rules either independently or inside of a language server protocol (LSP) extension to an editor. The LSP features make it easier to work with structured data in the YAML document, thereby making it a simple client for working with a database.

**Attribution.** This code was conceived, prototyped, and refined without AI assistance. Bugfixes and testing on the DSL features were assisted by Claude Code Opus 4.6 particularly when interfacing with SQLAlchemy. In many cases, Opus 4.6 scaffolded new features by poaching existing contributions by the author. For example, `lsp.py` was the foundation for `validate.py`, which centralized these preexisting features to avoid redundancy. The author leveraged Opus 4.6 for assistance with tests and questions about extending SQLAlchemy functionality. There are various attribution tags in portions that had significant AI assistance or no independent scaffolding by the author.

## Tests

- Primary tests are available via `vv truss test` or `pytest vineland/truss/tests`.
- The [LSP sandbox](#lsp-sandbox) instructions provide a self-contained test of LSP features which can be reviewed with `vv truss lsp demo`.

### Use cases

This code was designed for a general purpose but it sits upstream of a few ongoing projects that will feed back features, design constraints, and provide naturalistic testing.

- The `overspack` code for supervising [Spack](https://spack.io) on a high-performance computing (HPC) cluster.
- The `benchtest` program that acts as a test suite for capturing minimum working examples (MWEs) and regression testing on an HPC cluster.

## Concept

The purpose of `vineland.truss` is to provide an elegant, human-readable serialization for a database that can be mediated by language server protocol and explained by a simple schema while also leveraging database features so it can connect to a front end, validate the data in sophisticated ways, and possibly even serve as a ground-truth database history for small databases tracked via git for configurations and metadata.

The `vineland.truss` features are focused on a *document*, a representation of a database written to YAML with custom tags. The document is a mapping with named lists acting as tables that contain objects that correspond to rows. For many-to-one relationships, the rows are nested since they do not need to be duplicated. The many-to-many relationships must be written as separate tables, also appearing as named lists in the root level of the document.

## Features

In addition to this basic workflow, we are currently developing the following features:

1. **Configuration.** A code that uses `vineland.truss` can store configuration options in `~/config/<app_name>/settints.yaml`. This can also serve as an index of places where we define the schema, which can be connected to an LSP to 
2. **Editor hooks.** The `vineland.truss` codes are designed for the end-user, namely a developer or researcher using it for metadata or configuration management, to connect a schema with a YAML document in an editor. The LSP can then validate the document according to the schema.

## Defining a schema

Truss provides two mututally exclusive methods for defining a schema with blueprint classes. The primary method is the DSL, which provides a simple definition (see tests at `vineland.truss.tests.schema_dsl`). The DSL includes a standard method for [defining a schema](#defining-a-schema) and an [alternative](#alternate-format) that requires a finalization step.

We also retain the so-called raw or direct version of our schema in a separate test (see tests at `vineland.truss.tests.schema`) to demonstrate that it is possible to define your model directly using SQLAlchemy instead. This second form also indirectly demonstrates the benefits of the DSL, and is retained for testing purposes, by showing the reader the requirement to manually define relationships between the objects and also filter some of the explicit, cascading foreign keys in order to write them directly in SQLAlchemy and later read them from a more concise YAML document.

The preferred way to define a schema is to subclass `TrussBase` and then subclass from that base. The DSL infers SQLAlchemy columns, foreign keys, relationships, and join tables from type annotations.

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

### Alternate format

You can also define a schema using the `Schema` class and `@schema.table` decorator. This is equivalent to the `TrussBase` approach but requires an explicit `schema.base()` call to finalize.

This format is useful when you need multiple independent schemas in the same module. Because `TrussBase` subclasses share a metaclass, two independent schemas defined via inheritance would collide. With `Schema`, each instance maintains its own registry of blueprints, so you can define and finalize them independently.

``` python
from vineland.truss.schema import Schema, Unique, MaxLen
from typing import Annotated

schema = Schema(table_order=['author', 'tag', 'article_tag'])

@schema.table
class Author:
    name: Annotated[str, Unique, MaxLen(120)]
    article: list["Article"]

@schema.table
class Article:
    title: Annotated[str, MaxLen(200)]
    body: str
    # ... remaining fields ...

Base = schema.base()
```

Multiple schemas can coexist without interference:

``` python
blog_schema = Schema(table_order=['author', 'post'])
inventory_schema = Schema(table_order=['product', 'warehouse'])

@blog_schema.table
class Author:
    name: Annotated[str, Unique, MaxLen(120)]
    post: list["Post"]

@inventory_schema.table
class Product:
    sku: Annotated[str, Unique, MaxLen(40)]

# each schema finalizes independently
BlogBase = blog_schema.base()
InventoryBase = inventory_schema.base()
```

### Finalization

Both schema formats use lazy finalization. The DSL collects blueprint classes but does not generate the real SQLAlchemy models until finalization occurs. The `Schema` alternate format requires an explicit `schema.base()` call. The `TrussBase` approach finalizes automatically on first attribute access, e.g. accessing `Base.__tables__`, via the metaclass `__getattr__`.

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

### Column markers

Markers are applied via `typing.Annotated`:

- `Unique` -- adds a unique constraint to the column
- `MaxLen(n)` -- sets the column to `String(n)`
- `RefList(key_field)` -- marks a `list[str]` column as containing string references to another table's field, resolved during preprocessing

### Relationships

Relationships are expressed by referencing other class names:

- **Many-to-one**: `"ClassName" = None` -- creates a foreign key column (`classname_id`) on this table pointing to the referenced table
- **One-to-many**: `list["ClassName"]` -- creates a foreign key on the child table pointing back to this table, with cascade delete
- **Many-to-many**: when both sides declare `list["OtherClass"]`, an automatic join table is created with alphabetically sorted name (e.g. `article_tag`)

### Defaults and nullability

- Fields with `= None` default are nullable
- Fields without a default are required (`NOT NULL`)

## Custom validators

Methods defined on blueprint classes are preserved on the generated SQLAlchemy model. This includes `@validates` decorators and any other custom methods. The DSL auto-generates validators for `datetime` and `date` fields, but user-defined validators override them.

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

Each table class registers a YAML tag matching its snake_case table name. The tag is used during YAML serialization and deserialization to map nodes to SQLAlchemy model instances. FOr example, `class MediaFile` becomes a `!media_file` YAML tag.

YAML field names correspond to the relationship field names declared in the schema class. For example, `comment:` in YAML maps to the `comment` field on `Article`.

## Preprocessing

The preprocessing step transforms raw (human-authored) YAML into mature truss-compatible documents. In this approach, the processor resolves custom YAML tags and standard YAML features, for example YAML anchors and aliases, before the document is loaded into SQLAlchemy models.

### YAML anchors and aliases

Standard YAML anchors (`&`) and aliases (`*`) are supported and resolved during preprocessing.

### Preprocessing pipeline

The full preprocessing pipeline for a raw YAML document:

1. **Anchor/alias resolution.** Standard YAML aliases (`*name`) are resolved to their anchor values.
2. Option to add custom tags, for example **`!cat` expansion**, which could concatenate sequences into strings *without* writing extra Python code in the schema.
3. **Model tag construction.** Tags like `!author`, `!article`, etc. construct their corresponding SQLAlchemy model instances.
4. **Reference resolution.** `RefList` fields containing string references are resolved to object references via `resolve_refs()`.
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

The same validation pipeline is available without the LSP via `vv truss lsp validate`. Implemented in `lsp.py:lsp_validate`.

## LSP sandbox

The truss module includes an LSP server for validating YAML documents in Sublime Text, Helix, and Neovim. The `demo` command creates a self-contained directory with a schema, example data, and editor configurations:

``` bash
vv truss lsp demo
```

This creates a temporary directory with `schema.py`, `data.yaml`, editor configs (`.sublime-project`, `.helix/languages.toml`, `nvim-lsp.lua`), and a `makefile`. To open in an editor:

``` bash
cd <demo_path>
make subl   # sublime text
make hx     # helix
make nvim   # neovim
```

To create the demo at a specific location instead of a temp directory:

``` bash
vv truss lsp demo -p ~/worker/my-demo
```

All paths in the generated editor configs are relative, so the directory can be moved freely. If the Python venv moves, regenerate the project files with `vv truss lsp sandbox -p <path>`.

The LSP server validates the YAML document against the schema and provides diagnostics for missing keys, invalid keys, and database constraint violations.

You can also validate a YAML file from the command line without starting the LSP:

``` bash
vv truss lsp validate -t schema.py -f data.yaml
```

## Future Work

In the future, this code requires some development. We need to index all of the possible relationships that it can use. We currently store one-to-many relationships in a nested format in YAML with separate join tables for many-to-many relationships, but more rigorous testing would be important. It is also important to ensure that the LSP features could be woven into the repository that hosts the schema or accessed via the `vineland` config files.
