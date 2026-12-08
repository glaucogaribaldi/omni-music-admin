"""Compatibility re-export pointing to canonical backend.zav.nft_attestation."""
from pathlib import Path
import sys

_BACKEND = str(Path(__file__).resolve().parents[2] / "backend")
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from zav.nft_attestation import *  # noqa: F401,F403
