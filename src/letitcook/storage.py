"""Atomic storage for small, owner-only files on this Mac."""

import os
import stat
import tempfile
from pathlib import Path


def read_private(path: Path, size: int) -> bytes | None:
    """Read an exact-size record from a regular, private file without following links."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077
                and info.st_nlink == 1
                and len(data := os.read(fd, size + 1)) == size
            ):
                return data
        finally:
            os.close(fd)
    except OSError:
        pass
    return None


def write_private(path: Path, data: bytes) -> None:
    """Concurrent writers publish complete files. Leave the last good copy on failure."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False)
    try:
        with tmp:
            tmp.write(data)
        os.replace(tmp.name, path)
    except BaseException:
        Path(tmp.name).unlink(missing_ok=True)
        raise
