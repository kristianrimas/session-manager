#!/bin/sh
# macOS launcher: double-click in Finder, or run ./run.command. Same steps as run.bat.
cd "$(dirname "$0")" || exit 1

# The first Python whose Tk is 8.6 or newer. The Python that ships with macOS has Tk 8.5,
# which opens a blank window on current macOS.
for candidate in python3 /opt/homebrew/bin/python3.1[0-9] /usr/local/bin/python3.1[0-9]; do
    if "$candidate" -c "import tkinter, sys; sys.exit(tkinter.TkVersion < 8.6)" >/dev/null 2>&1; then
        PYTHON=$candidate
        break
    fi
done
if [ -z "$PYTHON" ]; then
    echo "No Python with a working Tk found. Install one with: brew install python-tk"
    exit 1
fi

if ! "$PYTHON" -m unittest -v test_session_manager; then
    echo
    echo "Tests failed - not starting Session Manager."
    exit 1
fi
exec "$PYTHON" session_manager.py
