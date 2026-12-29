"""Link commands use the normal gate. No browser, mail app or provider is run."""

import asyncio

import pytest

from letitcook import instant
from letitcook.commands import Command, Rejected, parse_line, quote
from letitcook.safety.gate import SafetyGate
from letitcook.server.session import HEADER
from letitcook.tasks.routines import SEARCH_TITLE
from test_brain import make
from test_instant import NoNetwork, ack, client, send, until


@pytest.mark.parametrize(
    "request_text, address",
    [
        ("open example.com", "https://example.com"),
        ("Open Amazon.com.", "https://Amazon.com"),
        ("please open example.org:8443.", "https://example.org:8443"),
        ("Open github.com/trending", "https://github.com/trending"),
        ('please open "example.com/path?q=one&sort=two#top"', "https://example.com/path?q=one&sort=two#top"),
        ("open http://example.org:8080/a", "http://example.org:8080/a"),
        ("open https://example.org/a!", "https://example.org/a!"),
        ("open HTTPS://example.org", "HTTPS://example.org"),
        ("open example.org:8443/path", "https://example.org:8443/path"),
        (
            "open mailto:me@example.org?subject=Hi%20there&body=Hello",
            "mailto:me@example.org?subject=Hi%20there&body=Hello",
        ),
    ],
)
def test_instant_link_is_one_gated_command(request_text, address):
    lines = instant.plan(instant.match(request_text), 640, 400)
    assert lines == ["open " + quote(address)]
    command = parse_line(lines[0])
    assert isinstance(command, Command) and command.args["text"] == address
    assert SafetyGate().needs_risk_check(command)


@pytest.mark.parametrize("address", ["file:///tmp/test", "ftp://example.org", "custom:abc", "data:text/plain,hello"])
def test_unknown_scheme_never_falls_back_to_a_planner(address):
    cmd = parse_line("open " + quote(address))
    assert isinstance(cmd, Rejected) and "open_scheme_refused" in cmd.reason
    with pytest.raises(instant.InstantError, match="open_scheme_refused"):
        instant.plan(instant.match("open " + address), 640, 400)


@pytest.mark.parametrize(
    "address",
    [
        "https:///missing",
        "http://user@example.org",
        "https://example.org:99999",
        "https://example.org:/account",
        "https://example.org:999999999999999999999999/",
        "https://example.org/%00",
        "https://example.org/%zz",
        "https://example.org/a b",
        "mailto://other@example.org",
        "mailto:a@example.org?attach=example",
        "mailto:a@example.org?subject=test%0D%0Aheader",
        "mailto:missing",
    ],
)
def test_malformed_link_is_rejected(address):
    assert isinstance(parse_line("open " + quote(address)), Rejected)


def test_app_folder_and_longer_tasks_keep_their_meaning():
    for name in ["Safari.app", "com.apple.Safari", "README.md", "Downloads", "~/example.com", "/tmp/example.org"]:
        assert instant.match("open " + name).text == name
    assert instant.match("open example.com and find the docs") is None


def test_sentence_punctuation_only_leaves_a_bare_domain():
    # Quoted addresses are exact, and a path may really end in punctuation.
    assert instant.match('open "example.com."') is None
    assert instant.match("open example.com/path.").text == "https://example.com/path."
    # Local names keep their meaning with a dictated full stop.
    assert instant.match("open Safari.app.").text == "Safari.app"
    assert instant.match("open Notes.").text == "Notes"


def test_open_with_a_full_stop_follows_the_lead_rule():
    # The release lead's rule for public #923: an app name always wins first;
    # the URL fallback needs a host with a real TLD after stripping one
    # trailing period, and opens https only.
    assert instant.match("Open Notes.").text == "Notes"
    assert instant.match("open Notes.app.").text == "Notes.app"
    assert instant.match("open com.apple.Notes.").text == "com.apple.Notes"
    assert instant.match("open Amazon.com.").text == "https://Amazon.com"
    assert instant.match("open news.bbc.co.uk.").text == "https://news.bbc.co.uk"
    # Only one period comes off, and only a period.
    assert not instant.match("open Amazon.com..").text.startswith("https://")
    assert not instant.match("open example.com!").text.startswith("https://")
    # A name without a real TLD stays a name for the client to resolve.
    for name in ["budget.csv", "notes.notatld", "photo.heic"]:
        assert instant.match(f"open {name}.").text == name
        assert instant.match(f"open {name}").text == name
    # An explicit http link is never upgraded or stripped.
    assert instant.match("open http://example.com.").text == "http://example.com."


def test_tld_list_is_the_iana_root_zone():
    from letitcook.tlds import TLDS

    assert {"com", "org", "io", "uk", "de", "dev", "app"} <= TLDS
    assert not {"csv", "notatld", "heic", "local", "localhost"} & TLDS
    assert all(t.isascii() and t.isalpha() and t.islower() for t in TLDS)
    assert len(TLDS) > 1000


def test_url_is_not_compared_to_the_frontmost_app_name():
    brain, _, backend, _ = make('open "https://example.org"\ndone "opened"\n', dry_run=False, verify_done=False)
    brain.frontmost_app = lambda: "Safari"
    result = asyncio.run(brain.run("show the site"))
    assert result.timings[0].command == 'open "https://example.org"'
    assert result.timings[0].extra["verdict"] == "allow"
    assert brain._app_check() is None
    assert not backend.posted


def test_wire_opens_without_planner_and_refuses_unknown_scheme():
    async def run():
        async with client("dry-run", decider="local") as (ws, session):
            await send(ws, "input.text.append", text="open example.com")
            command = (await until(ws, "computer.commands"))["cmds"][0]
            assert command["line"] == 'open "https://example.com"' and command["mode"] == "dry-run"
            await ack(ws, command)
            await asyncio.wait_for(session.job, 2)
            await send(ws, "input.text.append", text="open custom:unknown")
            assert "open_scheme_refused" in (await until(ws, "error", code="instant"))["message"]
            await asyncio.wait_for(session.job, 2)

    asyncio.run(asyncio.wait_for(run(), 6))


@pytest.mark.parametrize("mode", ["drive", "background"])
@pytest.mark.parametrize("destination", [None, "matched", "wrong", True, "https://example.org/account"])
def test_web_shortcut_needs_a_destination_receipt_and_never_repeats(monkeypatch, mode, destination):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode) as (ws, s):
            await s.start("Open https://example.org/account", user=True)
            (command,) = (await until(ws, "computer.commands"))["cmds"]
            receipt = {"open": "url", "via": "workspace"}
            if destination is not None:
                receipt["destination"] = destination
            await ack(ws, command, observed=receipt)
            await asyncio.wait_for(s.job, 1)
            ok = destination == "matched"
            assert (s.serial, len(s.pending)) == (1, 0)
            assert bool(s.unverified) == (not ok)
            final = await until(ws, "task.updated", state="done" if ok else "stopped")
            assert final["outcome"] == ("completed" if ok else "unverified")

    asyncio.run(asyncio.wait_for(run(), 3))
    assert not net.calls


@pytest.mark.parametrize(
    "words,link",
    [
        ("Search YouTube for fresh pasta", "www.youtube.com/results?search_query=fresh+pasta"),
        ('Please search Google for "Maple 3".', "www.google.com/search?q=Maple+3"),
        ("Search Wikipedia for Swift UI", "en.wikipedia.org/wiki/Special:Search?search=Swift+UI"),
        ("帮我在 Git Hub 搜一下 Swift", "github.com/search?q=Swift"),
        ("请在谷歌上搜索天气", "www.google.com/search?q=%E5%A4%A9%E6%B0%94"),
        ("请在谷歌上搜寻天气", "www.google.com/search?q=%E5%A4%A9%E6%B0%94"),
        ("用維基百科搜尋「食譜」", "zh.wikipedia.org/wiki/Special:Search?search=%E9%A3%9F%E8%AD%9C"),
    ],
)
def test_site_search_uses_one_fixed_https_destination(words, link):
    intent = instant.site_search(words)
    assert instant.plan(intent, 640, 400) == [f'open "https://{link}"']
    assert intent.site[0].partition("/")[0] == link.partition("/")[0]
    assert instant.match(words) is None  # ordinary command parsing never authorizes a site request


@pytest.mark.parametrize(
    "words",
    [
        "Don't search GitHub for Maple",
        "Never search Wikipedia for Maple",
        "不要在谷歌搜索天气",
        "Search Google for",
        "search Google for foo@example.org",
        "Search Google for api key",
        "Search Google for 1234 cats",
        "Search Google for a&b",
        "Search Google for ab%20cd",
        "Search Google for Maple then click the first link",
        "Search YouTube for Maple actually Plum",
        'Search Google for "Maple" and "Plum"',
        "Search YouTube for snow\npress return",
        "在谷歌搜索密码",
        "在谷歌搜索天气然后打开网页",
        "在谷歌搜索苹果在点击链接",
        "在谷歌搜索苹果再点击链接",
        "在谷歌搜索苹果在打开网页",
        "在谷歌搜索天气發送郵件",
        "在 YouTube 搜寻熊猫播放影片",
        "在谷歌搜索新闻不对",
        "在谷歌搜索" + "天气" * 17,
    ],
)
def test_no_unsafe_or_ambiguous_site_request_reaches_a_planner(monkeypatch, words):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("drive", capabilities=["search.site"]) as (ws, s):
            await send(ws, "input.text.append", text=words)
            await until(ws, "error", code="instant")
            assert not s.pending and not s.serial and not s.tasks.list()

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("mode", ["drive", "background"])
@pytest.mark.parametrize("result", ["approved", "refused", "changed", "held", "stop", "unknown", "invalid", "live"])
def test_site_search_waits_for_real_review_and_hides_the_query(monkeypatch, tmp_path, mode, result):
    net = NoNetwork(monkeypatch)
    words = "Search GitHub for Maple"

    async def run():
        async with client(
            mode, capabilities=["search.site"], stt="fake:" + words, log_sessions=True, runs_dir=str(tmp_path)
        ) as (ws, s):
            s.confirmations = False
            await send(ws, "client.state", frontmost_app="Notes", front_revision=3)
            if mode == "drive":
                await ws.send(HEADER.pack(2, 0, 1) + b"\x00\x10\x00\xf0" * 24000)
                await send(ws, "input.audio.end")
            else:
                await send(ws, "input.text.append", text=words)
            active = await until(ws, "task.updated", state="active")
            assert active["title"] == SEARCH_TITLE
            prompt = await until(ws, "confirm.request")
            assert prompt["summary"] == "Send “Maple” to github.com in your browser?"
            assert (
                prompt["cmd_id"] is None and prompt["search_term"] == "Maple" and prompt["search_host"] == "github.com"
            )
            assert not s.acted and s.pending.keys() == {prompt["confirm_id"]}
            await send(ws, "confirm.reply", confirm_id="old", approved=True)
            if result == "stop":
                await send(ws, "input.text.append", text="Stop")
            if result == "changed":
                await send(ws, "client.state", frontmost_app="Mail", front_revision=4)
                await send(ws, "client.state", frontmost_app="Notes", front_revision=5)
            if result == "held":
                await send(ws, "client.state", frontmost_app="Notes", front_revision=3, held=["cmd"])
            if result == "live":
                s._live_generation += 1
            edit = {"correction": "Other"} if result == "invalid" else {}
            await send(ws, "confirm.reply", confirm_id=prompt["confirm_id"], approved=result != "refused", **edit)
            if result in ("approved", "unknown"):
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                assert cmd["line"] == 'open "https://github.com/search?q=Maple"' and s.serial == 1
                if mode == "drive":
                    assert cmd["front_revision"] == 3
                receipt = dict(open="url", via="workspace")
                if result == "approved":
                    receipt["destination"] = "matched"
                await ack(ws, cmd, observed=receipt)
            final = await until(ws, "task.updated", state="done" if result == "approved" else "stopped")
            assert len(s.acted) == int(result in ("approved", "unknown")) and not s.pending
            assert not s.history and "routine" not in final and final["title"] == SEARCH_TITLE
            for stored in [str(final), str(s.acted), str(s.action_times), s.telemetry.path.read_text()]:
                assert "Maple" not in stored and "github.com" not in stored

    asyncio.run(asyncio.wait_for(run(), 5))
    assert not net.calls


@pytest.mark.parametrize("result", ["accept", "cancel", "twice", "changed", "private", "url", "multi"])
def test_a_site_edit_is_one_replacement_under_a_new_approval(monkeypatch, tmp_path, result):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("drive", capabilities=["search.site"], log_sessions=True, runs_dir=str(tmp_path)) as (ws, s):
            await send(ws, "client.state", frontmost_app="Notes", front_revision=7)
            await send(ws, "input.text.append", text="Search GitHub for swiftqi")
            first = await until(ws, "confirm.request")
            invalid = {"private": "my password", "url": "https://google.com", "multi": "Swift then click the link"}
            term = invalid.get(result, "Swift UI")
            await send(ws, "confirm.reply", confirm_id=first["confirm_id"], approved=False, correction=term)
            if result not in invalid:
                second = await until(ws, "confirm.request")
                assert second["summary"] == "Send “Swift UI” to github.com in your browser?"
                assert second["search_host"] == "github.com" and "search_term" not in second
                assert second["confirm_id"] != first["confirm_id"] and not s.serial
                await send(ws, "confirm.reply", confirm_id=first["confirm_id"], approved=True)
                if result == "changed":
                    await send(ws, "client.state", frontmost_app="Mail", front_revision=8)
                extra = {"correction": "Again"} if result == "twice" else {}
                await send(
                    ws,
                    "confirm.reply",
                    confirm_id=second["confirm_id"],
                    approved=result in ("accept", "changed"),
                    **extra,
                )
            if result == "accept":
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                assert cmd["line"] == 'open "https://github.com/search?q=Swift+UI"'
                await ack(ws, cmd, observed=dict(open="url", via="workspace", destination="matched"))
            final = await until(ws, "task.updated", state="done" if result == "accept" else "stopped")
            assert s.serial == int(result == "accept") and not s.pending and not s.history
            stored = str(final) + s.telemetry.path.read_text()
            assert "swiftqi" not in stored and term not in stored and "github.com" not in stored

    asyncio.run(asyncio.wait_for(run(), 5))
    assert not net.calls


@pytest.mark.parametrize(
    "cause", ["external", "hidden", "secure", "private", "target", "mcp", "planner", "history", "list", "live"]
)
def test_no_site_search_from_other_callers_or_capture_scopes(monkeypatch, cause):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client("background", capabilities=["search.site"]) as (ws, s):
            words = "Search Google for fresh pasta"
            if cause == "external":
                s.owner = False
            if cause == "hidden":
                s.capabilities.clear()
            if cause == "secure":
                s.state["controls_hidden"] = True
            if cause == "private":
                s.capture_mode = "app"
            if cause == "target":
                s.target_app = "Mail"
            if cause == "live":
                s._opening = asyncio.current_task()
            if cause == "list":
                await s.start_list(["Open Notes", words], None)
                await until(ws, "error", code="checklist")
            else:
                with pytest.raises(instant.InstantError):
                    await s.start(
                        words,
                        user=cause != "mcp",
                        replay=cause == "history",
                        provider=s.cfg.provider if cause == "planner" else None,
                    )
            s._opening = None
            assert not s.pending and not s.tasks.list() and s.job is None

    asyncio.run(run())
    assert not net.calls


@pytest.mark.parametrize("mode", ["drive", "dry-run"])
def test_missing_consent_never_opens_a_browser(monkeypatch, mode):
    net = NoNetwork(monkeypatch)

    async def run():
        async with client(mode, capabilities=["search.site"]) as (ws, s):
            request = s.request

            async def expire(key, kind, timeout, **data):
                if kind == "confirm.request":
                    assert mode == "drive"
                    timeout = 0.01
                return await request(key, kind, timeout, **data)

            s.request = expire
            await send(ws, "input.text.append", text="在谷歌搜索天气")
            if mode == "drive":
                review = await until(ws, "confirm.request")
                assert "天气" in review["summary"] and "www.google.com" in review["summary"]
                await until(ws, "task.updated", state="stopped")
                await send(ws, "confirm.reply", confirm_id=review["confirm_id"], approved=True)
                assert not s.acted
            else:
                (cmd,) = (await until(ws, "computer.commands"))["cmds"]
                assert cmd["mode"] == "dry-run" and "%E5%A4%A9%E6%B0%94" in cmd["line"]
                await ack(ws, cmd, observed=dict(via="dry-run"))
                await until(ws, "task.updated", state="done")
            await asyncio.wait_for(s.job, 1)
            assert not s.pending

    asyncio.run(asyncio.wait_for(run(), 4))
    assert not net.calls
