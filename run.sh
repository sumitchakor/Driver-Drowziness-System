#!/bin/bash
# Start the program (any options are passed on, e.g.  ./run.sh --show  or  ./run.sh --test-gps)
cd "$(dirname "$0")"
if [ -x venv/bin/python ]; then
    exec venv/bin/python drowsiness.py "$@"
else
    exec python3 drowsiness.py "$@"
fi
