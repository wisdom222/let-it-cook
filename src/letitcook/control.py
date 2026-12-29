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
    path = directory / f"control-{port}.sock"
    if len(os.fsencode(path)) <= 103:  # Darwin sockaddr_un.sun_path includes the trailing NUL.
        return path

    # App, CLI and MCP can inherit different TMPDIR values. Ask Darwin for the
    # user's own temporary directory and keep distinct data directories apart.
    root = os.confstr(65537)  # _CS_DARWIN_USER_TEMP_DIR
    if not root or not os.path.isabs(root):
        raise PermissionError("Cannot locate the Mac temporary directory")
    temp = Path(root)
    owner = temp.lstat()
    if not stat.S_ISDIR(owner.st_mode) or owner.st_uid != os.geteuid() or owner.st_mode & 0o077:
        raise PermissionError("Cannot verify the private Mac temporary directory")
    return temp / f"letitcook-{info.st_dev:x}-{info.st_ino:x}-{port}.sock"


def check_peer(sock):
    # Darwin SOL_LOCAL, first two fields of struct xucred (version, effective uid).
    if (
        sock is None
        or sock.family != socket.AF_UNIX
        or sock.getsockopt(0, socket.LOCAL_PEERCRED, 8) != struct.pack("=II", 0, os.geteuid())
    ):
        raise PermissionError("Could not verify the Mac control connection")
