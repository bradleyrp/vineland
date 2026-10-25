#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Rename a project cloned from the ref/scaffold branch.

The scaffold names its package, settings directory, settings tag, command,
and environment prefix after the placeholder myapp. rename_app replaces the
placeholder in three forms, lower case as in myapp and .myapp, capitalized
as in MyappConfig, and upper case as in MYAPP_MAX_ROWS, in the contents and
the paths of the project files.
"""

import keyword
import re
import subprocess
from pathlib import Path

PLACEHOLDER = 'myapp'

# directories that hold installed or generated files, which a new install
#   and "make editor" rebuild under the new name
_SKIP_DIRS = {'.git', '.venv', '__pycache__', 'build', 'dist', '.helix'}

def _forms(name):
	"""
	Return the lower, capitalized, and upper case forms of a name, where the
	capitalized form joins the words between underscores, so lab_notes gives
	lab_notes, LabNotes, and LAB_NOTES.
	"""
	camel = ''.join(part.capitalize() for part in name.split('_'))
	return name, camel, name.upper()

def _check_name(name):
	"""
	Raise ValueError unless name can serve as a package, command, and
	settings directory name.
	"""
	if not re.fullmatch(r'[a-z][a-z0-9_]*', name):
		raise ValueError(f'{name!r} must start with a lower case letter and '
			'hold only lower case letters, digits, and underscores, since it '
			'names a Python package')
	if keyword.iskeyword(name) or name in ('vineland', 'test', 'tests'):
		raise ValueError(f'{name!r} is reserved')

def _project_files(root):
	"""
	Return the files to rewrite, relative to root. In a git work tree these
	are the tracked files and the untracked files git does not ignore, and
	otherwise every file outside the installed and generated directories.
	"""
	result = subprocess.run(
		['git', '-C', str(root), 'ls-files', '--cached', '--others',
			'--exclude-standard', '-z'],
		capture_output=True, text=True)
	if result.returncode == 0:
		names = [n for n in result.stdout.split('\0') if n]
		return [Path(n) for n in names if (root / n).is_file()]
	files = []
	for path in root.rglob('*'):
		rel = path.relative_to(root)
		if any(part in _SKIP_DIRS or part.endswith('.egg-info')
				for part in rel.parts):
			continue
		if path.is_file():
			files.append(rel)
	return files

def _plan_moves(root, files, pattern, swap):
	"""
	Return (path, target) pairs for every file or directory below root whose
	own name matches pattern, deepest first so a directory moves after the
	paths inside it. Raises ValueError when a target already exists, before
	anything has changed.
	"""
	found = set()
	for rel in files:
		for depth in range(1, len(rel.parts) + 1):
			part = Path(*rel.parts[:depth])
			if pattern.search(part.name):
				found.add(part)
	moves = []
	for rel in sorted(found, key=lambda p: (-len(p.parts), str(p))):
		target = rel.parent / swap(rel.name)
		if (root / target).exists():
			raise ValueError(f'{target} already exists')
		moves.append((rel, target))
	return moves

def rename_app(root, new, old=PLACEHOLDER, dry_run=False):
	"""
	Replace the name old with new in the project at root and return a list
	of (kind, detail) pairs describing each change, where kind is "edit" or
	"move". With dry_run the changes are listed but not made. Raises
	ValueError for an invalid name, when old does not appear in any path,
	and when a renamed path already exists.
	"""
	root = Path(root).expanduser().resolve()
	_check_name(new)
	if new == old:
		raise ValueError(f'the project is already named {old!r}')
	pairs = list(zip(_forms(old), _forms(new)))
	pattern = re.compile('|'.join(re.escape(o) for o, _ in pairs))
	table = dict(pairs)
	def swap(text):
		return pattern.sub(lambda m: table[m.group(0)], text)
	files = _project_files(root)
	moves = _plan_moves(root, files, pattern, swap)
	if not moves:
		raise ValueError(f'no path in {root} holds the name {old!r}')
	changes = []
	for rel in files:
		path = root / rel
		try:
			text = path.read_text()
		except UnicodeDecodeError:
			continue
		count = len(pattern.findall(text))
		if count:
			changes.append(('edit', f'{rel}: {count} replacements'))
			if not dry_run:
				path.write_text(swap(text))
	for rel, target in moves:
		changes.append(('move', f'{rel} -> {target}'))
		if not dry_run:
			(root / rel).rename(root / target)
	return changes
