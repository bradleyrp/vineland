#!/usr/bin/env python
# vim: noet:ts=4:sts=4:sw=4

# truss configuration for sublime project to implement LSP
subl_conf_def = {
	'folders': [{'path': '.'}],
	'settings': {'LSP': {'LSP-yaml': {
		'enabled': True,
		'disabled_capabilities': {
			'completionProvider': True,},
		'settings': {
			'yaml.completion': True,
			'yaml.validate': True,},
		'selector': 'source.yaml',},
		'custom-lsp': {
			'enabled': True,
			'selector': 'source.yaml'}}}}

# makefile for a subl LSP sandbox
makefile_s = """\
CURRENT_DIR := $(shell pwd)
NAME := $(notdir $(CURRENT_DIR))
.PHONY: subl
define WORKSPACE_FILE
{
	"expanded_folders":
	[
		"$(PWD)"
	],
}
endef
export WORKSPACE_FILE
$(NAME).sublime-workspace:
	@echo "$$WORKSPACE_FILE" > $@
subl: $(NAME).sublime-workspace
	subl -n $(NAME).sublime-project
"""
