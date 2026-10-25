#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

"""
Application helpers for programs that keep their settings and data in truss
documents.

An application named "myapp" keeps its settings in .myapp/settings.yaml at
the root of a project, or in ~/.config/myapp/settings.yaml when it runs
outside a project. find_app_root locates the project from the working
directory, load_app_settings resolves the layered settings for it, and
load_workspace reads the data documents in a directory of the project.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

def find_app_root(app_name: str,
		start: Path | str | None = None) -> Path | None:
	"""
	Return the nearest directory at or above start that holds a .{app_name}
	directory. The search starts from the working directory when start is
	omitted. Returns None when no such directory exists, in which case the
	global settings in ~/.config/{app_name} apply.
	"""
	here = Path(start if start is not None else Path.cwd())
	here = here.expanduser().resolve()
	for path in (here, *here.parents):
		if (path / f'.{app_name}').is_dir():
			return path
	return None

@dataclass
class AppSettings:
	"""
	The resolved settings of an application together with where they came
	from. settings is an instance of the settings model. root is the project
	directory, or None outside a project. path is the settings file that
	applies, which may not exist, in which case only the defaults,
	environment, and command line layers contributed.
	"""
	app_name: str
	settings: Any
	root: Path | None
	path: Path

	def resolve_path(self, value: Path | str) -> Path:
		"""
		Return value as an absolute path. A relative path resolves against the
		project root, or against the working directory outside a project, so
		a setting such as workspace: data names the same directory from any
		subdirectory of the project.
		"""
		path = Path(value).expanduser()
		if path.is_absolute():
			return path
		return Path(self.root if self.root is not None else Path.cwd()) / path

def load_app_settings(app_name: str, base: Any, model: Any, *,
		defaults: dict[str, Any] | None = None,
		cli: dict[str, Any] | None = None,
		start: Path | str | None = None) -> AppSettings:
	"""
	Find the project root from start and resolve the settings model for it
	with resolve_settings, so the layers are, from low to high precedence,
	defaults, the settings file, {APP_NAME}_{FIELD} environment variables,
	and cli. None values in cli are skipped, so unset command line options
	can be passed through unchanged.
	"""
	from vineland.truss.settings import get_config_path, resolve_settings
	root = find_app_root(app_name, start)
	settings = resolve_settings(app_name, base, model,
		defaults=defaults, cli=cli, local_root=root)
	path = get_config_path(app_name, local_root=root)
	return AppSettings(app_name=app_name, settings=settings, root=root,
		path=path)

def ensure_truss_document(base: Any) -> None:
	"""
	Call make_truss_document on base unless it has already been called, so
	code that loads documents can prepare the base without tracking whether
	another caller did so first.
	"""
	from vineland.truss.truss import make_truss_document
	if hasattr(base, '_finalize'):
		base._finalize()
	real = getattr(base, '_real_base', None) or base
	if 'document' not in real.__tables__:
		make_truss_document(base)

@dataclass
class Workspace:
	"""
	The truss documents loaded from a directory. documents holds pairs of
	file path and loaded root object, in sorted file order.
	"""
	directory: Path
	documents: list[tuple[Path, Any]] = field(default_factory=list)

	def rows(self, table: str) -> list[Any]:
		"""
		Return the top-level rows of the named table across every document,
		in file order and then document order.
		"""
		result: list[Any] = []
		for _, doc in self.documents:
			result.extend(getattr(doc, table, None) or [])
		return result

	def links(self, table: str) -> list[dict[str, Any]]:
		"""
		Return the rows of a join table as mappings from each linked table to
		the value that names its row, such as {'article': 'Using DSLs', 'tag':
		'python'}. A join row refers to the rows it links by their natural
		keys, which resolve to ids only when the rows are inserted in a
		database, so a loaded document carries the names rather than the
		linked objects.
		"""
		result: list[dict[str, Any]] = []
		for row in self.rows(table):
			link = dict(getattr(row, '_pending_refs', None) or {})
			for name, (column, _) in getattr(
					type(row), '_fk_targets', {}).items():
				value = getattr(row, column, None)
				if name not in link and value is not None:
					link[name] = value
			result.append(link)
		return result

def load_workspace(base: Any, directory: Path | str, *,
		pattern: str = '*.yaml') -> Workspace:
	"""
	Load every file in directory that matches pattern as a truss document of
	base. Raises ValueError naming the file and every missing key, invalid
	key, and unrecognized tag in it. A directory that does not exist raises
	FileNotFoundError, so a misspelled workspace setting is not read as an
	empty workspace.
	"""
	from vineland.truss.schema import truss_load
	directory = Path(directory)
	if not directory.is_dir():
		raise FileNotFoundError(f'no workspace directory at {directory}')
	ensure_truss_document(base)
	workspace = Workspace(directory=directory)
	for fn in sorted(directory.glob(pattern)):
		try:
			doc = truss_load(str(fn), base)
		except ValueError as exc:
			raise ValueError(f'{fn}: {exc}') from None
		workspace.documents.append((fn, doc))
	return workspace
