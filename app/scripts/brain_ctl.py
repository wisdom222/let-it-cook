"""Talk to a running brain's owner-only control socket (stdlib only).

    python3 app/scripts/brain_ctl.py act 'click 1036 653' 'type "Jev"'
    python3 app/scripts/brain_ctl.py tasks
    python3 app/scripts/brain_ctl.py run_task "type Jev in the search field and press Search"

The app, MCP and this probe share the current user's local control socket.
"""

import json
import os
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from letitcook.control import REPLY_LIMIT, check_peer, control_key, socket_path  # noqa: E402


def call(op, **args):
    path = socket_path(int(os.getenv("LET_IT_COOK_PORT", "8785")))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(float(os.getenv("LET_IT_COOK_CTL_TIMEOUT", "120")))
        s.connect(str(path))
        check_peer(s)
        s.sendall(json.dumps(dict(args, op=op, token=control_key(path, s))).encode() + b"\n")
        with s.makefile("rb") as stream:
            buf = stream.readline(REPLY_LIMIT + 1)
    if not buf.endswith(b"\n"):
        raise ValueError("Incomplete control reply")
    return json.loads(buf)


def main(argv):
    if not argv:
        print(__doc__)
        return 2
    op, rest = argv[0], argv[1:]
    if op == "act":
        out = call("act", lines=rest)
    elif op == "run_task":
        out = call("run_task", text=" ".join(rest))
    elif op == "task_status":
        out = call("task_status", id=int(rest[0]))
    else:
        out = call(op)
    if isinstance(out.get("value"), dict):
        out["value"].pop("jpeg", None)
    print(json.dumps(out, indent=1, default=str)[:4000])
    return 1 if "error" in out else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
