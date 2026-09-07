#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: supervised loading with validation.

Demonstrates truss_loads which validates YAML against the schema and reports
structured errors for missing keys, invalid keys, and database constraint
violations. Shows both a valid and an invalid document.

Run: python -m vineland.truss.examples.mwe_validation
"""

from typing import Annotated

from vineland.truss.schema import TrussBase, Unique, MaxLen
from vineland.truss.schema import truss_loads
from vineland.truss.truss import make_truss_document

### SCHEMA

class Base(TrussBase):
	_table_order = ['recipe']

class Recipe(Base):
	name: Annotated[str, Unique, MaxLen(100)]
	servings: int
	step: list["Step"]

class Step(Base):
	instruction: str
	recipe: "Recipe" = None  # pyright: ignore[reportAssignmentType]
	duration_min: int | None = None

### YAML

yaml_valid = """\
!document
recipe:
- !recipe
  name: pancakes
  servings: 4
  step:
  - !step
    instruction: mix flour and eggs
    duration_min: 5
  - !step
    instruction: cook on griddle
    duration_min: 3
"""

yaml_missing_key = """\
!document
recipe:
- !recipe
  name: toast
  step: []
"""

yaml_extra_key = """\
!document
recipe:
- !recipe
  name: soup
  servings: 6
  flavor: umami
  step: []
"""

### MAIN

if __name__ == '__main__':

	from vineland.truss.examples import parse_sandbox_arg, make_example_sandbox
	sandbox_path = parse_sandbox_arg()
	if sandbox_path:
		make_example_sandbox(__file__, yaml_valid, sandbox_path)
		raise SystemExit(0)

	Base.__tables__
	make_truss_document(Base)

	# valid document
	print('--- valid document ---')
	data = truss_loads(yaml_valid, Base)
	for recipe in data.recipe:
		print(f'{recipe.name}: {recipe.servings} servings, '
			f'{len(recipe.step)} steps')

	# missing required key (servings)
	print('\n--- missing key ---')
	try:
		truss_loads(yaml_missing_key, Base)
	except ValueError as e:
		print(f'caught: {e}')

	# extra key not in schema
	print('\n--- extra key ---')
	try:
		truss_loads(yaml_extra_key, Base)
	except ValueError as e:
		print(f'caught: {e}')
