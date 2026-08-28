#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: schema definition and YAML round-trip.

Defines a minimal two-table schema with a one-to-many relationship, creates
objects in Python, dumps them to YAML, and loads them back. This is the
simplest possible truss workflow.

Run: python -m vineland.truss.examples.mwe_schema_yaml
"""

from typing import Annotated
from io import StringIO

from vineland.truss.schema import TrussBase, Unique, MaxLen
from vineland.truss.truss import make_truss_document, get_yaml

### SCHEMA

class Base(TrussBase):
	_table_order = ['project']

class Project(Base):
	name: Annotated[str, Unique, MaxLen(100)]
	task: list["Task"]
	description: str | None = None

class Task(Base):
	title: Annotated[str, MaxLen(200)]
	project: "Project" = None  # pyright: ignore[reportAssignmentType]
	done: bool = False

### YAML

yaml_text = """\
!document
project:
- !project
  name: vineland
  description: a truss example
  task:
  - !task
    title: write schema
    done: true
  - !task
    title: write tests
    done: false
- !project
  name: other
  description: null
  task: []
"""

### MAIN

if __name__ == '__main__':

	from vineland.truss.examples import parse_sandbox_arg, make_example_sandbox
	sandbox_path = parse_sandbox_arg()
	if sandbox_path:
		make_example_sandbox(__file__, yaml_text, sandbox_path)
		raise SystemExit(0)

	# step 1: finalize and wrap in a document
	Base.__tables__
	make_truss_document(Base)
	yaml = get_yaml(Base)

	# step 2: load from YAML string
	data = yaml.load(yaml_text)
	print('--- loaded ---')
	for proj in data.project:
		print(f'project: {proj.name}')
		for task in proj.task:
			print(f'  task: {task.title} (done={task.done})')

	# step 3: round-trip back to YAML
	stream = StringIO()
	yaml.dump(data, stream)
	print('--- dumped ---')
	print(stream.getvalue())
