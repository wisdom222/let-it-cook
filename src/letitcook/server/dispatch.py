"""Per-run bridge from the streaming planner to an acknowledging client."""

import asyncio
import base64
import json
import re
from contextlib import suppress
from io import BytesIO

from PIL import Image
from .. import draw
from ..act.quartz import DryRunBackend
from ..act.executor import Executor, ExecResult
from ..brain.loop import STOPPED_BEFORE_SEND, UNVERIFIED_INPUT, Brain, sends_keys
from ..capture.gate import crops
from ..clock import ActionTiming, client_seconds
from ..commands import COORD_VERBS, ELEMENT_REF_VERBS, GUIDE_VERBS, MUTATING, POINTER, Command
from ..commands import command_batch, describe_command, parse_line
from ..config import VENDOR_NAMES
from ..elements import _clean_text
from ..instant import SAVE_DOCUMENT, TargetChanged
from ..mac_apps import open_kind
from ..act.keys import normalize_key
from ..safety.gate import AX_FOCUS_FAILED, MODIFIER_KEYS, SafetyGate, Verdict, _unside, required_target
from ..tasks.routines import Recording


def target(cmd, frame):
    if cmd.verb in ELEMENT_REF_VERBS:
        el = cmd.args["element"]
        return dict(x=el["x"] + el["w"] // 2, y=el["y"] + el["h"] // 2, display=frame.meta.get("display", 0))
    if cmd.verb not in COORD_VERBS:
        return None
    a = cmd.args
    return dict(
        x=a.get("x", a.get("x1")),
        y=a.get("y", a.get("y1")),
        display=frame.meta.get("display", 0),
    )


CLIPBOARD_NOTICE = "I copied a picture to your clipboard. It replaced what you had copied before."


def crop_png(frame, a):
    """`copy X Y W H`: that region of `frame` as a base64 PNG with its size,
    clipped to the frame, or None when nothing of it is inside."""
    try:
        img = Image.open(BytesIO(frame.jpeg))
        box = (max(0, a["x"]), max(0, a["y"]), min(img.width, a["x"] + a["w"]), min(img.height, a["y"] + a["h"]))
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return None
        crop = img.crop(box).convert("RGB")
        buf = BytesIO()
        crop.save(buf, "PNG")
    except Exception:
        return None
    return dict(png=base64.b64encode(buf.getvalue()).decode("ascii"), width=crop.width, height=crop.height)


# Coordinate lines that post no input and read the turn's own frame (the
# brain verifies the same pixels before sending the zoom next turn): a
# screen that changed since cannot make them act on the wrong thing.
READS_ITS_FRAME = frozenset({"inspect"})
SCOPED_INPUT = (POINTER - READS_ITS_FRAME) | {"type", "press", "hold"}
SELECTION_ROLES = ("AXCheckBox", "AXRadioButton")


def stale(cmd, frame, latest, now):
    if cmd.verb in ELEMENT_REF_VERBS:
        return False  # the client re-reads the element itself before acting
    if cmd.verb in READS_ITS_FRAME:
        return False  # posts no input; its zoom comes from the turn's own frame (public #938)
    point = target(cmd, frame)
    if not point or latest is frame:
        return False
    if latest is None or not frame.same_view(latest):
        return True
    if now - frame.t <= 1.5 or frame.jpeg == latest.jpeg:
        return False
    x, y = point["x"], point["y"]
    u, v = cmd.args.get("x2", x), cmd.args.get("y2", y)
    box = (min(x, u) - 8, min(y, v) - 8, max(x, u) + 9, max(y, v) + 9)
    return not any(crops(frame, latest, [box]))


def _reported_name(name: str) -> str:
    """A client's held-key name as the gate names it: mouse_left -> mouse,
    ctrl -> control, alt -> option, win -> cmd, rightctrl -> control. A name
    normalize_key does not know stays as sent, lowercased."""
    k = name.strip().lower()
    if k.startswith("mouse"):
        return "mouse"
    return _unside(normalize_key(k) or k)


class WireGate(SafetyGate):
    live_aim = None

    def __init__(self, session, decider):
        self.s = session
        cfg = session.cfg
        live = session.mode != "dry-run"
        super().__init__(
            decider,
            live=live,
            confirm=self.ask,
            threshold=cfg.risk_threshold,
            timeout_s=cfg.risk_timeout_s,
            # risk_check = "off" only applies to dry runs. In background and
            # drive mode, required local reviews always precede optional scoring.
            mode=cfg.risk_check if not live else "mutating",
            confirmations=getattr(session, "confirmations", True),
            fast_path=cfg.risk_fast_path,
        )

        self.held = session.held
        self.line = session.typed_line

    def reported_held(self) -> set[str]:
        """Keys the client says are down (client.state `held`), named as the
        gate names them (mouse_left is the mouse). Each name goes through normalize_key and loses its side
        (rightctrl is control). A report the gate cannot read counts as every
        modifier held."""
        names = self.s.state.get("held") or []
        if not isinstance(names, list) or not all(isinstance(k, str) for k in names):
            return set(MODIFIER_KEYS)
        return {_reported_name(k) for k in names}

    # The gate's own held set holds only keys it approved; the client
    # reports what is really down. After a desync (a reconnect with cmd
    # still down, the set cleared on Paused or Listening) either can miss a
    # key, so a key either one holds counts: `press delete` under a reported
    # cmd asks like `press cmd+delete`.
    def held_keys(self, held=()):
        return super().held_keys(set(held) | self.reported_held())

    def mouse_held(self, held=()):
        return super().mouse_held(set(held) | self.reported_held())

    async def assess(self, cmd, frame=None, *args, **kwargs):
        if frame and cmd.verb != "release" and self.s.frame_hold(frame):
            return Verdict("deny", self.s.held_message())  # never send it to a risk model
        # AX query results can only raise the local floor. Never send extra app text to a model.
        if self.live_aim and cmd.activation:
            floor = ""
            for p in self.live_aim.points:
                under = p.label if p.via.startswith("grounder:") else ""
                hits = p.hits(p.x, p.y)
                if reason := required_target(cmd, hits, under):
                    return Verdict("confirm", reason, required=True)
                floor = floor or self.floor(cmd, under, hits)
            if floor:
                kwargs["local_floor"] = floor
        return await super().assess(cmd, frame, *args, **kwargs)

    async def ask(self, cmd, verdict):
        # A floor on the target names what the line lands on: `press space
        # (button "Delete selected")`, `press #2 (button "OK" in dialog ...)`.
        target = (
            verdict.reason.removeprefix("target is ")
            if verdict.reason.startswith("target is ")
            else (verdict.reason if verdict.reason.startswith("the focused element") else "")
        )
        what = f"{cmd.raw} ({target})" if target else describe_command(cmd)
        what = verdict.review + what
        review = {}
        if target == "securetextfield" and not cmd.uses_button:
            # The Mac compares the exact line locally. Never show or announce it.
            cmd.password_field = True
            review["password_line"] = cmd.raw
            what = f"{cmd.verb.capitalize()} in a password field"
        if self.held:
            what += " (held: " + ", ".join(sorted(self.held)) + ")"
        if self.live_aim:
            self.live_aim.reviewed = True
        held = self.reported_held()
        return await self.s.confirm(what, self.s.cmd_id, **review) and self.reported_held() == held

    async def _apply(self, cmd, v):
        s = self.s
        held = self.reported_held()
        await s.emit(
            "computer.safety.finished",
            cmd_id=s.cmd_id,
            outcome="block" if v.action == "deny" else v.action,
            risk=v.risk,
            reason=v.reason,
        )
        if cmd.verb != "release" and self.reported_held() != held:
            return Verdict("deny", "held keys changed during review")
        return await super()._apply(cmd, v)


class DryRunOnly(ValueError):
    """A scripted (fake:) planner asked to act outside dry-run."""

    MESSAGE = (
        "The Demo model is scripted and runs in dry-run only. "
        "Switch to Dry-run, or pick a real model for Background or Drive."
    )

    def __init__(self, message: str = MESSAGE):
        super().__init__(message)


class MissingKey(ValueError):
    """The chosen model needs an API key that is not set (code `missing_key`).

    The message leads with "No key for <provider>." so it survives the Mac
    overlay's 40 characters."""

    def __init__(self, vendor: str, env: str):
        self.vendor, self.env = vendor, env
        name = VENDOR_NAMES.get(vendor, vendor)
        super().__init__(f"No key for {name}. Add it in Settings > Models, or set {env}.")


SCRIPTED_VENDORS = {"fake"}


def scripted(spec: str | None) -> bool:
    """True for providers that replay a fixed script instead of looking at the screen."""
    return (spec or "").partition(":")[0].strip().lower() in SCRIPTED_VENDORS


class WireSink(Executor):
    live_aim = None
    launch_scope = None
    final_save = None  # original document for an explicit edit-and-save task
    json_edit = None  # only user-specified fields, never text from the document
    edit_sent = False
    checklist = None

    def __init__(self, session, scripted=False):
        super().__init__(DryRunBackend(), session.clock)
        self.s = session
        # Set when a scripted planner drives this sink: its lines never leave dry-run.
        self.scripted = scripted
        self.clipboard_said = False
        self.instant_target = None  # app and capture layout that matched a direct request
        self.input_scope = None  # recipient when this plan or raw batch started
        self.instant = None
        self.shortcut_verified = False
        self.bound_table = self.search = None  # reviewed controls and direct named actions
        self.edit_visible = None  # recheck the original field read after approval
        self.checked_table = None  # what the gate saw at the planned click or drop
        # The brain's stop check (SessionBrain sets it): asked again after the
        # last await before a line is posted.
        self.stopping = lambda: False
        self.releasing = lambda: False

    def same_document(self):
        return self.s.state.get("save_menu") is True and self.final_save == self.s.input_scope()

    def save_pending(self):
        return self.final_save is not None and not (self.shortcut_verified and self.same_document())

    def _target_changed(self, cmd):
        # Nothing was posted. Undo this line's gate state and never retry in the new app.
        self.killswitch.trigger(str(TargetChanged()))
        return ExecResult(cmd, error=STOPPED_BEFORE_SEND)

    def _follow_open(self, before, result):
        # The Mac reports the new recipient before acknowledging a verified app launch.
        # Adopt at most one change. An unrelated switch or a round trip cancels pending input.
        s = self.s
        capture, old = before
        current, front = after = s.input_scope()
        if result.opened_app and result.opened_app != s.state.get("frontmost_app"):
            result.error = "action_unverified"
            return
        if capture != current or not old or front[0] != old[0] + 1:
            return
        behind = s.mode == "background" and s.state.get("keys_front") is False and front[1] == old[1]
        if result.opened_app or behind:
            self.input_scope = after
            if self.checklist and s.same_input(self.checklist.scope, before):
                self.checklist.scope = after

    async def execute(self, cmd, frame):
        s = self.s
        if cmd.verb in MUTATING:
            self.launch_scope = None
        if self.scripted and not s.scripted_ok(s.mode):
            return ExecResult(cmd, error="dry_run_only")
        if s.mode == "guide" and cmd.verb not in GUIDE_VERBS:
            # The brain refuses these first; this holds even if a caller skips it.
            return ExecResult(cmd, error="guide_mode: Guide never acts")
        if cmd.verb == "say":
            await s.emit("say", text=cmd.args["text"])
        if s.local:
            s.sent_cmd_id = s.cmd_id  # runs here, in the brain: not withdrawn
            return await super().execute(cmd, frame)
        s.validate_mode(s.mode)
        if cmd.verb == "inspect":
            await s.emit("ink.draw", shape="rect", params=cmd.args, color="#4285ff", ttl_ms=1200)
        item = dict(cmd_id=s.cmd_id, line=cmd.raw, seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        if cmd.password_field:
            item["password_field"] = True
        if cmd.edit_only:
            item["edit_only"] = True
        if point := target(cmd, frame):
            item["target"] = point
        if self.instant and self.instant.kind == "settings" and cmd.verb == "open":
            item["settings_pane"] = True
        if self.instant and cmd.verb == "press":
            if self.instant.browser:
                item["browser_only"] = True
            if self.instant.tab_action:
                if s.mode != "dry-run" and not s.keys_on_target(s.mode):
                    return ExecResult(cmd, error="stale_target")
                item["tab_action"] = self.instant.tab_action
        if self.instant and self.instant.point_id and cmd.verb in ("click", "double", "scroll"):
            item["point_id"] = self.instant.point_id
        if cmd.verb == "copy":
            # The picture is cut from the frame the model looked at, so it is
            # exactly what it asked for and nothing the client did not send.
            image = crop_png(frame, cmd.args)
            if image is None:
                return ExecResult(cmd, error="bad_command: nothing to copy in that region")
            item["image"] = image
        button = cmd.verb == "el_press" and self.instant and not self.instant.text
        empty = cmd.verb == "el_type" and self.bound_table is not None and "ax.empty" in s.capabilities
        if cmd.verb in ELEMENT_REF_VERBS:
            if cmd.args.get("table") is None:
                return ExecResult(cmd, error="no element table")
            # The client resolves #N in this table and re-reads the element.
            item["element"] = dict(table=cmd.args["table"], n=cmd.args["el"])
            if self.search and cmd.verb == "el_press":
                item["element"]["search"] = self.search
            if empty:
                item["element"]["empty"] = True
            if cmd.args.get("ax_only") or button or empty:
                # Never turn a reviewed field or a named press into a coordinate click.
                item["ax_only"] = True
        decided = s.clock.now()
        await s.label("Working")
        if self.instant and self.instant.gesture and cmd.verb != "release":
            await s.wait_layout()
        if self.live_aim and not self.releasing() and not await self.live_aim.recheck():
            return ExecResult(cmd, error="stale_target")
        bound = self.bound_table is not None and cmd.verb in ELEMENT_REF_VERBS
        checked = self.bound_table if bound else self.checked_table
        if cmd.verb == "el_press" and cmd.args["element"]["role"] in SELECTION_ROLES:
            bound = True  # a changed selection can reverse the meaning of a press
        point = cmd.activation if not self.releasing() and s.elements.expected else None
        if bound or point:
            table = None if bound else s.current_table()
            if table is None and checked is not None and not self.stopping():
                table = await s.synced_table(bound=bound)
        if self.stopping():
            # The label or the AX check could have yielded to a stop.
            return ExecResult(cmd, error=STOPPED_BEFORE_SEND)
        if cmd.verb != "release" and not self.releasing() and s.frame_hold(frame):
            return ExecResult(cmd, error=s.held_message())
        if self.live_aim and not self.releasing() and not self.live_aim.current():
            return ExecResult(cmd, error="stale_target")
        # The label can yield long enough for a new display or crop to arrive.
        latest = s.ring.newest()
        if self.checklist and cmd.verb in MUTATING and cmd.verb != "release" and not self.releasing():
            if not self.checklist.valid(s, latest):
                return self._target_changed(cmd)
        scoped = self.input_scope is not None and cmd.verb in SCOPED_INPUT and not self.releasing()
        if scoped:
            current = s.input_scope()
            front = current[1]
            # A verified launch can retarget keys. It cannot retarget coordinates from the old screen.
            old_view = front and front[0] > 1 and frame.meta.get("front") != front[0]
            if not s.same_input(self.input_scope, current) or (old_view and not sends_keys(cmd)):
                return self._target_changed(cmd)
        if bound or point:
            if latest is None or latest.layout != frame.layout:
                return ExecResult(cmd, error="stale_target")
            if bound:
                if table is not checked or not table or table.table != cmd.args["table"]:
                    return ExecResult(cmd, error="stale_target")
                if table.truncated and not (button and cmd.args["el"] in table.unique_buttons):
                    return ExecResult(cmd, error="stale_target")
                if self.search and not (self.edit_visible and self.edit_visible(latest)):
                    return ExecResult(cmd, error="stale_target")
            elif checked is not table:
                # A new twin can make a choice ambiguous without changing the rows at the point.
                if checked is None or table is None:
                    return ExecResult(cmd, error="stale_target")
                hits = checked.at(*point)
                if hits != table.at(*point) or any(el["role"] in SELECTION_ROLES for _, el in hits):
                    return ExecResult(cmd, error="stale_target")
        if stale(cmd, frame, latest, s.clock.now()):
            return ExecResult(cmd, error="stale_target")
        direct = self.instant_target and cmd.verb != "release" and not self.releasing()
        if direct and (self.instant_target != s.instant_target() or s.state.get("held")):
            return ExecResult(cmd, error="stale_target")
        # A click in a bound Drive window can activate its document under the Mac's own checks.
        if direct or (scoped and (not s.target_app or sends_keys(cmd))):
            revision = s.state.get("front_revision")
            foreground = cmd.verb in ("press", "type") if direct else s.state.get("keys_front") is True
            if revision is not None and (s.mode == "drive" or (not s.target_app and foreground)):
                item["front_revision"] = revision
        shortcut, keys = self.instant, ()
        if self.final_save and cmd.verb in MUTATING and not self.releasing():
            if not self.same_document() or s.held or s.state.get("held"):
                return self._target_changed(cmd)
            if self.shortcut_verified:
                return ExecResult(cmd, error="action_unverified")  # do not repeat the edit or save
            if self.json_edit:
                if "front_revision" not in item:
                    return self._target_changed(cmd)
                item["json_edit"] = self.json_edit
            keys = tuple(_unside(k) for k in cmd.args.get("keys", ()))
            if "cmd" in keys and "s" in keys:
                if len(keys) != 2 or not self.edit_sent:
                    return ExecResult(cmd, error="no_save_menu")
                shortcut, item["line"] = SAVE_DOCUMENT, "press cmd+s"
        menu = f"{shortcut.menu}_menu" if shortcut and shortcut.menu else None
        if menu:
            if s.state.get(menu) is not True or "front_revision" not in item:
                return ExecResult(cmd, error="stale_target")
            item[menu] = True
        opening = s.input_scope() if self.input_scope and cmd.verb == "open" else None
        s.sent_cmd_id = s.cmd_id
        before = s.ring.mark() if cmd.verb in MUTATING else None
        reply = await s.request(s.cmd_id, "computer.commands", 30, cmds=[item])
        if not isinstance(reply, dict) or not isinstance(observed := reply.get("observed", {}), dict):
            return ExecResult(cmd, error="no acknowledgement")
        ok, error = reply.get("ok"), reply.get("error")
        if ok is not True or error not in (None, ""):
            # A contradictory result or a partial post is never a safe refusal to retry.
            if ok is not False or not isinstance(error, str) or not error or observed.get("via", "none") != "none":
                return ExecResult(cmd, error="no acknowledgement")
            if scoped and error == "stale_target":
                return self._target_changed(cmd)
            if empty and error == AX_FOCUS_FAILED:
                return ExecResult(cmd, error="stale_target")  # no fallback to unverified typing
            return ExecResult(cmd, error=error)
        via = observed.get("via")
        keys_via = "hid-events" if s.mode == "drive" and not s.private_capture else "pid-events"
        if shortcut and (effect := shortcut.shortcut_effect):
            self.shortcut_verified = (
                (not menu or s.state.get(menu) is True)
                and observed.get(effect[0]) == effect[1]
                and (not self.json_edit or observed.get("json") == "matched")
                and via == ("ax-press" if menu else keys_via)
            )
        if cmd.verb in MUTATING:
            acked = s.clock.now()
            line = cmd.summary()
            s.acted.append((acked, cmd.verb, line))
            s.action_times.append(
                dict(
                    line=line,
                    frame_t=frame.t,
                    decided_t=decided,
                    posted_t=client_to_session(reply.get("at"), s.ring.newest()),
                    acked_t=acked,
                )
            )
        if cmd.verb == "copy" and s.mode != "dry-run" and not self.clipboard_said:
            # The picture replaced whatever the user had copied: say so, once per task.
            self.clipboard_said = True
            await s.emit("say", text=CLIPBOARD_NOTICE)
        client_t = client_seconds(reply.get("at"))
        result = ExecResult(cmd, posted_t=s.clock.now(), posted_client_t=client_t, before_send=before)
        if self.final_save:
            if menu and self.save_pending():
                result.error = "action_unverified"
            # A click or Select All can leave an unrelated, pre-existing edit in the document.
            if cmd.verb == "type" or keys in {("cmd", "v"), ("cmd", "x"), ("delete",), ("forwarddelete",)}:
                self.edit_sent = via == keys_via or (
                    s.mode == "background" and cmd.verb == "type" and via in ("ax-insert", "ax-value")
                )
                if not self.edit_sent:
                    result.error = "action_unverified"
        if button and s.mode != "dry-run" and via != "ax-press":
            result.error = "action_unverified"
        if (
            empty
            and s.mode != "dry-run"
            and (via not in ("ax-insert", "ax-value") or observed.get("field") != "matched")
        ):
            result.error = "action_unverified"
        if cmd.verb == "open":
            kind, workspace = observed.get("open"), via == "workspace"
            expected = "settings" if item.get("settings_pane") else open_kind(cmd.args["text"])
            matched = expected not in ("url", "settings") or observed.get("destination") == "matched"
            if (
                s.mode != "dry-run"
                and (self.instant or expected == "url")
                and not (workspace and kind == expected and matched)
            ):
                result.error = "action_unverified"
                return result
            verified = workspace and kind == "app"
            result.background_app_opened = s.mode == "background" and kind == "app"
            display = observed.get("opened_app")
            if s.mode == "drive" and isinstance(display, str) and len(display) <= 256 and display.isprintable():
                result.opened_app = display
            if opening and verified and s.same_input(self.input_scope, opening):
                self._follow_open(opening, result)
            if verified and s.mode == "drive":
                self.launch_scope = s.input_scope()
        return result


# Client refusals the planner can work around. Nothing was posted for any of
# them, so another turn is safe. A safety denial, a failed post or anything
# unknown still stops the task, and so does every refusal in Drive mode, where
# the real pointer and keyboard are in play.
RECOVERY_HINTS = {
    "no_target_app": 'no app is receiving input yet. Write open "App name" for the app you need, or click '
    "inside one of its windows first; system-wide shortcuts such as Spotlight do not work here.",
    "open_not_found": "no app or folder has that name on this computer. Use the exact app name, or do the job "
    "in an app that is already open.",
    "off_target_app": "this session is limited to one app, so another app or a folder cannot be opened. Do the "
    "task inside the shared app, or tell the user with say what you need them to share.",
    "element_disabled": "that element is disabled right now. Look at the screenshot for what must happen first.",
    "off_target_element": "that element is not in the app you are working in. Use the elements listed this turn.",
    "background_focus": "focusing that element would bring its app to the front, which Background mode never "
    "does. Click it by its position, or type into it with type #N; if it really needs focus, say so with say "
    "and ask the user to switch to Drive mode.",
}
MAX_RECOVERIES = 2  # refusals in a row before the task stops
FOCUS_REPORT_LAG_S = 1.2  # a client.state this long after a focus move reflects it


def recoverable(error, mode):
    """The planner hint for a client refusal it may recover from, else None."""
    if not isinstance(error, str) or mode not in ("background", "dry-run"):
        return None
    return RECOVERY_HINTS.get(error.split(":")[0].strip())


def client_to_session(at, frame):
    """A client-clock time on the session clock, offset by the newest frame
    (its client timestamp vs when it reached the brain; on loopback the
    upload time, a few ms, is the error). None without both."""
    if frame and client_seconds(at) is not None and (sent := client_seconds(frame.meta.get("client_ts"))) is not None:
        return at + (frame.t - sent)


class SessionBrain(Brain):
    recording: Recording | None = None
    replaying = False
    _recoveries = 0
    stops_on_refused_line = False  # _dispatch below stops or recovers on each line

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._clock_updates: dict[str, ActionTiming] = {}
        if isinstance(self.executor, WireSink):
            self.executor.stopping = self._stopping
            self.executor.releasing = lambda: self._releasing

    def _opened_here(self):
        return (
            self._opened is not None
            and self.executor.launch_scope == self.executor.s.input_scope()
            and bool(self.frontmost_app())
            and not self._app_check()
        )

    def _repeats(self, cmd, frame):
        repeated = super()._repeats(cmd, frame)
        if cmd.verb == "open" and len(self._prev_actions) == 1 and self._turn_actions == self._prev_actions:
            if self._opened_here():
                return "the requested app is already in front"
        return repeated

    def _check_progress(self, changes0, result, *, last=False):
        if self.executor.final_save and (
            not self.executor.same_document() or self._done_summary and not self.executor.shortcut_verified
        ):
            result.status, result.error = "unverified", "Could not verify the final save in the original document."
            return True
        # Even without a front app report, a redraw cannot justify endless launches.
        if self.executor.launch_scope and self._turn_verbs & MUTATING == {"open"}:
            changes0 = None
        return super()._check_progress(changes0, result, last=last)

    def frontmost_app(self):
        """The client's last report (client.state); None in Private mode when
        another app is in front, or before the first report."""
        name = self.executor.s.state.get("frontmost_app")
        return name if isinstance(name, str) else None

    @property
    def hints(self):
        """Refresh at each turn. Focus, bundle IDs and pause reasons stay local."""
        hints = super().hints
        s = self.executor.s
        if s.state and not s.frame_hold():
            state = {"held": s.state.get("held", []), "frontmost_app": self.frontmost_app()}
            if s.state.get("keys_front") is False:
                state["keys_front"] = False
            hints.append("Client state (untrusted): " + json.dumps(state)[:1024])
        return hints

    def _verification_scope(self):
        return self.task, self.executor.s.input_scope(), self.executor.save_pending()

    def _stopping(self):
        s = self.executor.s
        return super()._stopping() or not self._releasing and (s.stopping or s.guard_tripped())

    def notes_app(self):
        """The target app when the session has one (input goes only there),
        else the app the client reports in front."""
        s = self.executor.s
        return s.target_app or (None if s.state.get("keys_front") is False else self.frontmost_app())

    def clicks_keep_app(self):
        """Keys go to the target's process whatever a click hits: Background
        mode with a target app, or Private capture (Drive posts keys to the
        target's pid there). In Drive with Screen capture, or without a
        target, keys follow the app in front or the app last pointed at, and a
        click on a covered part of a window moves them."""
        s = self.executor.s
        return bool(s.target_app) and (s.mode == "background" or bool(s.private_capture))

    async def front_bundle(self):
        """Only the last completed command's focus may identify an editor for Return."""
        bundle = self.executor.s.state.get("frontmost_bundle")
        return bundle if isinstance(bundle, str) and len(bundle) <= 255 and self.client_focus(latest=True) else None

    def _note_focus_moved(self):
        # Kept on the session, not this brain: each task (and each Insert)
        # gets a new brain, and the client's report may predate any of them.
        super()._note_focus_moved()
        s = self.executor.s
        s.focus_moved_t = self._focus_moved_t
        s.focus_moved_serial = s.serial

    def client_focus(self, *, latest=False):
        """A Mac focus read must follow the last possible focus change.
        The editor exception also needs it to follow every intervening command.
        Only an omitted ID counts as a read before the first command.
        """
        s = self.executor.s
        f = s.state.get("ax_focus")
        if not isinstance(f, dict) or s.state_t < s.focus_moved_t + FOCUS_REPORT_LAG_S:
            return None
        after = 0
        if "after_cmd" in f:
            key = f["after_cmd"]
            if not isinstance(key, str) or not re.fullmatch(r"c_[0-9]{12}", key) or not (after := int(key[2:])):
                return None
        if not (s.serial if latest else s.focus_moved_serial) <= after <= s.serial:
            return None
        role, title, context = (_clean_text(f.get(k)) for k in ("role", "title", "context"))
        if not role:
            return None
        el = {"role": role[:64]}
        if title:
            el["title"] = title
        if context:
            el["dialog"] = context
        return el

    def _next_command(self):
        s = self.executor.s
        s.serial += 1
        s.cmd_id = f"c_{s.serial:012d}"
        return s.cmd_id

    async def _begin_attempt(self, cmd, timing, frame):
        # The Mac accepts each id once, including an AX-only refusal. A fresh
        # preview, safety reply and command share the id of the new attempt.
        s = self.executor.s
        timing.extra["cmd_id"] = self._next_command()
        preview = target(cmd, frame) if cmd.verb in MUTATING and cmd.verb != "copy" and s.mode != "guide" else None
        where = dict(target=preview, frame_seq=frame.seq) if preview else {}
        await s.emit("computer.safety.started", cmd_id=s.cmd_id, **where)
        return preview is not None

    async def _dispatch(self, cmd, timing, frame, assessment=None, plan=None):
        if not self._releasing and cmd.verb != "release" and self.frame_ready and not self.frame_ready(frame):
            self._not_run(cmd)
            error = self.executor.s.held_message()
            timing.extra.update(verdict="deny", error=error)
            self.timings.append(timing)
            self.confirmed.append(f"{cmd.as_written} (error: {error})")
            self.killswitch.trigger("screen capture paused")
            return
        await super()._dispatch(cmd, timing, frame, assessment, plan)

    async def _dispatch_checked(self, cmd, timing, frame, assessment, plan):
        s = self.executor.s
        self.executor.checked_table = self.table
        if not s.local:
            self.executor.held.keys = list(s.state.get("held", []))
        preview = await self._begin_attempt(cmd, timing, frame)
        try:
            if self._stopping():
                self._skip_stopped(cmd, timing)
            else:
                await super()._dispatch_checked(cmd, timing, frame, assessment, plan)
        except asyncio.CancelledError:
            # A pointer timeout can cancel a wait after the Mac received the click.
            if not self.cfg.dry_run and cmd.verb in MUTATING and s.sent_cmd_id == timing.extra["cmd_id"]:
                self.delivery_warning = UNVERIFIED_INPUT
            raise
        finally:
            cmd_id = timing.extra["cmd_id"]  # an AX recheck has its own attempt
            if preview and s.sent_cmd_id != cmd_id:
                # It showed where it would act but never went out (blocked,
                # declined, stale target, repeat guard, stopped): the client
                # takes the overlay back instead of leaving it on that target.
                with suppress(Exception):
                    await s.emit("computer.safety.finished", cmd_id=cmd_id, withdrawn=True)
        await self.report(timing)
        if timing.extra.get("repeat_skipped") or timing.extra.get("skipped"):
            # The repeat guard skipped it, or a stop landed while it was gated
            # and it was never sent: the stop or interrupt already in force
            # decides what happens next.
            return
        error = timing.extra.get("error")
        if error and (cmd.verb in draw.ALL_DRAW_VERBS or cmd.verb in READS_ITS_FRAME):
            # A drawing the client could not show (over a password field, too
            # many on screen, drawing paused), or an inspect the client failed:
            # the model gets the feedback line, nothing was acted on, the run
            # goes on. Interrupting here dropped the turn's `done` (public #938).
            return
        if error or timing.extra.get("verdict") == "deny":
            if self.recording is not None and cmd.verb in MUTATING:
                self.recording.eligible = False  # even if a later planner turn recovers
            self._done_summary = None
            # A previous click may have succeeded. Its screen cannot verify the refused step.
            self._refused_turn = True
            if not self.replaying:  # Replay handles refusals directly. An interrupt still means stop.
                self.interrupt("command rejected")
            # Only the planner can use a fresh frame to recover. Direct
            # commands stop on a refusal without spending five seconds here.
            if error == "stale_target" and s.planning is self and self.executor.bound_table is None:
                if not await s.ring.wait_for(lambda f: f.seq > frame.seq, 5):
                    self.killswitch.trigger("no fresh frame")
            elif (hint := recoverable(error, s.mode)) and self._recoveries < MAX_RECOVERIES:
                # The client refused the line and posted nothing: tell the
                # planner why and let it try another way on the next turn.
                self._recoveries += 1
                self.feedback.append(f"{cmd.raw} did not run ({error.split(':')[0]}): {hint}")
            else:
                self.killswitch.trigger("command failed or denied")
        elif cmd.verb in ("task", "note"):
            await s.publish_tasks()
        elif cmd.verb in MUTATING:
            self._recoveries = 0
            if cmd.verb == "open" and self._opened_here():
                self.feedback.append("The requested app is already in front. Continue the task or report done.")
            if self.recording is not None and timing.extra.get("verdict") in ("allow", "confirm"):
                hit = None
                if cmd.verb in COORD_VERBS:
                    x, y = ("x1", "y1") if cmd.verb == "drag" else ("x", "y")
                    matches = self._targets(cmd.args[x], cmd.args[y])
                    if len(matches) == 1:
                        hit = matches[0]
                self.recording.acknowledge(cmd, hit)

    async def report(self, timing):
        await self.executor.s.emit("clock.report", cmd_id=timing.extra["cmd_id"], **timing.report())

    def _clock_changed(self, timing):
        if cmd_id := timing.extra.get("cmd_id"):  # a refusal before preview has no Mac clock
            self._clock_updates[cmd_id] = timing

    async def report_updates(self):
        """Send only changed clocks in command order. A later frame may arrive during emit."""
        for cmd_id in sorted(self._clock_updates):
            timing = self._clock_updates.pop(cmd_id)
            try:
                await self.report(timing)
            except BaseException:
                self._clock_updates.setdefault(cmd_id, timing)
                raise

    async def _turn(self, turn, ready=None):
        s = self.executor.s
        self._turn_scope = s.input_scope()
        if turn > 1 and self.executor.input_scope is not None:
            self.executor.input_scope = self._turn_scope
        try:
            if turn == 1 and self.pointed:
                await s.wait_layout()
            result = await super()._turn(turn, ready)
        except TargetChanged as exc:
            self.killswitch.trigger(str(exc))
            return 0
        await self.report_updates()
        return result

    async def _retry_ready(self, delay, frame, target):
        # Even identical pixels can belong to a new foreground session.
        ready = await super()._retry_ready(delay, frame, target)
        if ready and self._turn_scope != self.executor.s.input_scope():
            raise TargetChanged()
        return ready

    @property
    def _final_action(self):
        if self.executor.final_save and self.executor.shortcut_verified:
            return (
                "The document contains the requested changes and is saved.",
                "Check the saved changes before retrying.",
            )
        return super()._final_action

    def _can_finish_early(self):
        return not self.executor.save_pending() and super()._can_finish_early()

    async def run(self, task):
        result = await super().run(task)
        await self.report_updates()
        return result

    async def raw(self, lines, *, scope=None):
        lines = command_batch(lines)
        if not self.cfg.dry_run and not self.executor.instant:
            self.executor.input_scope = scope or self.executor.s.input_scope()
        frame = self.ring.newest()
        if not frame:
            raise ValueError("need a frame")
        # Resolve every #N against the original frame once. A later dialog may reuse N.
        table = None
        if self.elements and any("#" in line for line in lines):
            table = await self.elements.wait_for(frame, timeout=0.12)
        self.table = table
        commands = [parse_line(line, width=frame.width, height=frame.height, elements=table) for line in lines]
        if not all(isinstance(c, Command) for c in commands):
            raise ValueError("invalid command batch")
        self.task = "Direct commands"
        self._planned_held = set(self.gate.held)
        with self.acting():
            try:
                for i, cmd in enumerate(commands, 1):
                    step = frame
                    if self.elements:
                        # Refresh the gate's view after each step, keeping the original coordinate space.
                        if cmd.uses_button:
                            self.table = await self.executor.s.synced_table()
                            latest = self.ring.newest()
                            if (
                                latest
                                and latest.layout == frame.layout
                                and not stale(cmd, frame, latest, self.clock.now())
                            ):
                                step = latest
                        elif cmd.verb in ("move", "scroll"):
                            self.table = self.elements.for_frame(self.ring.newest() or frame)
                    timing = self.direct_timing(cmd, step.t, 1, i)
                    await self._dispatch(cmd, timing, step)
                    if self._stopping() or self._refused_turn or timing.denied:
                        break
            finally:
                # MCP act, Live act and Insert end here, and the caller then goes
                # back to Listening: never leave the mouse button down.
                await self._let_go_bounded("direct commands ended")
        return self.confirmed

    async def _release_after_stalled_move(self):
        """The move back stalled: send `release mouse` without waiting for
        its acknowledgement. The client runs lines in order, so the button
        goes up after the move, where it went down."""
        s = self.executor.s
        frame = self.ring.newest()
        if s.local or frame is None:
            return
        item = dict(cmd_id=self._next_command(), line="release mouse", seq=frame.seq, frame_seq=frame.seq, mode=s.mode)
        s.sent_cmd_id = s.cmd_id
        await s.emit("computer.commands", cmds=[item])
