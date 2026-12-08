"""Publish a server-side secret atomically, retaining the winner of concurrent creates."""
import os
from pathlib import Path
import tempfile


def load_or_create_secret(path: Path, generate):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        pass
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as staged:
        os.fchmod(staged.fileno(), 0o600)
        staged.write(generate())
        staged.flush()
        os.fsync(staged.fileno())
        try:
            os.link(staged.name, path)
        except FileExistsError:
            pass
    return path.read_bytes()
