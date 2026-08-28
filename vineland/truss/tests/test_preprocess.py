#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Tests for the raw document pre-processor: RefList resolution and plain list
expansion.
"""

from typing import Annotated
from vineland.truss.schema import TrussBase, Unique, RefList
from vineland.truss.preprocess import resolve_refs, expand_plain_lists
from vineland.truss.preprocess import to_mature_yaml

class PBase(TrussBase):
	_table_order = ['pblock', 'ptag']

class PBlock(PBase):
	__tablename__ = 'pblock'
	name: Annotated[str, Unique]
	deps: Annotated[list[str] | None, RefList('name')] = None

class PTag(PBase):
	__tablename__ = 'ptag'
	value: str

def test_resolve_refs_attaches_objects():
	header = PBlock(name='header', deps=[])
	body = PBlock(name='body', deps=['header'])
	footer = PBlock(name='footer', deps=['header', 'body', 'missing'])
	docs = resolve_refs([header, None, body, footer], PBase)
	assert docs == [header, body, footer]
	assert getattr(header, 'deps_refs') == []
	assert getattr(body, 'deps_refs') == [header]
	assert getattr(footer, 'deps_refs') == [header, body, 'missing']
	# the stored column keeps its JSON form
	assert body.deps == '["header"]'

def test_resolve_refs_on_docs_without_ref_lists():
	tag = PTag(value='x')
	assert resolve_refs([tag], PBase) == [tag]
	assert not hasattr(tag, 'value_refs')

def test_expand_plain_lists():
	data = {'name': 'x', 'tags': ['a', 'b']}
	out = expand_plain_lists(data, PBase,
		expansions={'tags': ('ptag', 'value')})
	assert 'tags' not in out
	assert [t.value for t in out['ptag']] == ['a', 'b']
	assert expand_plain_lists({'k': 1}, PBase) == {'k': 1}

def test_to_mature_yaml_dumps_stream():
	a = PBlock(name='a', deps=[])
	b = PBlock(name='b', deps=['a'])
	text = to_mature_yaml([a, b], PBase)
	assert '!pblock' in text
	assert 'name: b' in text
	assert getattr(b, 'deps_refs') == [a]
