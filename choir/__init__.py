"""Tin Can Choir: a small local-first message bus for a crew of AI agents."""

import sys as _sys

if _sys.version_info < (3, 11):  # tomllib and newer typing need 3.11
    raise SystemExit(
        "Tin Can Choir needs Python 3.11 or later; this is Python "
        f"{_sys.version_info.major}.{_sys.version_info.minor}."
    )

__version__ = "0.1.0"
