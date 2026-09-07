#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# ATTRIBUTION: via anthropic claude code opus 4.6

"""
Test the Schema hook decorators: raw_parser, diagnostic_hook,
document_diagnostic_hook, hover_hook, code_action_hook, and data_provider.

Uses a minimal inventory schema where each line is "item qty" and a data
provider supplies known items. Runs as a standalone script via
test_hooks_schema.py which invokes it in a subprocess.
"""

import logging
from vineland.truss.schema import Schema

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

### SCHEMA

schema = Schema()

KNOWN_ITEMS = {'widget': 10, 'gizmo': 25}

schema.register_tag('!inventory', 'mapping')

@schema.raw_parser
def parse_line(line):
	"""
	Parse lines of the form "item qty" into structured dicts.
	Lines starting with # are comments, blank lines are skipped.
	"""
	stripped = line.strip()
	if not stripped or stripped.startswith('#'):
		return None
	parts = stripped.split()
	if len(parts) == 2:
		return {'type': 'entry', 'name': parts[0], 'qty': parts[1]}
	if len(parts) == 1:
		return {'type': 'entry', 'name': parts[0], 'qty': None}
	return None

@schema.data_provider('catalog')
def load_catalog():
	"""
	Provide a lookup of known item names and their unit prices.
	"""
	return KNOWN_ITEMS

@schema.diagnostic_hook
def check_entry(parsed, providers):
	"""
	Warn when an item is not in the catalog.
	"""
	if parsed.get('type') != 'entry':
		return []
	catalog = providers.get('catalog', {})
	if parsed['name'] not in catalog:
		return [{'message': f'{parsed["name"]!r} is not a known item',
			'severity': 'warning'}]
	return []

@schema.document_diagnostic_hook
def check_totals(all_parsed, providers):
	"""
	Emit an info hint on line 0 with the total item count.
	"""
	count = sum(1 for _, p in all_parsed if p.get('type') == 'entry')
	if count:
		return [{'message': f'{count} items',
			'severity': 'info', 'line': 0}]
	return []

@schema.hover_hook
def hover_entry(parsed, providers):
	"""
	Show unit price on hover for known items.
	"""
	if parsed.get('type') != 'entry':
		return None
	catalog = providers.get('catalog', {})
	price = catalog.get(parsed['name'])
	if price is None:
		return None
	qty = int(parsed['qty']) if parsed.get('qty') else 1
	return f"**{parsed['name']}** ${price} x {qty} = ${price * qty}"

@schema.code_action_hook
def suggest_fix(line_idx, lines, providers):
	"""
	Offer a code action to remove lines with unknown items.
	"""
	stripped = lines[line_idx].strip()
	if not stripped or stripped.startswith('#'):
		return []
	parts = stripped.split()
	catalog = providers.get('catalog', {})
	if parts[0] not in catalog:
		return [{'title': f'Remove unknown item {parts[0]!r}',
			'edits': [{'start_line': line_idx,
				'end_line': line_idx + 1, 'text': ''}]}]
	return []

Base = schema.base()

### TESTS

def test_raw_parser_entry():
	result = parse_line('widget 5')
	assert result == {
		'type': 'entry', 'name': 'widget', 'qty': '5'}, \
		f"unexpected parse result: {result}"

def test_raw_parser_no_qty():
	result = parse_line('gizmo')
	assert result == {
		'type': 'entry', 'name': 'gizmo', 'qty': None}, \
		f"unexpected parse result: {result}"

def test_raw_parser_blank():
	assert parse_line('') is None
	assert parse_line('  ') is None

def test_raw_parser_comment():
	assert parse_line('# a comment') is None

def test_data_provider():
	assert 'catalog' in schema.data_providers
	data = schema.data_providers['catalog']()
	assert data == KNOWN_ITEMS

def test_diagnostic_known():
	providers = {'catalog': KNOWN_ITEMS}
	result = check_entry(
		{'type': 'entry', 'name': 'widget', 'qty': '3'}, providers)
	assert result == [], f"expected no diagnostics: {result}"

def test_diagnostic_unknown():
	providers = {'catalog': KNOWN_ITEMS}
	result = check_entry(
		{'type': 'entry', 'name': 'sprocket', 'qty': '1'}, providers)
	assert len(result) == 1
	assert result[0]['severity'] == 'warning'
	assert 'sprocket' in result[0]['message']

def test_document_diagnostic():
	providers = {'catalog': KNOWN_ITEMS}
	all_parsed = [
		(0, {'type': 'entry', 'name': 'widget', 'qty': '1'}),
		(1, {'type': 'entry', 'name': 'gizmo', 'qty': '2'})]
	result = check_totals(all_parsed, providers)
	assert len(result) == 1
	assert result[0]['line'] == 0
	assert '2 items' in result[0]['message']

def test_document_diagnostic_empty():
	result = check_totals([], {})
	assert result == [] or result is None or len(result) == 0

def test_hover_known():
	providers = {'catalog': KNOWN_ITEMS}
	text = hover_entry(
		{'type': 'entry', 'name': 'widget', 'qty': '3'}, providers)
	assert text is not None
	assert '$30' in text

def test_hover_unknown():
	providers = {'catalog': KNOWN_ITEMS}
	text = hover_entry(
		{'type': 'entry', 'name': 'sprocket', 'qty': '1'}, providers)
	assert text is None

def test_code_action_unknown():
	lines = ['widget 5', 'sprocket 1', 'gizmo 2']
	providers = {'catalog': KNOWN_ITEMS}
	result = suggest_fix(1, lines, providers)
	assert len(result) == 1
	assert result[0]['title'] == "Remove unknown item 'sprocket'"
	assert result[0]['edits'][0]['start_line'] == 1

def test_code_action_known():
	lines = ['widget 5']
	providers = {'catalog': KNOWN_ITEMS}
	result = suggest_fix(0, lines, providers)
	assert result == []

def test_schema_attrs():
	hooks = schema.hooks()
	assert hooks['raw_parser'] is parse_line
	assert hooks['hover_hook'] is hover_entry
	assert hooks['diagnostic_hook'] is check_entry
	assert hooks['document_diagnostic_hook'] is check_totals
	assert hooks['code_action_hook'] is suggest_fix
	assert schema.hook('hover_hook') is hover_entry

def test_base_has_schema_ref():
	from vineland.truss.schema import schema_for
	assert schema_for(Base) is schema

def test_tags():
	assert '!inventory' in schema.tags

if __name__ == '__main__':
	tests = [
		test_raw_parser_entry,
		test_raw_parser_no_qty,
		test_raw_parser_blank,
		test_raw_parser_comment,
		test_data_provider,
		test_diagnostic_known,
		test_diagnostic_unknown,
		test_document_diagnostic,
		test_document_diagnostic_empty,
		test_hover_known,
		test_hover_unknown,
		test_code_action_unknown,
		test_code_action_known,
		test_schema_attrs,
		test_base_has_schema_ref,
		test_tags,
	]
	for fn in tests:
		logger.info(f"running {fn.__name__}...")
		fn()
		logger.info(f"  PASS: {fn.__name__}")
	logger.info('all tests passed')
