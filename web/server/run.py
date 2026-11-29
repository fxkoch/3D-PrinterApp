"""Launcher for `python3 -I -B -u /opt/makerslice-web/server/run.py`.

Isolated mode (-I) leaves the script's own directory out of sys.path, so it is added here explicitly – nothing else.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from makerslice_web.__main__ import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
