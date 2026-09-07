#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# pylint: disable=duplicate-code

"""
End-to-end tests for the semantic hooks and the per-document handlers of the
language server.

These build a PullDiagnosticServer over a primary table schema plus an extra
hook schema, both written to files so the server imports them the way it
imports a real project, and then drive server.parse and the bare handler
functions hover_bare, code_action_bare, completions_bare, and
definition_bare with a workspace document. The unit tests in
test_schema_hooks.py call the hook functions directly and cannot catch
regressions in how the server activates hooks per document or turns hook
output into LSP types.

This module registers truss schemas, which conflicts with the other schema
tests in the same process, so it is excluded from direct collection in
conftest and run in a subprocess by test_hooks_lsp.py. Run it standalone
with python -m vineland.truss.tests.test_lsp_hooks.
"""

import os
import sys
import logging
import textwrap
import tempfile
from pathlib import Path
from typing import Any

from pygls.workspace import TextDocument
from pygls.workspace import Workspace

from vineland.truss.lsp import PullDiagnosticServer
from vineland.truss.lsp import hover_bare
from vineland.truss.lsp import code_action_bare
from vineland.truss.lsp import completions_bare
from vineland.truss.lsp import definition_bare
from vineland.truss.lsp import types

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# a primary schema with two tables so tag completions have more than one
#   candidate and definition lookups must locate the parent table
_PRIMARY_SCHEMA_SOURCE = textwrap.dedent("""\
	from typing import Annotated
	from vineland.truss.schema import TrussBase, Unique, MaxLen

	class Base(TrussBase):
		_table_order = ['crate']

	class Crate(Base):
		_natural_key = 'label'
		label: Annotated[str, Unique, MaxLen(80)]
		part: list["Part"]

	class Part(Base):
		_natural_key = 'name'
		name: Annotated[str, MaxLen(80)]
		crate: "Crate"
""")

# an extra schema with no tables that registers the !inventory tag and the
#   full set of hooks. the second data provider raises so the test can
#   confirm a broken provider is logged without preventing the server build.
#   the document hook reports on line 1 rather than line 0 so the test can
#   tell a requested line from the default
_HOOK_SCHEMA_SOURCE = textwrap.dedent("""\
	from vineland.truss.schema import Schema

	schema = Schema()
	KNOWN_ITEMS = {'widget': 10, 'gizmo': 25}
	schema.register_tag('!inventory', 'mapping')

	@schema.raw_parser
	def parse_line(line):
		stripped = line.strip()
		if not stripped or stripped.startswith('#') \\
			or stripped.startswith('---'):
			return None
		parts = stripped.split()
		if len(parts) == 2:
			return {'type': 'entry', 'name': parts[0], 'qty': parts[1]}
		return None

	@schema.data_provider('catalog')
	def load_catalog():
		return KNOWN_ITEMS

	@schema.data_provider('broken')
	def load_broken():
		raise RuntimeError('provider exploded')

	@schema.diagnostic_hook
	def check_entry(parsed, providers):
		if parsed['name'] not in providers.get('catalog', {}):
			return [{'message': f'{parsed["name"]!r} is not a known item',
				'severity': 'warning'}]
		return []

	@schema.document_diagnostic_hook
	def check_totals(all_parsed, providers):
		count = len(all_parsed)
		if count:
			return [{'message': f'{count} items', 'severity': 'info',
				'line': 1}]
		return []

	@schema.hover_hook
	def hover_entry(parsed, providers):
		price = providers.get('catalog', {}).get(parsed['name'])
		if price is None:
			return None
		return f"**{parsed['name']}** ${price} x {parsed['qty']}"

	@schema.code_action_hook
	def suggest_fix(line_idx, lines, providers):
		stripped = lines[line_idx].strip()
		if not stripped or stripped.startswith('#') \\
			or stripped.startswith('---'):
			return []
		name = stripped.split()[0]
		if name not in providers.get('catalog', {}):
			return [{'title': f'Remove unknown item {name!r}',
				'edits': [{'start_line': line_idx,
					'end_line': line_idx + 1, 'text': ''}]}]
		return []

	Base = schema.base()
""")

_INVENTORY_URI = 'file:///inventory.yaml'
_INVENTORY_DOC = textwrap.dedent("""\
	--- !inventory
	widget 5
	sprocket 1
""")

# the same inventory behind a leading comment, which must not disable the
#   hooks since the header is the first line that is not blank or a comment
_COMMENTED_URI = 'file:///commented.yaml'
_COMMENTED_DOC = textwrap.dedent("""\
	# stock as of monday
	--- !inventory
	widget 5
	sprocket 1
""")

# two primary-schema documents with different content so the per-document
#   raw trees can be told apart
_CRATE_A_URI = 'file:///crate_a.yaml'
_CRATE_A_DOC = textwrap.dedent("""\
	!document
	crate:
	- !crate
	  label: alpha
	  part:
	  - !part
	    name: bolt
""")

_CRATE_B_URI = 'file:///crate_b.yaml'
_CRATE_B_DOC = textwrap.dedent("""\
	!document
	crate:
	- !crate
	  label: beta
""")

# messages logged by the language server while the providers loaded
_PROVIDER_LOG: list[str] = []

# servers built on an import-string target, keyed by schema directory
_IMPORT_SERVERS: dict[str, PullDiagnosticServer] = {}

class _ListHandler(logging.Handler):
	"""
	Collect log messages so the test can check what the server reported
	while loading data providers.
	"""
	def __init__(self, sink):
		super().__init__(level=logging.WARNING)
		self.sink = sink

	def emit(self, record):
		self.sink.append(record.getMessage())

def _install_workspace(server):
	"""
	Give the server a workspace so the bare handlers can look up documents.
	pygls creates the workspace inside the initialize request, which never
	arrives when the handlers are called directly, so the test installs one
	the same way the protocol does.
	"""
	server.protocol._workspace = Workspace(None)

def _make_server(schema_dir):
	"""
	Build a language server from a primary table schema plus a hook schema
	loaded as an extra target, and record the provider log.
	"""
	schema_path = Path(schema_dir) / 'schema.py'
	schema_path.write_text(_PRIMARY_SCHEMA_SOURCE)
	hooks_path = Path(schema_dir) / 'hooks.py'
	hooks_path.write_text(_HOOK_SCHEMA_SOURCE)
	lsp_logger = logging.getLogger('vineland.truss.lsp')
	handler = _ListHandler(_PROVIDER_LOG)
	lsp_logger.addHandler(handler)
	try:
		server = PullDiagnosticServer('test-hooks', 'v1',
			target=str(schema_path), extras=[str(hooks_path)])
	finally:
		lsp_logger.removeHandler(handler)
	assert server.state.base is not None, 'schema failed to load'
	_install_workspace(server)
	return server

def _import_server(server):
	"""
	Build a second server over the same primary schema loaded through an
	import string rather than a file path, so the definition handler can be
	checked against a module that is registered in sys.modules.
	"""
	schema_dir = os.path.dirname(server.state.target)
	cached = _IMPORT_SERVERS.get(schema_dir)
	if cached is not None:
		return cached
	module_path = Path(schema_dir) / 'crate_schema.py'
	module_path.write_text(_PRIMARY_SCHEMA_SOURCE)
	if schema_dir not in sys.path:
		sys.path.insert(0, schema_dir)
	imported = PullDiagnosticServer('test-hooks-import', 'v1',
		target='crate_schema.Base')
	assert imported.state.base is not None, 'import target failed to load'
	_install_workspace(imported)
	_IMPORT_SERVERS[schema_dir] = imported
	return imported

def _parse(server, uri, source):
	"""
	Run the server parse step over a source string and return diagnostics.
	"""
	return server.parse(TextDocument(uri=uri, source=source)) or []

def _open(server, uri, text):
	"""
	Place a document in the workspace so the handlers can read it.
	"""
	server.workspace.put_text_document(types.TextDocumentItem(
		uri=uri, language_id='yaml', version=1, text=text))

def _at(uri, line, character=0):
	"""
	Build the document identifier and position most handler params share.
	"""
	return (types.TextDocumentIdentifier(uri=uri),
		types.Position(line=line, character=character))

def _hover(server, uri, line):
	ident, position = _at(uri, line)
	return hover_bare(server, types.HoverParams(
		text_document=ident, position=position))

def _code_actions(server, uri, line):
	return code_action_bare(server, types.CodeActionParams(
		text_document=types.TextDocumentIdentifier(uri=uri),
		range=types.Range(
			start=types.Position(line=line, character=0),
			end=types.Position(line=line, character=0)),
		context=types.CodeActionContext(diagnostics=[])))

def _definition(server, uri, line):
	ident, position = _at(uri, line)
	return definition_bare(server, types.DefinitionParams(
		text_document=ident, position=position))

def _source_line(source, prefix):
	"""
	Return the zero-based index of the first line of a schema source whose
	stripped text starts with the prefix, matching what the definition
	handler reports.
	"""
	for idx, line in enumerate(source.splitlines()):
		if line.strip().startswith(prefix):
			return idx
	raise AssertionError(f'no line starts with {prefix!r}')

def _messages(diagnostics):
	return [d.message for d in diagnostics]

def test_failing_data_provider_is_logged(server):
	"""
	A data provider that raises must be logged and skipped while the other
	providers still load and the server still builds.
	"""
	assert server.state.provider_data.get('catalog') == {
		'widget': 10, 'gizmo': 25}
	assert 'broken' not in server.state.provider_data
	assert any("'broken'" in m and 'provider exploded' in m
		for m in _PROVIDER_LOG), \
		f'expected the broken provider in the log, got {_PROVIDER_LOG}'

def test_line_diagnostic_hook_runs_through_parse(server):
	"""
	The per-line diagnostic hook of the extra schema must contribute to the
	diagnostics returned by server.parse for a document whose header carries
	the schema tag, positioned on the offending line.
	"""
	diagnostics = _parse(server, _INVENTORY_URI, _INVENTORY_DOC)
	unknown = [d for d in diagnostics if 'sprocket' in d.message]
	assert len(unknown) == 1, \
		f'expected one unknown item warning, got {_messages(diagnostics)}'
	assert unknown[0].severity == types.DiagnosticSeverity.Warning
	# sprocket is on line index 2 of _INVENTORY_DOC
	assert unknown[0].range.start.line == 2
	assert unknown[0].range.end.line == 2
	assert not any('widget' in m for m in _messages(diagnostics)), \
		'a known item must not be flagged'

def test_hooks_activate_after_leading_comment(server):
	"""
	A comment line before the tagged header must not disable the hooks, and
	the line diagnostics must follow the shifted line numbers.
	"""
	diagnostics = _parse(server, _COMMENTED_URI, _COMMENTED_DOC)
	unknown = [d for d in diagnostics if 'sprocket' in d.message]
	assert len(unknown) == 1, \
		f'hooks did not run behind a comment, got {_messages(diagnostics)}'
	# sprocket is on line index 3 of _COMMENTED_DOC
	assert unknown[0].range.start.line == 3

def test_document_diagnostic_hook_lands_on_requested_line(server):
	"""
	The document-level hook sees every parsed line at once and its output is
	placed on the line it asks for, with the severity it names.
	"""
	diagnostics = _parse(server, _INVENTORY_URI, _INVENTORY_DOC)
	totals = [d for d in diagnostics if d.message == '2 items']
	assert len(totals) == 1, \
		f'expected one document diagnostic, got {_messages(diagnostics)}'
	assert totals[0].severity == types.DiagnosticSeverity.Information
	assert totals[0].range.start.line == 1
	assert totals[0].range.end.line == 1

def test_hooks_do_not_run_on_primary_documents(server):
	"""
	A document tagged by the primary table schema carries none of the hook
	output, since its header does not name the hook schema tag.
	"""
	diagnostics = _parse(server, _CRATE_A_URI, _CRATE_A_DOC)
	assert not diagnostics, \
		f'expected a clean parse, got {_messages(diagnostics)}'

def test_hover_returns_markdown_for_known_entry(server):
	"""
	hover_bare returns Markdown from the hover hook on a line the parser
	recognizes and the provider knows, spanning that line, and None on the
	header, on an unknown item, and past the end of the document.
	"""
	_open(server, _INVENTORY_URI, _INVENTORY_DOC)
	hover = _hover(server, _INVENTORY_URI, 1)
	assert hover is not None, 'expected hover text for widget'
	contents = hover.contents
	assert isinstance(contents, types.MarkupContent)
	assert contents.kind == types.MarkupKind.Markdown
	assert contents.value == '**widget** $10 x 5'
	assert hover.range is not None
	assert hover.range.start.line == 1 and hover.range.end.line == 1
	assert _hover(server, _INVENTORY_URI, 0) is None, \
		'the header line has no hover'
	assert _hover(server, _INVENTORY_URI, 2) is None, \
		'an unknown item has no hover'
	assert _hover(server, _INVENTORY_URI, 50) is None, \
		'a line past the end has no hover'

def test_code_action_offers_quick_fix(server):
	"""
	code_action_bare turns the hook output into a QuickFix whose TextEdit
	covers the offending line from its start to the start of the next line,
	keyed by the document uri, and offers nothing on a known item.
	"""
	_open(server, _INVENTORY_URI, _INVENTORY_DOC)
	actions = _code_actions(server, _INVENTORY_URI, 2)
	assert len(actions) == 1, f'expected one action, got {actions}'
	action = actions[0]
	assert action.kind == types.CodeActionKind.QuickFix
	assert action.title == "Remove unknown item 'sprocket'"
	assert action.edit is not None and action.edit.changes is not None
	edits = action.edit.changes[_INVENTORY_URI]
	assert len(edits) == 1
	assert edits[0].new_text == ''
	assert edits[0].range == types.Range(
		start=types.Position(line=2, character=0),
		end=types.Position(line=3, character=0))
	assert _code_actions(server, _INVENTORY_URI, 1) == [], \
		'a known item needs no action'

def test_raw_tree_is_kept_per_document(server):
	"""
	The server keeps the last parsed raw tree for each document separately,
	so the completion and definition handlers read the tree of the document
	they serve rather than whichever document parsed last.
	"""
	assert not _parse(server, _CRATE_A_URI, _CRATE_A_DOC)
	assert not _parse(server, _CRATE_B_URI, _CRATE_B_DOC)
	raw_a = server.data_raw_for(_CRATE_A_URI)
	raw_b = server.data_raw_for(_CRATE_B_URI)
	assert raw_a is not None and raw_b is not None
	assert raw_a is not raw_b
	assert raw_a['crate'][0]['label'] == 'alpha'
	assert raw_b['crate'][0]['label'] == 'beta'
	assert server.data_raw_for('file:///never_parsed.yaml') is None

def test_tag_completions_list_every_table(server):
	"""
	A line ending in "- !" completes to one snippet per table other than the
	document wrapper, each replacing the typed "!" with a template that opens
	with the table tag.
	"""
	text = _CRATE_A_DOC + '- !'
	_open(server, _CRATE_A_URI, text)
	last_line = len(text.splitlines()) - 1
	ident, position = _at(_CRATE_A_URI, last_line, character=3)
	items = completions_bare(server, types.CompletionParams(
		text_document=ident, position=position))
	labels = sorted(item.label for item in items)
	assert labels == ['!crate', '!part'], f'unexpected labels {labels}'
	for item in items:
		edit = item.text_edit
		assert isinstance(edit, types.TextEdit)
		assert edit.new_text.startswith(item.label), \
			f'template for {item.label} starts with {edit.new_text!r}'
		assert edit.range.start == types.Position(
			line=last_line, character=2)
		assert item.kind == types.CompletionItemKind.Constructor

def test_definition_points_at_field_in_schema_source(server):
	"""
	definition_bare on a field line returns a Location in the schema source
	at the line that declares the field on the table containing the cursor,
	and None on a tag line. This uses a schema loaded through an import
	string, which is registered in sys.modules so inspect can find it.
	"""
	imported = _import_server(server)
	assert not _parse(imported, _CRATE_A_URI, _CRATE_A_DOC)
	_open(imported, _CRATE_A_URI, _CRATE_A_DOC)
	schema_dir = os.path.dirname(server.state.target)
	expected_uri = (Path(schema_dir) / 'crate_schema.py').as_uri()
	# line index 3 of _CRATE_A_DOC is the crate label
	location = _definition(imported, _CRATE_A_URI, 3)
	assert isinstance(location, types.Location), \
		f'expected a Location, got {location!r}'
	assert location.uri == expected_uri
	assert location.range.start.line == _source_line(
		_PRIMARY_SCHEMA_SOURCE, 'label:')
	# line index 6 is the nested part name, which lives on the other table
	location = _definition(imported, _CRATE_A_URI, 6)
	assert isinstance(location, types.Location)
	assert location.range.start.line == _source_line(
		_PRIMARY_SCHEMA_SOURCE, 'name:')
	assert _definition(imported, _CRATE_A_URI, 2) is None, \
		'a tag line has no definition'

def test_definition_works_for_path_target(server):
	"""
	The same definition lookup against the server built from a file path,
	which is how the editor normally loads a schema, must also resolve.
	"""
	assert not _parse(server, _CRATE_A_URI, _CRATE_A_DOC)
	_open(server, _CRATE_A_URI, _CRATE_A_DOC)
	location = _definition(server, _CRATE_A_URI, 3)
	assert isinstance(location, types.Location), \
		f'expected a Location, got {location!r}'
	assert location.uri == Path(server.state.target).as_uri()
	assert location.range.start.line == _source_line(
		_PRIMARY_SCHEMA_SOURCE, 'label:')

def _xfail_mark(fn):
	"""
	Return the xfail mark on a test function, or None, so the standalone
	runner honors the mark the way pytest would.
	"""
	for mark in getattr(fn, 'pytestmark', []):
		if mark.name == 'xfail':
			return mark
	return None

def _run_all():
	"""
	Run every test in this module against a single server instance.
	"""
	tests = [
		test_failing_data_provider_is_logged,
		test_line_diagnostic_hook_runs_through_parse,
		test_hooks_activate_after_leading_comment,
		test_document_diagnostic_hook_lands_on_requested_line,
		test_hooks_do_not_run_on_primary_documents,
		test_hover_returns_markdown_for_known_entry,
		test_code_action_offers_quick_fix,
		test_raw_tree_is_kept_per_document,
		test_tag_completions_list_every_table,
		test_definition_points_at_field_in_schema_source,
		test_definition_works_for_path_target,]
	with tempfile.TemporaryDirectory() as schema_dir:
		server: Any = _make_server(schema_dir)
		for fn in tests:
			logger.info(f'running {fn.__name__}...')
			mark = _xfail_mark(fn)
			if mark is None:
				fn(server)
				logger.info(f'  PASS: {fn.__name__}')
				continue
			try:
				fn(server)
			except Exception as exc:
				logger.info(f'  XFAIL: {fn.__name__}: {exc}')
				continue
			raise AssertionError(
				f'{fn.__name__} passed but is marked xfail: '
				f'{mark.kwargs.get("reason")}')
	logger.info('--- All tests passed ---')

if __name__ == '__main__':
	_run_all()
