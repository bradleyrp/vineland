#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: many-to-many relationships with join tables.

Defines a schema with a M-N relationship between Student and Course. The
join table (course_student) uses string references resolved by natural key
during database validation.

Run: python -m vineland.truss.examples.mwe_many_to_many
"""

from typing import Annotated
from io import StringIO

from vineland.truss.schema import TrussBase, Unique, MaxLen
from vineland.truss.truss import make_truss_document, get_yaml

### SCHEMA

class Base(TrussBase):
	_table_order = ['student', 'course', 'course_student']

class Student(Base):
	name: Annotated[str, Unique, MaxLen(100)]
	course: list["Course"]

class Course(Base):
	title: Annotated[str, Unique, MaxLen(200)]
	student: list["Student"]

### YAML

yaml_text = """\
!document
student:
- !student
  name: Alice
- !student
  name: Bob
course:
- !course
  title: Linear Algebra
- !course
  title: Thermodynamics
course_student:
- !course_student
  course: Linear Algebra
  student: Alice
- !course_student
  course: Linear Algebra
  student: Bob
- !course_student
  course: Thermodynamics
  student: Alice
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

	# load and inspect
	data = yaml.load(yaml_text)
	print('--- students ---')
	for s in data.student:
		print(f'  {s.name}')
	print('--- courses ---')
	for c in data.course:
		print(f'  {c.title}')
	print('--- enrollments ---')
	for row in data.course_student:
		# join table rows hold string references until resolve_join_refs
		#   runs against a session, see test_join_ref_resolution
		print(f'  {row.course_id=} {row.student_id=}')

	# round-trip
	stream = StringIO()
	yaml.dump(data, stream)
	print('--- round-trip ---')
	print(stream.getvalue())
