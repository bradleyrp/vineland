#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

from .cli import cli_hook
# hook the CLI to runpy for this package
if __name__ == '__main__':
	cli_hook()
