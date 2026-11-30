#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Check that a project demonstrates every language server feature.

FEATURES lists the features a reference project must exercise. A project
describes, for each feature, a document and an edit that triggers it, and
run_feature_checks drives the language server handlers over the edited
text the way an editor would, then reports whether each expectation held.
The demo project and the ref/scaffold application are both checked against
the same list, so a feature added here fails the check for whichever of the
two does not yet demonstrate it.

A specification is a mapping with these keys:

- target: the primary schema, a path relative to the project or an import
  string such as myapp.models.Base
- extras: further targets, in the same form
- checks: a mapping from each name in FEATURES to one check
- skip: an optional mapping from the name of a feature the project has no
  use for to the reason, such as reference_diagnostic in a schema without
  join tables

Each check names a file relative to the project and an expected substring,
and may give replace, a pair of old and new text applied once to the file,
or append, text added to its end. line is a substring that locates the line
for hover, code action, completion, and definition requests, and for a
completion the cursor sits at the end of that line. A diagnostic check whose
edit introduces the problem also asserts that the unedited file does not
carry the expected message, so the check fails if the problem was already
there.

Run with python -m vineland.truss.lspcheck SPEC.json ROOT to print the
results as JSON, for a project whose package lives in another environment.
"""

import json
import sys
from pathlib import Path
from typing import Any

# feature names mapped to the request that exercises each one
FEATURES = {
	'key_diagnostic': 'diagnostic',
	'tag_diagnostic': 'diagnostic',
	'unique_diagnostic': 'diagnostic',
	'reference_diagnostic': 'diagnostic',
	'hook_diagnostic': 'diagnostic',
	'document_hook_diagnostic': 'diagnostic',
	'settings_key_diagnostic': 'diagnostic',
	'tag_completion': 'completion',
	'value_completion': 'completion',
	'definition': 'definition',
	'hover': 'hover',
	'code_action': 'code_action',
}

def _edited(text: str, check: dict[str, Any]) -> str:
	"""
	Apply the replace or append edit of a check to the text of its file.
	Raises ValueError when the text to replace does not occur exactly once.
	"""
	if 'replace' in check:
		old, new = check['replace']
		if text.count(old) != 1:
			raise ValueError(
				f'{check["file"]}: {old!r} occurs {text.count(old)} times')
		text = text.replace(old, new)
	if 'append' in check:
		text = text + check['append']
	return text

def _line_index(text: str, check: dict[str, Any]) -> int:
	"""
	Return the index of the first line of text that equals check['line']
	apart from its indentation, or failing that the first line that
	contains it, so a bare "- !" finds the appended line before a line such
	as "- !author". Trailing spaces count, since a value completion needs
	the cursor after the space that follows the key.
	"""
	lines = text.splitlines()
	for idx, line in enumerate(lines):
		if line.lstrip() == check['line'].lstrip():
			return idx
	for idx, line in enumerate(lines):
		if check['line'] in line:
			return idx
	raise ValueError(f'{check["file"]}: no line contains {check["line"]!r}')

def _make_server(spec: dict[str, Any], root: Path) -> Any:
	"""
	Build a language server for the targets of a specification, resolving
	path targets against the project root.
	"""
	from pygls.workspace import Workspace
	from vineland.truss.lsp import PullDiagnosticServer
	def resolve(target: str) -> str:
		if target.endswith('.py'):
			return str(root / target)
		return target
	server = PullDiagnosticServer('lspcheck', 'v1',
		target=resolve(spec['target']),
		extras=[resolve(t) for t in spec.get('extras', [])])
	if server.state.base is None:
		raise RuntimeError(f'cannot load target {spec["target"]!r}')
	# pygls makes the workspace during the initialize request, which never
	#   arrives when the handlers are called directly
	server.protocol._workspace = Workspace(None)
	return server

def _diagnostics(server: Any, uri: str, text: str) -> list[str]:
	from pygls.workspace import TextDocument
	found = server.parse(TextDocument(uri=uri, source=text)) or []
	return [d.message for d in found]

def _run_check(server: Any, root: Path, name: str,
		check: dict[str, Any]) -> tuple[bool, str]:
	"""
	Run one check and return whether it held with a short description of
	what the server returned.
	"""
	from vineland.truss.lsp import types
	from vineland.truss.lsp import hover_bare, code_action_bare
	from vineland.truss.lsp import completions_bare, definition_bare
	kind = FEATURES[name]
	path = root / check['file']
	original = path.read_text()
	text = _edited(original, check)
	uri = path.as_uri()
	expect = check['expect']
	if kind == 'diagnostic':
		if 'replace' in check or 'append' in check:
			before = _diagnostics(server, uri, original)
			if any(expect in m for m in before):
				return False, f'present before the edit: {before}'
		messages = _diagnostics(server, uri, text)
		return any(expect in m for m in messages), str(messages)
	server.workspace.put_text_document(types.TextDocumentItem(
		uri=uri, language_id='yaml', version=1, text=text))
	# the completion and definition handlers read the parsed tree
	_diagnostics(server, uri, text)
	line_idx = _line_index(text, check)
	ident = types.TextDocumentIdentifier(uri=uri)
	end = len(text.splitlines()[line_idx])
	position = types.Position(line=line_idx, character=end)
	if kind == 'hover':
		result = hover_bare(server, types.HoverParams(
			text_document=ident, position=position))
		# the hover handler always returns Markdown content
		value = getattr(getattr(result, 'contents', None), 'value', '')
		return expect in value, repr(value)
	if kind == 'code_action':
		actions = code_action_bare(server, types.CodeActionParams(
			text_document=ident,
			range=types.Range(start=position, end=position),
			context=types.CodeActionContext(diagnostics=[])))
		titles = [a.title for a in actions or []]
		return any(expect in t for t in titles), str(titles)
	if kind == 'completion':
		items = completions_bare(server, types.CompletionParams(
			text_document=ident, position=position))
		labels = [item.label for item in items or []]
		return expect in labels, str(labels)
	location = definition_bare(server, types.DefinitionParams(
		text_document=ident, position=position))
	where = getattr(location, 'uri', '') or ''
	return expect in where, repr(where)

def run_feature_checks(spec: dict[str, Any],
		root: Path | str) -> dict[str, tuple[bool, str]]:
	"""
	Run every check in a specification against the project at root and
	return the result of each feature keyed by name. A feature in FEATURES
	without a check, and a check for a name not in FEATURES, are reported as
	failures. A feature the specification skips with a reason is reported as
	holding, with the reason in its description. A skip without a reason, for
	a feature that also has a check, or for a name not in FEATURES is a
	failure.
	"""
	root = Path(root).resolve()
	server = _make_server(spec, root)
	checks = spec.get('checks', {})
	skip = spec.get('skip', {})
	results: dict[str, tuple[bool, str]] = {}
	for name in FEATURES:
		if name in skip:
			if name in checks:
				results[name] = (False, 'both skipped and checked')
			elif not isinstance(skip[name], str) or not skip[name].strip():
				results[name] = (False, 'skipped without a reason')
			else:
				results[name] = (True, f'skipped: {skip[name]}')
			continue
		if name not in checks:
			results[name] = (False, 'no check in the specification')
			continue
		try:
			results[name] = _run_check(server, root, name, checks[name])
		except Exception as exc:
			results[name] = (False, f'{type(exc).__name__}: {exc}')
	for name in [*checks, *skip]:
		if name not in FEATURES:
			results[name] = (False, 'not a feature in FEATURES')
	return results

def format_failures(results: dict[str, tuple[bool, str]]) -> str:
	"""
	Return one line per failed feature, or an empty string when all held.
	"""
	return '\n'.join(f'{name}: {detail}'
		for name, (ok, detail) in results.items() if not ok)

if __name__ == '__main__':
	spec_fn, root_dn = sys.argv[1:3]
	spec = json.loads(Path(spec_fn).read_text())
	print(json.dumps(run_feature_checks(spec, root_dn)))
