#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

import os
from tempfile import NamedTemporaryFile as StdNamedTemporaryFile
import platform
from pathlib import Path
from contextlib import contextmanager
from oslo_concurrency.lockutils import external_lock
import logging

logging.basicConfig()
logger = logging.getLogger(__name__)

@contextmanager
def NamedTemporaryFile(
	mode: str = "w+",
	suffix: str = "",
	prefix: str = "tmpfile_",
	delete: bool = False):
	"""
	Get a temporary file in memory if using Linux.
	"""

	system = platform.system()
	if system == "Linux":
		dir_path = Path("/dev/shm")
		if not dir_path.is_dir() or not os.access(dir_path, os.W_OK):
			dir_path = None
	elif system == "Darwin":
		dir_path = None
	else:
		dir_path = None

	logger = logging.getLogger(__name__)
	logging.basicConfig(level=logging.DEBUG)
	logger.info(f"temporary path is {dir_path}")

	with StdNamedTemporaryFile(
		mode=mode,
		suffix=suffix,
		prefix=prefix,
		dir=dir_path,
		delete=False,
		) as tf:
		path = Path(tf.name)
		try:
			yield tf
		finally:
			# note that you have to close the file before you can use it for
			#   something else even when delete is true, or it will be blank
			if delete:
				try:
					path.unlink()
				except FileNotFoundError:
					pass

class DataStore:

	def __init__(self,path,mode='r',*,
		lock_clear=True,verbose=False,timeout=5.0,
		**kwargs):
		"""
		Generic context manager for using a write lock when working with a file
		via the `open` context manager.
		"""
		# note that we previously used @contextmanger on an open method but
		#   this required awkward syntax, namely: DataStore(path).open('w')
		self.mode = mode
		self.kwargs = kwargs
		resolved = Path(path).resolve()
		self.dn = os.path.dirname(resolved)
		self.fn = os.path.basename(resolved)
		self.timeout = timeout
		self.path = os.path.join(self.dn,self.fn)
		self.lock_name = f'.{self.fn}.lock'
		self.path_lock = os.path.join(self.dn,self.lock_name)
		self.lock_clear = lock_clear
		self.verbose = verbose
		self.log_level_prev = logger.level
		if self.verbose:
			self.log_level_prev = logger.level
			logger.setLevel(logging.INFO)
			logger.info(f'path_lock={self.path_lock}')
		print(f'path_lock={self.path_lock}')

	def __enter__(self):
		self.lock = external_lock(self.lock_name,lock_path=self.dn)
		got_lock = self.lock.acquire(max_delay=1.0,timeout=self.timeout)
		if not got_lock:
			err = f'failed to get a lock for {self.path}'
			logger.error(err)
			raise Exception(err)
		self.fp = open(self.path,mode=self.mode,**self.kwargs)
		return self.fp

	def __exit__(self, exc_type, _exc_val, exc_tb):
		self.fp.close()
		if self.lock_clear and os.path.isfile(self.lock.path):
			os.remove(self.lock.path)
		if self.verbose:
			logging.basicConfig(level=self.log_level_prev)
		return False
