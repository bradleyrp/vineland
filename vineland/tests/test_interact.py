#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import re
import pprint
import ast
import unittest
from io import StringIO
from contextlib import redirect_stdout
from vineland.interact import diff_code

eg_v01_before = """\
a = 1
"""

eg_v01_after = """\
a = 2
b = 2
"""

eg_v02_after = """\
a = 1
b = 2
"""

# DEV note that E101 is triggered with spaces in multiline strings so we
#   remove whitespace to sidestep the problem
eg_v02_after_dump = """
("Module(body=[Assign(targets=[Name(id='last_lineno', ctx=Store())], "
 "value=Constant(value=1)), Assign(targets=[Name(id='b', ctx=Store())], "
 'value=Constant(value=2))])')
"""

def remove_whitespace(s):
	return re.sub(r'[\s\n]+','',s)

class ReExecGo(unittest.TestCase):
	"""
	Test the use of debugger features in which we execute a script again.
	"""

	def test_rexec_go(self):
		"""
		The vineland "vv interact <script>" function will inject a "go" command
		that will reread and rerun the script. We cannot easily test this
		functionality without mocking up the execution of the command and the
		rereading of the script. Similarly it is difficult to test interactive
		tools without mocking the use of `code.interact`. Hence we omit testing.
		"""
		return

	def test_reexec_changes(self):
		"""
		Confirm that we can re-execute a script.
		"""
		with redirect_stdout(StringIO()):
			ns = {}
			diff_code(
				code_before=eg_v01_before,
				code_after=eg_v01_after,
				namespace=ns)
			self.assertEqual(ns['a'],2)
			self.assertEqual(ns['b'],2)

	def test_reexec_changes_diff(self):
		"""
		Inspect specific changes to a script we are reexecuting.
		This test specifically confirms that we are substiting a line with a
		last_lineno placeholder rather than reexecuting it.
		"""
		with redirect_stdout(StringIO()):
			ns = {}
			diff = diff_code(
				code_before=eg_v01_before,
				code_after=eg_v02_after,
				namespace=ns,
				debug=True)
			code_s = ast.dump(ast.parse(diff['code']))
			self.assertEqual(
				remove_whitespace(eg_v02_after_dump),
				remove_whitespace(pprint.pformat(code_s)))
