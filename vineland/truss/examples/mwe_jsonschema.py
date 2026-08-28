#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: JSON Schema generation for editor integration.

Generates a JSON Schema from a truss schema definition. The schema is used by
LSP-yaml (in Sublime, Helix, or Neovim) to provide hover documentation and
structural validation for YAML files.

Run: python -m vineland.truss.examples.mwe_jsonschema
"""

import json
from typing import Annotated

from vineland.truss.schema import TrussBase, Unique, MaxLen, Desc
from vineland.truss.truss import make_truss_document
from vineland.truss.jsonschema import generate_json_schema

### SCHEMA

class Base(TrussBase):
	_table_order = ['server', 'server_role']

class Server(Base):
	"""A managed server in the fleet."""
	hostname: Annotated[str, Unique, MaxLen(100), Desc('FQDN of the server')]
	os: Annotated[str, MaxLen(50), Desc('operating system name')]
	role: list["Role"]
	cores: int | None = None

class Role(Base):
	"""A functional role assigned to servers."""
	name: Annotated[str, Unique, MaxLen(50)]
	server: list["Server"]

### YAML

yaml_text = """\
!document
server:
- !server
  hostname: web01.example.com
  os: ubuntu
  cores: 16
- !server
  hostname: db01.example.com
  os: rocky
  cores: 32
role:
- !role
  name: web
- !role
  name: database
server_role:
- !role_server
  server: web01.example.com
  role: web
- !role_server
  server: db01.example.com
  role: database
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

	schema = generate_json_schema(Base, title='fleet')
	print(json.dumps(schema, indent='\t'))

	# write to a file for use with LSP-yaml
	# with open('.truss-schema.json', 'w') as fp:
	#     fp.write(json.dumps(schema, indent='\t'))
