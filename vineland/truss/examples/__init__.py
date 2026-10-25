import os
import shutil
from pathlib import Path

def make_example_sandbox(mwe_file, yaml_text, path):
	"""
	Generate an LSP sandbox from an MWE file. Copies the MWE as schema.py,
	writes data.yaml, and generates editor configs via make_sandbox.
	"""
	from vineland.truss.lsp import make_sandbox
	path = str(Path(path).expanduser().resolve())
	os.makedirs(path, exist_ok=True)
	shutil.copy2(mwe_file, os.path.join(path, 'schema.py'))
	with open(os.path.join(path, 'data.yaml'), 'w') as fp:
		fp.write(yaml_text)
	make_sandbox(path=path)
	print(f'sandbox ready at: {path}')
	print(f'  nvim -u {path}/nvim-lsp.lua {path}/data.yaml')
	print(f'  vv truss nvim {path}/data.yaml')
	print(f'  make -C {path} subl')
	print(f'  make -C {path} hx')

def parse_sandbox_arg():
	"""
	Check sys.argv for --sandbox <path>. Returns the path or None.
	"""
	import sys
	if '--sandbox' in sys.argv:
		idx = sys.argv.index('--sandbox')
		if idx + 1 < len(sys.argv):
			return sys.argv[idx + 1]
		print('error: --sandbox requires a path argument')
		sys.exit(1)
	return None
