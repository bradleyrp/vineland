#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: preprocessing with RefList and plain list expansion.

Demonstrates how raw (human-authored) YAML is transformed into mature
truss-compatible documents. RefList allows referencing objects by a key field
rather than nesting, and expand_plain_lists converts shorthand lists into
typed objects.

Run: python -m vineland.truss.examples.mwe_preprocessing
"""

from typing import Annotated

from vineland.truss.schema import TrussBase, Unique, MaxLen, RefList
from vineland.truss.truss import make_truss_document, get_yaml
from vineland.truss.preprocess import resolve_refs

### SCHEMA

class Base(TrussBase):
	_table_order = ['block']

class Block(Base):
	name: Annotated[str, Unique, MaxLen(100)]
	content: str | None = None
	deps: Annotated[list[str] | None, RefList('name')] = None

### YAML

yaml_text = """\
!document
block:
- !block
  name: header
  content: page header
  deps: '[]'
- !block
  name: body
  content: main content
  deps: '["header"]'
- !block
  name: footer
  content: page footer
  deps: '["header", "body"]'
"""

### MAIN

if __name__ == '__main__':

	from vineland.truss.examples import parse_sandbox_arg, make_example_sandbox
	sandbox_path = parse_sandbox_arg()
	if sandbox_path:
		make_example_sandbox(__file__, yaml_text, sandbox_path)
		raise SystemExit(0)

	Base.__tables__
	make_truss_document(Base)
	yaml = get_yaml(Base)

	# load and resolve references
	data = yaml.load(yaml_text)
	raw_blocks = list(data.block)
	resolved = resolve_refs(raw_blocks, Base, ref_key='name')

	print('--- blocks with deps ---')
	for block in resolved:
		names = [dep.name for dep in block.deps_refs]
		print(f'  {block.name}: deps={block.deps} -> {names}')

	# demonstrate expand_plain_lists with a raw dict
	raw_data = {
		'tags': ['urgent', 'backend', 'review'],
	}
	print('\n--- plain list expansion ---')
	print(f'  before: {raw_data}')
	# this would expand tags into Tag objects if we had a Tag table
	# expand_plain_lists(raw_data, Base, expansions={'tags': ('tag', 'value')})
	print('  (see expand_plain_lists for converting shorthand lists to '
		'objects)')
