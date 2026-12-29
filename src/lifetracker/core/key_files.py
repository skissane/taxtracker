"""Key files in the config directory that the app creates on first use."""

import os
import tempfile
from pathlib import Path


def create_private_file(path: Path, content: bytes) -> tuple[bytes, bool]:
    """Write ``content`` to a new file at ``path`` (mode 0600), unless another
    process got there first.

    Returns what's at ``path`` afterwards, whichever process wrote it, and
    whether this call wrote it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    # mkstemp creates the file with mode 0600. Linking it into place fails if
    # the path exists, so gunicorn's workers starting at once can't overwrite
    # each other's keys.
    fd, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        try:
            os.link(temp_name, path)
        except FileExistsError:
            return path.read_bytes(), False
    finally:
        os.unlink(temp_name)
    return content, True
