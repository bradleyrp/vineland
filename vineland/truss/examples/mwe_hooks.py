#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
MWE: semantic schema hooks for line-oriented data.

Defines a Schema with hooks that parse, validate, annotate, and offer code
actions for a simple key-value log format stored in YAML. This demonstrates
how to extend the LSP with custom diagnostics and hover without defining
database tables.

Run: python -m vineland.truss.examples.mwe_hooks
"""

from vineland.truss.schema import Schema

### SCHEMA

schema = Schema()

schema.register_tag('!timesheet', 'mapping')

@schema.raw_parser
def parse_line(line):
	"""
	Parse lines of the form "task hours" into structured dicts.
	"""
	stripped = line.strip()
	if not stripped or stripped.startswith('#'):
		return None
	# skip yaml keys like "2026.01.15:"
	if stripped.endswith(':'):
		return None
	parts = stripped.split()
	if len(parts) >= 2:
		try:
			hours = float(parts[-1])
		except ValueError:
			return None
		task = ' '.join(parts[:-1])
		return {'type': 'entry', 'task': task, 'hours': hours}
	return None

@schema.data_provider('rates')
def load_rates():
	return {'coding': 150, 'review': 100, 'meeting': 75}

@schema.diagnostic_hook
def check_entry(parsed, providers):
	if parsed.get('type') != 'entry':
		return []
	rates = providers.get('rates', {})
	if parsed['task'] not in rates:
		return [{'message': f'unknown task: {parsed["task"]!r}',
			'severity': 'warning'}]
	if parsed['hours'] > 8:
		return [{'message': f'{parsed["hours"]}h exceeds daily max',
			'severity': 'error'}]
	return []

@schema.document_diagnostic_hook
def check_totals(all_parsed, providers):
	total = sum(p['hours'] for _, p in all_parsed if p.get('type') == 'entry')
	if total:
		return [{'message': f'total: {total}h',
			'severity': 'info', 'line': 0}]
	return []

@schema.hover_hook
def hover_entry(parsed, providers):
	if parsed.get('type') != 'entry':
		return None
	rates = providers.get('rates', {})
	rate = rates.get(parsed['task'])
	if rate is None:
		return None
	cost = rate * parsed['hours']
	return f"**{parsed['task']}** ${rate}/h x {parsed['hours']}h = ${cost}"

@schema.code_action_hook
def suggest_fix(line_idx, lines, providers):
	stripped = lines[line_idx].strip()
	if (not stripped or stripped.startswith('#')
		or stripped.endswith(':') or stripped.startswith('---')):
		return []
	parts = stripped.split()
	if len(parts) < 2:
		return []
	task = ' '.join(parts[:-1])
	rates = providers.get('rates', {})
	if task not in rates:
		return [{'title': f'Remove unknown task {task!r}',
			'edits': [{'start_line': line_idx,
				'end_line': line_idx + 1, 'text': ''}]}]
	return []

Base = schema.base()

### EXAMPLE DATA

yaml_text = """\
--- !timesheet
2026.07.01:
  coding 4
  review 2
  meeting 1.5
  debugging 3
"""

yaml_lines = yaml_text.splitlines()

### MAIN

if __name__ == '__main__':

	from vineland.truss.examples import parse_sandbox_arg, make_example_sandbox
	sandbox_path = parse_sandbox_arg()
	if sandbox_path:
		make_example_sandbox(__file__, yaml_text, sandbox_path)
		raise SystemExit(0)

	# simulate what the LSP does
	providers = {}
	for name, func in schema._data_providers.items():
		providers[name] = func()
	print(f'providers: {list(providers.keys())}')

	# parse and check diagnostics
	print('\n--- per-line diagnostics ---')
	all_parsed = []
	for i, line in enumerate(yaml_lines):
		parsed = parse_line(line)
		if parsed is None:
			continue
		all_parsed.append((i, parsed))
		diags = check_entry(parsed, providers)
		status = 'ok' if not diags else diags[0]['message']
		print(f'  line {i}: {parsed["task"]} {parsed["hours"]}h -> {status}')

	# document-level diagnostics
	print('\n--- document diagnostics ---')
	doc_diags = check_totals(all_parsed, providers)
	for d in doc_diags:
		print(f'  {d["message"]}')

	# hover
	print('\n--- hover ---')
	for i, line in enumerate(yaml_lines):
		parsed = parse_line(line)
		if parsed is None:
			continue
		text = hover_entry(parsed, providers)
		if text:
			print(f'  line {i}: {text}')

	# code actions
	print('\n--- code actions ---')
	for i in range(len(yaml_lines)):
		actions = suggest_fix(i, yaml_lines, providers)
		for a in actions:
			print(f'  line {i}: {a["title"]}')
