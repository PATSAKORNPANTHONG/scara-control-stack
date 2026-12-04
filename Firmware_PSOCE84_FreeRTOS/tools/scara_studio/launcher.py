"""Stable desktop deployment entry point for SCARA Studio."""

from __future__ import annotations

import sys
from pathlib import Path


_SOURCE_ROOT = Path(__file__).resolve().parent / "src"
if _SOURCE_ROOT.is_dir() and str(_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SOURCE_ROOT))

from scara_studio.app import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
