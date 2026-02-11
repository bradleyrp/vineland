# Truss

This module creates a mediated YAML interface to a database.

The `vineland.truss` (truss) module provides a simple method for using a domain-specific language (DSL) to create schema for storing data backed by a SQLAlchemy database that can be written to a YAML file with custom tags and validated with simple rules either independently or inside of a language server protocol (LSP) extension to an editor. The LSP features make it easier to work with structured data in the YAML document, thereby making it a simple client for working with a database.

Truss provides two mututally exclusive methods for definint a schema. First, the DSL version provides a simple definition (see tests at `vineland.truss.tests.schema_dsl`). Second, we retain the so-called raw version of our schema in a separate test (see tests at `vineland.truss.tests.schema`) to demonstrate that it is possible to define your model directly using SQLAlchemy in a way that reaps the benefits of the YAML interface. This second form also demonstrates the benefits of the DSL by showing the reader the requirement to manually define relationships between the objects and also filter some of the explicit, cascading foreign keys in order to write them directly in SQLAlchemy and later read them from a more concise YAML document.

## Defining a schema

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
- Fields without a default are required (NOT NULL)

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

## `table_order`

The `_table_order` attribute controls which tables appear as top-level keys in the `!document` root when using `make_truss_document`. Tables not in this list are only reachable as nested children.

``` python
class Base(TrussBase):
    _table_order = ['author', 'tag', 'article_tag']
```

## YAML tags

Each table class registers a YAML tag matching its snake_case table name. The tag is used during YAML serialization and deserialization to map nodes to SQLAlchemy model instances.

| Class | Tag |
|---|---|
| `Author` | `!author` |
| `Article` | `!article` |
| `Tag` | `!tag` |
| `MediaFile` | `!media_file` |
| `Comment` | `!comment` |

YAML field names correspond to the relationship field names declared in the schema class. For example, `comment:` in YAML maps to the `comment` field on `Article`.

## Preprocessing

The preprocessing step transforms raw (human-authored) YAML into mature truss-compatible documents. This involves resolving custom YAML tags and standard YAML features before the document is loaded into SQLAlchemy models.

### `!cat` tag

The `!cat` tag concatenates a sequence of strings into a single scalar value. This is useful for constructing paths or other composite strings from reusable fragments.

``` yaml
root: !cat
- /Users/ryb/worker/cache/envs/
- *name
```

After preprocessing, this resolves to:

``` yaml
root: /Users/ryb/worker/cache/envs/sandbox
```

### YAML anchors and aliases

Standard YAML anchors (`&`) and aliases (`*`) are supported and resolved during preprocessing.

### Preprocessing pipeline

The full preprocessing pipeline for a raw YAML document:

1. **Anchor/alias resolution** -- standard YAML aliases (`*name`) are resolved to their anchor values
2. **`!cat` expansion** -- sequences tagged with `!cat` are concatenated into single strings
3. **Model tag construction** -- tags like `!author`, `!article`, etc. construct their corresponding SQLAlchemy model instances
4. **Reference resolution** -- `RefList` fields containing string references are resolved to object references via `resolve_refs()`
5. **Plain list expansion** -- simple lists are optionally expanded into dedicated table objects via `expand_plain_lists()`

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

## LSP sandbox

The truss module includes an LSP server for validating YAML documents in Sublime Text. You can use the following test to demonstrate the sandbox.

``` bash
rm -rf ~/.config/vineland ~/worker/sandbox
cd ~/worker
NAME=sandbox
SPOT=$PWD/$NAME
SOURCE=~/worker/vineland
mkdir -p $SPOT
cd $SPOT
cp -av $SOURCE/vineland/truss/tests/schema.py $SPOT
vv truss lsp init -p $SPOT -n $NAME
vv truss lsp sandbox -p $SPOT
make subl
python -c "
import vineland.truss.tests.schema
open('data.yaml','w').write(vineland.truss.tests.schema.example_data)
"
```

This creates a Sublime Text project with the custom LSP server configured. The LSP server validates the YAML document against the schema and provides diagnostics for missing keys, invalid keys, and database constraint violations.

You can also validate a YAML file from the command line without starting the LSP:

``` bash
vv truss lsp validate -t schema.py -f data.yaml
```

## Future Work

In the future, this code requires some development. We need to index all of the possible relationships that it can use. We currently store one-to-many relationships in a nested format in YAML with separate join tables for many-to-many relationships, but more rigorous testing would be important. It is also important to include LSP features for other editors (e.g. helix) and ensure that the LSP features could be woven into the repository that hosts the schema or accessed via the `vineland` config files.
