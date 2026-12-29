"""Let it Cook MCP tools. The app is the only live input backend."""

import asyncio
import hmac
import json
import os
from contextlib import asynccontextmanager
from typing import Literal

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.server import Settings
from mcp.types import ImageContent, TextContent
from starlette.responses import Response
from pydantic import BaseModel, Field

from ..commands import quote
from ..config import load_config
from ..control import REPLY_LIMIT, check_peer, control_key, socket_path
from ..server import Session, bearer_header

QUERY_TIMEOUT = 12  # first frame and capture resumption may each take five seconds

Mode = Literal["dry-run", "background", "drive", "guide"]


class LocalHTTP(FastMCP):
    def streamable_http_app(self):
        expected = bearer_header("LET_IT_COOK_MCP_TOKEN")
        app = super().streamable_http_app()

        def authenticate(next_app):
            async def handle(scope, receive, send):
                if scope["type"] == "http":
                    values = [v for k, v in scope["headers"] if k.lower() == b"authorization"]
                    if len(values) != 1 or not hmac.compare_digest(values[0], expected):
                        return await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(
                            scope, receive, send
                        )
                await next_app(scope, receive, send)

            return handle

        app.add_middleware(authenticate)
        return app


class Decision(BaseModel):
    name: str
    kind: Literal["predicate", "choice", "score"]
    instructions: str
    options: list[str] | None = None
    levels: int | None = Field(None, ge=2, le=10)


class Bridge:
    def __init__(self, *, accept_whole_screen=False):
        self.local = None
        self.accept_whole_screen = accept_whole_screen
        self.key = None

    async def close(self):
        if self.local:
            local, self.local = self.local, None
            await local.close()

    async def call(self, op, **args):
        path = socket_path(int(os.getenv("LET_IT_COOK_PORT", "8785")))
        try:
            reader, writer = await asyncio.open_unix_connection(path, limit=REPLY_LIMIT)
        except (FileNotFoundError, ConnectionRefusedError):
            if not self.accept_whole_screen:
                raise ValueError("Reconnect the Mac app before continuing this MCP session.") from None
            if not self.local:
                self.local = Session(load_config())
            return await self.local.call(op, **args)
        # An offline app, rejected peer or broken reply cannot authorize display capture.
        self.accept_whole_screen = False
        try:
            await self.close()
            sock = writer.get_extra_info("socket")
            check_peer(sock)
            key = control_key(path, sock)
            if self.key is not None and self.key != key:
                raise PermissionError("The Mac app session changed. Restart the MCP session.")
            self.key = key
            async with asyncio.timeout(QUERY_TIMEOUT if op in ("observe", "tasks", "task_status") else None):
                writer.write(json.dumps(dict(args, op=op, token=key)).encode() + b"\n")
                await writer.drain()
                response = json.loads(await reader.readuntil(b"\n"))
        except TimeoutError:
            raise ValueError("Mac app query timed out.") from None
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError, RecursionError):
            raise ValueError("Invalid reply from the Mac app.") from None
        finally:
            writer.close()
        if isinstance(response, dict) and len(response) == 1:
            if "value" in response:
                return response["value"]
            if isinstance(response.get("error"), str):
                raise ValueError(response["error"])
        raise ValueError("Reconnect the Mac app before continuing this MCP session.")


def build(bridge=None, host="127.0.0.1", port=8786, *, http=False):
    bridge = bridge or Bridge()

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield {}
        finally:
            await bridge.close()

    # Resolve the SDK lifespan forward reference before settings validation.
    Settings.model_rebuild()
    server = LocalHTTP if http else FastMCP
    m = server(
        "letitcook",
        host=host,
        port=port,
        stateless_http=http,
        lifespan=None if http else lifespan,
    )

    @m.tool()
    async def letitcook_observe():
        """Return the latest JPEG, frame sequence, mode, label and task states."""
        data = await bridge.call("observe")
        jpeg = data.pop("jpeg")
        return [
            TextContent(type="text", text=json.dumps(data)),
            ImageContent(type="image", data=jpeg, mimeType="image/jpeg"),
        ]

    @m.tool()
    async def letitcook_run_task(
        text: str,
        mode: Mode | None = None,
        provider: str | None = None,
        decider: str | None = None,
    ) -> dict:
        """Start a task in the requested mode or the Mac app's current mode. Standalone use is dry-run only.
        Poll letitcook_task_status with task_id. Drive needs explicit app consent."""
        return await bridge.call("run_task", text=text, mode=mode, provider=provider, decider=decider)

    @m.tool()
    async def letitcook_task_status(id: int) -> dict:
        """Poll the task_id returned by letitcook_run_task. A finished run can have outcome
        needs_input (show the user the question in the last note), completed or stopped.
        While active or queued, outcome is null. If an ID is unknown after reconnecting,
        check what happened before trying the action again."""
        return await bridge.call("task_status", id=id)

    @m.tool()
    async def letitcook_tasks() -> list[dict]:
        """List tasks in this session. Check outcome for needs_input before assuming success."""
        return await bridge.call("tasks")

    @m.tool()
    async def letitcook_act(lines: list[str]) -> list[str]:
        """Run up to 12 command lines in order with safety checks. Coordinates are JPEG pixels."""
        return await bridge.call("act", lines=lines)

    @m.tool()
    async def letitcook_point(instruction: str) -> list[str]:
        """Hand one short mouse step, e.g. 'Click the "Apply" button', to the pointer lane (Dexter).
        Its clicks, moves and scrolls run through safety in the current mode. Needs LET_IT_COOK_POINTER
        and a client capturing one target app."""
        instruction = instruction.strip()
        if not instruction or not instruction.isprintable():
            raise ValueError("point needs a single line describing the target")
        return await bridge.call("act", lines=[f"point {quote(instruction)}"])

    @m.tool()
    async def letitcook_decide(questions: list[Decision]) -> list[dict]:
        """Ask predicate, choice (options) or score (levels) questions about the screen without acting."""
        return await bridge.call("decide", questions=[q.model_dump() for q in questions])

    @m.tool()
    async def letitcook_stop() -> dict:
        """Cancel the current task and pending commands. A fresh frame is required to resume."""
        return await bridge.call("stop")

    @m.tool()
    async def letitcook_set_mode(mode: Mode) -> dict:
        """Select a supported input mode while idle. Only the app can grant drive consent."""
        return await bridge.call("set_mode", mode=mode)

    return m


def run(http, *, accept_whole_screen=False):
    bridge = Bridge(accept_whole_screen=accept_whole_screen)
    if not http:
        return build(bridge).run()
    host, port = http.rsplit(":", 1)
    if host != "127.0.0.1":
        raise ValueError("MCP HTTP requires 127.0.0.1")

    async def serve_http():
        # A shared local brain must survive individual stateless HTTP requests.
        try:
            await build(bridge, host, int(port), http=True).run_streamable_http_async()
        finally:
            await bridge.close()

    asyncio.run(serve_http())
