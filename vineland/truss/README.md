# vineland.truss.schema

A schema DSL for generating SQLAlchemy models from simple annotated
Python classes. Models are compatible with the truss YAML serialization
layer and associated LSP features.

## Defining a Schema

A schema is defined by creating annotated Python classes and registering
them with a `Schema` instance. The DSL infers SQLAlchemy columns,
foreign keys, relationships, and join tables from type annotations.

```python
from vineland.truss.schema import Schema, Unique, MaxLen
from typing import Annotated

schema = Schema(table_order=['spack_atom'])

@schema.table
class SpackAtom:
    name: Annotated[str, Unique, MaxLen(120)]
    env: "Env" = None
    external_compiler: list["ExternalCompiler"]
    target: "Target" = None
    prefix: "Prefix" = None
    mirror: "Mirror" = None

@schema.table
class Env:
    root: str
    name: Annotated[str, Unique, MaxLen(200)]

@schema.table
class ExternalCompiler:
    name: Annotated[str, Unique, MaxLen(120)]

@schema.table
class Target:
    name: Annotated[str, Unique, MaxLen(80)]

@schema.table
class Prefix:
    value: Annotated[str, MaxLen(500)]

@schema.table
class Mirror:
    value: Annotated[str, MaxLen(500)]

Base = schema.base()
```

## Field Types

### Scalar Columns

Bare Python types map to SQLAlchemy column types:

| Annotation | SQLAlchemy Type |
|---|---|
| `str` | `String` |
| `int` | `Integer` |
| `float` | `Float` |
| `bool` | `Boolean` |
| `datetime.datetime` | `DateTime(timezone=True)` |
| `datetime.date` | `Date` |
| `list[str]` | `String` (JSON-serialized) |

### Column Markers

Markers are applied via `typing.Annotated`:

- `Unique` -- adds a unique constraint to the column
- `MaxLen(n)` -- sets the column to `String(n)`
- `RefList(key_field)` -- marks a `list[str]` column as containing
  string references to another table's field, resolved during
  preprocessing

### Relationships

Relationships are expressed by referencing other class names:

- **Many-to-one**: `"ClassName" = None` -- creates a foreign key column
  (`classname_id`) on this table pointing to the referenced table
- **One-to-many**: `list["ClassName"]` -- creates a foreign key on the
  child table pointing back to this table, with cascade delete
- **Many-to-many**: when both sides declare `list["OtherClass"]`, an
  automatic join table is created with alphabetically sorted name
  (e.g. `article_tag`)

### Defaults and Nullability

- Fields with `= None` default are nullable
- Fields without a default are required (NOT NULL)

## table_order

The `table_order` parameter on `Schema()` controls which tables appear
as top-level keys in the `!document` root when using
`make_truss_document`. Tables not in this list are only reachable as
nested children.

```python
schema = Schema(table_order=['spack_atom'])
```

## YAML Tags

Each table class registers a YAML tag matching its snake_case table
name. The tag is used during YAML serialization and deserialization to
map nodes to SQLAlchemy model instances.

| Class | Tag |
|---|---|
| `SpackAtom` | `!spack_atom` |
| `Env` | `!env` |
| `ExternalCompiler` | `!external_compiler` |
| `Target` | `!target` |
| `Prefix` | `!prefix` |
| `Mirror` | `!mirror` |

YAML field names correspond to the relationship field names declared in
the schema class. For example, `external_compiler:` in YAML maps to the
`external_compiler` field on `SpackAtom`.

## Preprocessing

The preprocessing step transforms raw (human-authored) YAML into
mature truss-compatible documents. This involves resolving custom YAML
tags and standard YAML features before the document is loaded into
SQLAlchemy models.

### `!cat` Tag

The `!cat` tag concatenates a sequence of strings into a single scalar
value. This is useful for constructing paths or other composite strings
from reusable fragments.

```yaml
root: !cat
- /Users/ryb/worker/cache/osp/envs/
- *name
```

After preprocessing, this resolves to:

```yaml
root: /Users/ryb/worker/cache/osp/envs/v01-m1
```

`!cat` is applied before the model tag, so combined usage like
`!prefix !cat` first concatenates the list, then wraps the result as
a `Prefix` object:

```yaml
prefix: !prefix !cat
- /Users/ryb/worker/cache/osp/apps/
- *name
```

Resolves to:

```yaml
prefix: !prefix {value: /Users/ryb/worker/cache/osp/apps/v01-m1}
```

### YAML Anchors and Aliases

Standard YAML anchors (`&`) and aliases (`*`) are supported. In the
example below, `*name` resolves to the value of the `name` field on
the same document via the implicit anchor on the document's `name`
key:

```yaml
--- !spack_atom
name: v01-m1
env: !env
  root: !cat
  - /Users/ryb/worker/cache/osp/envs/
  - *name
  name: sandbox/macos/series-v01
```

### `!env` Tag

Constructs an `Env` object from a mapping with `root` and `name`
fields. The `root` field commonly uses `!cat` to build a path from
fragments.

### `!external_compiler` Tag

Constructs an `ExternalCompiler` from a mapping. Appears inside a
sequence under the `external_compiler` key:

```yaml
external_compiler:
- !external_compiler
  name: apple-clang@17
```

### `!target`, `!prefix`, `!mirror` Tags

Construct their respective objects. `!prefix` and `!mirror` typically
combine with `!cat` to build path values from fragments:

```yaml
target: !target
  name: m1
prefix: !prefix !cat
- /Users/ryb/worker/cache/osp/apps/
- *name
mirror: !mirror !cat
- /Users/ryb/worker/cache/osp/mirror/
- *name
```

### Preprocessing Pipeline

The full preprocessing pipeline for a raw YAML document:

1. **Anchor/alias resolution** -- standard YAML aliases (`*name`) are
  resolved to their anchor values
2. **`!cat` expansion** -- sequences tagged with `!cat` are
  concatenated into single strings
3. **Model tag construction** -- tags like `!env`, `!prefix`, etc.
  construct their corresponding SQLAlchemy model instances
4. **Reference resolution** -- `RefList` fields containing string
  references are resolved to object references via `resolve_refs()`
5. **Plain list expansion** -- simple lists are optionally expanded
  into dedicated table objects via `expand_plain_lists()`

## Complete Example

### Schema Definition

```python
from vineland.truss.schema import Schema, Unique, MaxLen
from typing import Annotated

schema = Schema(table_order=['spack_atom'])

@schema.table
class SpackAtom:
    name: Annotated[str, Unique, MaxLen(120)]
    env: "Env" = None
    external_compiler: list["ExternalCompiler"]
    target: "Target" = None
    prefix: "Prefix" = None
    mirror: "Mirror" = None

@schema.table
class Env:
    root: str
    name: Annotated[str, Unique, MaxLen(200)]

@schema.table
class ExternalCompiler:
    name: Annotated[str, Unique, MaxLen(120)]

@schema.table
class Target:
    name: Annotated[str, Unique, MaxLen(80)]

@schema.table
class Prefix:
    value: Annotated[str, MaxLen(500)]

@schema.table
class Mirror:
    value: Annotated[str, MaxLen(500)]

Base = schema.base()
```

### Raw YAML Input

```yaml
--- !spack_atom
name: v01-m1
env: !env
  root: !cat
  - /Users/ryb/worker/cache/osp/envs/
  - *name
  name: sandbox/macos/series-v01
external_compiler:
- !external_compiler
  name: apple-clang@17
target: !target
  name: m1
prefix: !prefix !cat
- /Users/ryb/worker/cache/osp/apps/
- *name
mirror: !mirror !cat
- /Users/ryb/worker/cache/osp/mirror/
- *name
```

### Mature YAML Output (After Preprocessing)

```yaml
--- !spack_atom
name: v01-m1
env: !env
  root: /Users/ryb/worker/cache/osp/envs/v01-m1
  name: sandbox/macos/series-v01
external_compiler:
- !external_compiler
  name: apple-clang@17
target: !target
  name: m1
prefix: !prefix
  value: /Users/ryb/worker/cache/osp/apps/v01-m1
mirror: !mirror
  value: /Users/ryb/worker/cache/osp/mirror/v01-m1
```
