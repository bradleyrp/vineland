#!/usr/bin/env bash

_MY_VENV_SPOT=.venv

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
	# note that '.' does not work in place of 'source' in zsh
	echo "error: you must source env.sh or use dot slash for path"
# note that we nest all conditionals because exit in a sourced script
#   causes you to leave a screen or remote ssh session
else
	if [ "$SHELL" = "/bin/zsh" ]; then 
		# via https://stackoverflow.com/a/3572105
		realpath() {
	    	[[ $1 = /* ]] && echo "$1" || echo "$PWD/${1#./}"
		}
		DIR=$(dirname $(realpath "$0"))
	else
		# standard bash method
		DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" >/dev/null 2>&1 && pwd )"
	fi
	source $DIR/$_MY_VENV_SPOT/bin/activate
	# profile hook for a custom environment
	if [ -f $DIR/$_MY_VENV_SPOT/etc/profile.zsh ]; then
		source $DIR/$_MY_VENV_SPOT/etc/profile.zsh
	fi
fi
