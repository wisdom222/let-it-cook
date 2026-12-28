"""The service, MCP and stdlib command-line probe share a Mac account."""

import os
import socket
import stat
import struct
from pathlib import Path

REPLY_LIMIT = 16 << 20


def socket_path(port):
    directory = Path.home() / ".letitcook"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise PermissionError("~/.letitcook must be a private directory (0700)")
    if info.st_mode & 0o077:  # older installs allowed read access
        os.chmod(directory, 0o700, follow_symlinks=False)
    return directory / f"control-{port}.sock"


def check_peer(sock):
    # Darwin SOL_LOCAL, first two fields of struct xucred (version, effective uid).
    if (
        sock is None
        or sock.family != socket.AF_UNIX
        or sock.getsockopt(0, socket.LOCAL_PEERCRED, 8) != struct.pack("=II", 0, os.geteuid())
    ):
        raise PermissionError("Could not verify the Mac control connection")
