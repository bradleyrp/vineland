# MAKEFILE
# development shortcuts and environment management

# this makefile is on a boilerplate ("template") release branch
# readers are welcome to reuse this code for their own projects
# this makefile has the following features:
#   - confirm a sufficient python version
#   - makefile ".PHONY" commands can run inside the venv via execute_in_env
#   - make install asks you to build a venv with uv if available otherwise venv
#   - installs hooks into the profile in the venv for e.g. tab completions
# to reuse the code, take the following steps:
#   1. if using a CLI, update the name of the CLI_HOOK
#   2. update the pyproject.toml with metadata, the project.scripts, etc
#   3. rename the module at ./vineland/
#   4. remove the "./.git" folder and run "git init"

### SETTINGS

NAME = vineland
CLI_HOOK = vv
SHORTNAME = vl
SHELL = /bin/bash
# the project name is used in the config scripts and root module
# the CLI hook is a command in pyproject.toml project.scripts
CLI_HOOK_UPPER = $(shell echo $(CLI_HOOK) | tr "[:lower:]" "[:upper:]")
LOCAL_VENV = .venv
PYTHON_VERSION_MIN=3.14
CONFIG_PATH=~/.config/${NAME}
CONFIG_COMPLETION=${CONFIG_PATH}/${CLI_HOOK}-completer

ALL: help
help:
	@echo "usage: make install : install the environment and editable package"
	@echo "usage: make check   : check the Python path and version"

### VALIDATE

# CHECK: python version
#   via https://stackoverflow.com/a/66310588/3313859
PYTHON=$(shell command -v python)
ifeq (, $(PYTHON))
	$(error "PYTHON=$(PYTHON) not found in $(PATH)")
endif
PYTHON_VERSION_CUR=\
$(shell $(PYTHON) -c 'import sys; print("%d.%d"% sys.version_info[0:2])')
PYTHON_VERSION_OK=$(shell $(PYTHON) -c \
'import sys; cur_ver = sys.version_info[0:2]; min_ver = tuple(map(int,"\
$(PYTHON_VERSION_MIN)".split("."))); print(int(cur_ver >= min_ver))')
ifeq ($(PYTHON_VERSION_OK), 0)
$(error \
"Need python version >= $(PYTHON_VERSION_MIN). \
Current version is $(PYTHON_VERSION_CUR)")
endif

# CHECK: confirm a virtual environment
#   via https://stackoverflow.com/a/45810830
ifdef VIRTUAL_ENV
	ACTIVATE_ENV := @true
else
	ACTIVATE_ENV := @if [ ! -d $(LOCAL_VENV) ]; then \
		echo "error: no enenvironment at $(LOCAL_VENV). use make install" && \
		exit 1; else source ./$(LOCAL_VENV)/bin/activate; fi
endif
define execute_in_env
	$(ACTIVATE_ENV) && $1
endef

.PHONY: test
test:
	$(LOCAL_VENV)/bin/python -m pytest vineland

### ENVIRONMENT

.PHONY: install
# use uv to link editable packages via tool.uv.sources in pyproject.toml
# the default installs every runtime extra. use EXTRAS=dev for the linters or
#   EXTRAS= for the core helpers only, e.g. make install EXTRAS=
EXTRAS ?= truss,lsp,test
INSTALL_SPEC = $(if $(EXTRAS),'.[$(EXTRAS)]','.')
install: $(LOCAL_VENV) $(LOCAL_VENV)/etc/profile.sh
	@if [ -x "$$(command -v uv)" ]; then \
		set -x; uv pip install --python $(LOCAL_VENV)/bin/python -U -e $(INSTALL_SPEC); \
	else \
		source ./$(LOCAL_VENV)/bin/activate && \
		python -m ensurepip --default-pip && \
		python -m pip install -U -e $(INSTALL_SPEC); \
	fi

# development environment carries extra dependencies
.PHONY: develop
develop:
	make install EXTRAS=dev

.PHONY: check
check:
	$(call execute_in_env, python -c \
		'import ${NAME}; import sys; \
		print("status: checking module, python path, and python version"); \
		print(${NAME}); print(sys.executable); \
		print(sys.version)')

# check venv is present or linked otherwise offer to install
#   via https://stackoverflow.com/a/74776006
$(LOCAL_VENV):
	@if [ ! -d $(LOCAL_VENV) ] && [ ! -h $(LOCAL_VENV) ]; then \
		read -p \
			"question: no env at $(LOCAL_VENV), should we make one? [y/N] " \
			ans && \
		ans=$${ans:-N} ; \
		if [ $${ans} = y ] || [ $${ans} = Y ]; then \
			if [ -x "$$(command -v uv)" ]; then \
				set -x; uv venv \
				--python $(PYTHON_VERSION_MIN) --prompt $(NAME); \
			else \
				set -x; python -m venv --prompt $(NAME) $(LOCAL_VENV); \
			fi ; \
			set +x; echo "status: installed a local environment"; \
		else \
			echo "status: aborting" ; exit 1 ; \
		fi; fi

cleanall:
	@echo 'status: this command removes the build and environment' && \
	read -p 'question: continue? [y/N] ' ans && \
	ans=$${ans:-N} ; \
	if [ $${ans} = y ] || [ $${ans} = Y ]; then \
		unlink $(LOCAL_VENV) > /dev/null 2>&1 || : ; \
		rm -rf ./$(LOCAL_VENV) ; \
		rm -rf ./${NAME}.egg-info ; \
		rm -rf build dist ; \
		find . -name __pycache__ -type d -prune -exec rm -rf {} \; || : ; \
		find . -name "*.pyc" -type f -prune -exec rm {} \; || : ; fi

### FEATURE: virtual environment profile hooks

# tab completion hooks for the profile
#   via https://click.palletsprojects.com/en/8.1.x/shell-completion/
#   note that this is activated by go.sh but not standard venv activation
#   note when adapting this you must use the project.scripts name below
define AUTOCOMPLETE_HOOKS
if [ -n "$$ZSH_VERSION" ]; then
  autoload -Uz compinit && compinit
  _${CLI_HOOK_UPPER}_COMPLETE=zsh_source ${CLI_HOOK} > ${CONFIG_COMPLETION}.zsh
  source ${CONFIG_COMPLETION}.zsh
elif [ -n "$$BASH_VERSION" ]; then
  _${CLI_HOOK_UPPER}_COMPLETE=bash_source ${CLI_HOOK} > ${CONFIG_COMPLETION}.bash
  source ${CONFIG_COMPLETION}.bash
fi
endef
export AUTOCOMPLETE_HOOKS

# update the profile
# also prepare a config path once here
FORCE: ;
$(LOCAL_VENV)/etc/profile.sh: FORCE
	@mkdir -p $(LOCAL_VENV)/etc
	@mkdir -p ${CONFIG_PATH}
	@echo "$$AUTOCOMPLETE_HOOKS" > $(LOCAL_VENV)/etc/profile.sh

### FEATURE: sublime text

.PHONY: subl
subl: ${SHORTNAME}.sublime-project
	subl --project ${SHORTNAME}.sublime-project
${SHORTNAME}.sublime-project:
	@echo "error: create a sublime project file" \
		"${SHORTNAME}.sublime-project or update the makefile"
	exit 1

### FEATURE: bloat lint and type checks

# note that ruff is the primary linter in Sublime Text, retained for reference
.PHONY: lint
lint:
	@echo "status: lint: flake8"
	flake8 vineland/ --max-complexity 15
	@echo "status: lint: vulture"
	vulture vineland/ --min-confidence 80
	@echo "status: lint: pylint"
	pylint vineland/ --disable=all --enable=duplicate-code 
	@echo "status: lint: ruff"
	ruff check vineland

### FEATURE: failsafe backup

.PHONY: failsafe
failsafe:
	rsync -av \
	--delete \
	--exclude='.venv' \
	--exclude='.backup' \
	--exclude='.mypy_cache' \
	--exclude='.ruff_cache' \
	--exclude="${NAME}".egg-info \
	--exclude='__pycache__' \
	--exclude='*.pyc' \
	./ ./.backup/

### FEATURE: check size

.PHONY: size
size:
	@if [ "$$(uname)" = "Darwin" ]; then \
		git ls-files -c -z --full-name | xargs -0 stat -f %z; \
	else \
		git ls-files -c -z --full-name | xargs -0 stat -c %s; \
	fi | awk '{sum += $$1} END {printf(\
	"status: tracked files: %.2f MiB\n", sum / 1024 / 1024)}'
