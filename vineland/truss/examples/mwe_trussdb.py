#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: TrussDB high-level database operations.

Demonstrates loading a YAML document, then using TrussDB to upsert and query
objects. TrussDB wraps SQLAlchemy so callers never touch sessions or engines
directly.

Run: python -m vineland.truss.examples.mwe_trussdb
"""

from typing import Annotated

from vineland.truss.schema import TrussBase, Unique, MaxLen
from vineland.truss.schema import truss_loads
from vineland.truss.truss import make_truss_document
from vineland.truss.db import TrussDB

### SCHEMA

class Base(TrussBase):
	_table_order = ['host']

class Host(Base):
	name: Annotated[str, Unique, MaxLen(100)]
	port: list["Port"]
	ip: str | None = None

class Port(Base):
	number: int
	host: "Host" = None  # pyright: ignore[reportAssignmentType]
	protocol: str = 'tcp'

### YAML

yaml_text = """\
!document
host:
- !host
  name: webserver
  ip: 10.0.0.1
  port:
  - !port
    number: 80
    protocol: tcp
  - !port
    number: 443
    protocol: tcp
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

	# load the document
	doc = truss_loads(yaml_text, Base)

	# use TrussDB for upsert and query
	with TrussDB(Base, doc) as db:

		# query existing data
		hosts = db.query(Host).filter(name='webserver')
		print(f'found {len(hosts)} host(s)')
		host = hosts.unique()
		print(f'host: {host.name} ({host.ip})')

		# upsert a new port onto the existing host
		new_port = Port(number=8080, protocol='tcp')  # pyright: ignore[reportCallIssue]
		db.upsert(new_port, parent=host, field='port')
		print(f'ports after upsert: {len(host.port)}')

		# upsert a host that already exists (updates ip)
		# list relationships are optional at construction even though the type
		#   checker treats them as required fields
		updated_host = Host(name='webserver', ip='10.0.0.2')  # pyright: ignore[reportCallIssue]
		db.upsert(updated_host, parent=doc, field='host')
		refreshed = db.query(Host).filter(name='webserver').unique()
		print(f'ip after upsert: {refreshed.ip}')

		# upsert a new host
		new_host = Host(name='dbserver', ip='10.0.0.3')  # pyright: ignore[reportCallIssue]
		db.upsert(new_host, parent=doc, field='host')
		all_hosts = db.query(Host).filter()
		print(f'total hosts: {len(all_hosts)}')
