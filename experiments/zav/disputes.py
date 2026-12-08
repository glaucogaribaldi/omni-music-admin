"""Compatibility re-export pointing to canonical backend.zav.disputes."""
from pathlib import Path
import sys

_BACKEND = str(Path(__file__).resolve().parents[2] / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from zav.disputes import *  # noqa: F401,F403
