#!/bin/zsh
set -eu
cd "${0:A:h}"
if [[ -x .venv/bin/python ]]; then
  exec .venv/bin/python -B setup_search.py "$@"
fi
exec python3 -B setup_search.py "$@"
