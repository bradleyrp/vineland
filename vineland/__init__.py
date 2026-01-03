#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# features: interactive
from .interact import interact
from .interact import debugger_click

__all__ = [
	# features: interact
	'interact',
	'debugger_click',
]

import logging
# make logging available everywhere
logging.basicConfig()
