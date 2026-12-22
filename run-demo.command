#!/bin/sh
set -eu
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
    echo "Install the Mac dependencies using the Setup section in README.md."
    exit 1
fi
exec .venv/bin/python tools/run_demo.py "$@"
