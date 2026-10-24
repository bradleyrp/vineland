#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# pylint: disable=duplicate-code

"""
End-to-end tests for the language server parse boundary.

These drive PullDiagnosticServer.parse, the same entry point the editor calls,
so they exercise the full pipeline: YAML load, catalog, schema validation, and
the database insertion step. Unit tests over collect_errors alone cannot catch
regressions in the insertion path or in how diagnostics are surfaced, which is
where the datetime coercion bug and the unrecognized tag bug both lived.

This module registers a truss schema, which conflicts with the other schema
tests in the same process, so it is excluded from direct collection in conftest
and run in a subprocess by test_parse_lsp.py. Run it standalone with
python -m vineland.truss.tests.test_lsp_parse.
"""

import os
import json
import logging
import textwrap
import tempfile
from pathlib import Path

from vineland.truss.lsp import PullDiagnosticServer
from vineland.truss.lsp import types
from vineland.truss.jsonschema import generate_json_schema
from pygls.workspace import TextDocument

logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

# a primary schema with a datetime field, written to a file so the server
#   imports it the same way it imports a real project schema
_SCHEMA_SOURCE = textwrap.dedent("""\
	import datetime as dt
	from typing import Annotated
	from vineland.truss.schema import TrussBase, Unique, MaxLen

	class Base(TrussBase):
		_table_order = ['event']

	class Event(Base):
		_natural_key = 'message'
		message: Annotated[str, Unique, MaxLen(200)]
		created_at: dt.datetime | None = None
		note: list["Note"]

	class Note(Base):
		_natural_key = 'text'
		text: Annotated[str, MaxLen(200)]
		event: "Event"
""")

# an extra schema loaded alongside the primary, as the language server does with
#   -e targets. its tag !eventlog is deliberately a superset of the primary tag
#   !event so the test also covers substring-vs-exact tag matching
_EXTRA_SCHEMA_SOURCE = textwrap.dedent("""\
	from typing import Annotated
	from vineland.truss.schema import TrussBase, Unique, MaxLen

	class Base(TrussBase):
		_table_order = ['eventlog']

	class Eventlog(Base):
		_natural_key = 'name'
		name: Annotated[str, Unique, MaxLen(200)]
""")

_VALID_DOC = textwrap.dedent("""\
	!document
	event:
	- !event
	  message: server started
	  created_at: '2025-10-30 10:48:56'
""")

_BAD_TAG_DOC = textwrap.dedent("""\
	!document
	event:
	- !eventt
	  message: server started
	  created_at: '2025-10-30 10:48:56'
""")

_MISSING_KEY_DOC = textwrap.dedent("""\
	!document
	event:
	- !event
	  created_at: '2025-10-30 10:48:56'
""")

# a document tagged by the extra schema, mirroring how a real project opens a
#   data file whose root tag belongs to a -e target rather than the primary
_EXTRA_TAG_DOC = textwrap.dedent("""\
	!document
	eventlog:
	- !eventlog
	  name: boot
""")

_UNKNOWN_TAG_DOC = textwrap.dedent("""\
	!document
	eventlog:
	- !nosuchtag
	  name: boot
""")

# a nested note is missing its required text, so the note fails to construct and
#   its parent event and the document fail as cascades referencing the resulting
#   placeholder
_CASCADE_DOC = textwrap.dedent("""\
	!document
	event:
	- !event
	  message: launch
	  note:
	  - !note
	    event: launch
""")

def _make_server(schema_dir):
	"""
	Build a language server with a primary datetime schema plus an extra schema,
	matching the multi-target setup the editor uses.
	"""
	schema_path = Path(schema_dir) / 'schema.py'
	schema_path.write_text(_SCHEMA_SOURCE)
	extra_path = Path(schema_dir) / 'extra.py'
	extra_path.write_text(_EXTRA_SCHEMA_SOURCE)
	server = PullDiagnosticServer('test-parse', 'v1',
		target=str(schema_path), extras=[str(extra_path)])
	assert server.state.base is not None, 'schema failed to load'
	return server

def _tag_errors(diagnostics):
	"""
	Return the messages of diagnostics that report an unrecognized tag.
	"""
	return [d.message for d in diagnostics
		if 'unrecognized tag' in d.message]

def _parse(server, source):
	"""
	Run the server parse step over a source string and return diagnostics.
	"""
	doc = TextDocument(uri='file:///doc.yaml', source=source)
	return server.parse(doc) or []

def test_valid_datetime_document_has_no_diagnostics(server):
	"""
	A document with a quoted datetime string must validate cleanly. This guards
	the datetime coercion: before the fix the insertion step raised because the
	string was never coerced to a datetime, which surfaced as a diagnostic.
	"""
	diagnostics = _parse(server, _VALID_DOC)
	assert not diagnostics, \
		f'expected no diagnostics, got {[d.message for d in diagnostics]}'

def test_unrecognized_tag_is_reported(server):
	"""
	A misspelled tag must produce an error diagnostic naming the unrecognized
	tag. Before the fix the server suppressed the resulting cascade error and
	reported nothing.

	The diagnostic must also point at the tag's own line even though that node
	was never constructed into an object. This exercises the shared raw-tree
	positioning: a line-0 fallback would mean the position was not located.
	"""
	diagnostics = _parse(server, _BAD_TAG_DOC)
	tagged = [d for d in diagnostics
		if d.severity == types.DiagnosticSeverity.Error
		and 'unrecognized tag' in d.message and '!eventt' in d.message]
	messages = [d.message for d in diagnostics]
	assert tagged, f'expected an unrecognized tag error, got {messages}'
	# !eventt is on line index 2 of _BAD_TAG_DOC
	assert tagged[0].range.start.line == 2, \
		f'tag error should point at the tag line, got {tagged[0].range}'

def test_missing_required_key_is_reported(server):
	"""
	A recognized tag missing a required key must still be reported, confirming
	the schema validation path continues to run alongside tag checking.
	"""
	diagnostics = _parse(server, _MISSING_KEY_DOC)
	assert any('message' in d.message for d in diagnostics), \
		f'expected a missing key error, got {[d.message for d in diagnostics]}'

def test_extra_schema_tag_not_flagged(server):
	"""
	A document tagged by an extra schema must not be reported as an unrecognized
	tag. This guards the multi-schema tag universe: before the fix the validator
	only knew the primary base's tags, so !eventlog was flagged on every extra
	schema data file. The tag is also a superset of the primary tag !event,
	confirming exact rather than substring tag matching.
	"""
	diagnostics = _parse(server, _EXTRA_TAG_DOC)
	assert not _tag_errors(diagnostics), \
		f'extra schema tag was wrongly flagged: {_tag_errors(diagnostics)}'

def test_unknown_tag_still_flagged_with_extras(server):
	"""
	A genuinely unknown tag must still be reported even when extra schemas are
	loaded, confirming the multi-schema fix widened the tag universe rather than
	disabling tag checking.
	"""
	diagnostics = _parse(server, _UNKNOWN_TAG_DOC)
	assert any('!nosuchtag' in m for m in _tag_errors(diagnostics)), \
		f'expected !nosuchtag to be flagged, got {_tag_errors(diagnostics)}'

def test_child_failure_reports_only_leaf(server):
	"""
	When a nested child fails to construct, only the child's own error is
	reported, not the cascade failures on its ancestors. This guards the
	type-based cascade suppression: the ancestor errors are recognized by the
	un-constructed child in their data rather than by matching SQLAlchemy or
	ruamel exception text, so the check must not leak a raw internal message
	such as one mentioning _sa_instance_state.
	"""
	diagnostics = _parse(server, _CASCADE_DOC)
	messages = [d.message for d in diagnostics]
	assert any('missing key: text' in m for m in messages), \
		f'expected the leaf note error, got {messages}'
	leaked = [m for m in messages
		if '_sa_instance_state' in m or 'has no attribute' in m]
	assert not leaked, f'cascade error leaked to the editor: {leaked}'

def _write_artifact(server, obj, mtime_bump):
	"""
	Write the given object as the sibling .truss-schema.json and force its
	modification time forward so the drift cache, which is keyed by mtime,
	recomputes.
	"""
	schema_dir = os.path.dirname(server.state.target)
	artifact = os.path.join(schema_dir, '.truss-schema.json')
	with open(artifact, 'w') as fp:
		json.dump(obj, fp, indent='\t')
	stat = os.stat(artifact)
	os.utime(artifact, (stat.st_atime, stat.st_mtime + mtime_bump))
	return artifact

def test_stale_json_schema_artifact_is_flagged(server):
	"""
	When the generated .truss-schema.json no longer matches the live schema,
	the server must surface a drift warning, both from the state method and as
	a diagnostic at the top of the document. A matching artifact must not warn,
	and regenerating must clear the warning.
	"""
	fresh = generate_json_schema(server.state.base, title='sandbox')
	artifact = _write_artifact(server, fresh, 100)
	try:
		assert server.state.schema_artifact_drift() is None, \
			'a matching artifact must not report drift'
		# a valid document under a matching artifact carries no drift warning
		clean = _parse(server, _VALID_DOC)
		assert not any('out of date' in d.message for d in clean), \
			'matching artifact should not warn on a parsed document'
		# make the artifact stale relative to the live schema
		stale = json.loads(json.dumps(fresh))
		stale['_stale_marker'] = True
		_write_artifact(server, stale, 200)
		assert server.state.schema_artifact_drift(), \
			'a stale artifact must report drift'
		warned = _parse(server, _VALID_DOC)
		drift = [d for d in warned if 'out of date' in d.message]
		assert len(drift) == 1 and \
			drift[0].severity == types.DiagnosticSeverity.Warning, \
			f'expected one drift warning, got {[d.message for d in warned]}'
		# regenerating the artifact clears the warning
		_write_artifact(server, fresh, 300)
		assert server.state.schema_artifact_drift() is None, \
			'regenerating the artifact must clear the drift warning'
	finally:
		if os.path.exists(artifact):
			os.remove(artifact)

# a document whose root is one tagged row of the extra schema, as a settings
#   file is, with a misspelled required key
_EXTRA_ROOT_BAD_KEY_DOC = textwrap.dedent("""\
	# a leading comment does not hide the header tag
	!eventlog
	nmae: boot
""")

_EXTRA_ROOT_DOC = textwrap.dedent("""\
	!eventlog
	name: boot
""")

def test_extra_root_document_keys_are_checked(server):
	"""
	A document rooted in a table of an extra schema is validated against that
	schema. Before this the primary YAML instance parsed the unregistered tag
	without constructing it, so a misspelled key went unreported. No JSON
	Schema describes a tagged root, so the keys are reported even when the
	server defers primary keys to LSP-yaml.
	"""
	assert not _parse(server, _EXTRA_ROOT_DOC)
	saved = server.report_schema_keys
	try:
		for flag in (True, False):
			server.report_schema_keys = flag
			messages = [d.message for d in
				_parse(server, _EXTRA_ROOT_BAD_KEY_DOC)]
			assert 'missing key: name' in messages, (flag, messages)
			assert 'invalid key: nmae' in messages, (flag, messages)
	finally:
		server.report_schema_keys = saved
	# a primary document is not routed to the extra schema
	assert not _parse(server, _VALID_DOC)

def _run_all():
	"""
	Run every test in this module against a single server instance.
	"""
	tests = [
		test_valid_datetime_document_has_no_diagnostics,
		test_unrecognized_tag_is_reported,
		test_missing_required_key_is_reported,
		test_extra_schema_tag_not_flagged,
		test_unknown_tag_still_flagged_with_extras,
		test_child_failure_reports_only_leaf,
		test_stale_json_schema_artifact_is_flagged,
		test_extra_root_document_keys_are_checked,]
	with tempfile.TemporaryDirectory() as schema_dir:
		server = _make_server(schema_dir)
		for fn in tests:
			logger.info(f'running {fn.__name__}...')
			fn(server)
			logger.info(f'  PASS: {fn.__name__}')
	logger.info('--- All tests passed ---')

if __name__ == '__main__':
	_run_all()
