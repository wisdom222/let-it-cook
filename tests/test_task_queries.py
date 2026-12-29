"""Task reads should skip unrelated history."""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from letitcook.tasks import SessionTasks, TaskStore


@pytest.mark.parametrize("broken", ["database", "log"])
def test_failed_setup_releases_the_task_database(tmp_path, monkeypatch, broken):
    from letitcook.config import Config
    from letitcook.server.session import Session

    opened = []
    connect = sqlite3.connect

    def track(*args, **kwargs):
        opened.append(connect(*args, **kwargs))
        return opened[-1]

    monkeypatch.setattr(sqlite3, "connect", track)
    path = tmp_path / "bad"
    path.write_bytes(b"bad file" * 100)
    if broken == "database":
        with pytest.raises(sqlite3.DatabaseError):
            TaskStore(path)
    else:
        with pytest.raises(OSError):
            Session(Config(log_sessions=True, runs_dir=str(path)))
        assert not opened
    for db in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            db.execute("SELECT 1")


def test_mac_updates_match_sqlite_without_sharing_mutable_snapshots():
    def run(store):
        events = []
        store.on_change = lambda key, before: events.append((key, before, store.active(), store.get(key)))
        first, second = store.add("first"), store.add("next")
        store.note_for(None, "unassigned")
        store.note("attached")
        store.activate(second.id)
        store.activate(second.id)
        third = store.add("priority", activate=True)
        store.done(first.id)
        store.done(third.id)
        store.activate(first.id)
        store.note("result")
        assert first.status == "active" and second.status == "queued" and third.status == "active"
        assert not store.done(999) and not store.activate(999)
        store.notes(first.id).clear()
        return (
            events,
            store.list(),
            store.list("queued"),
            store.summary(),
            store.recent(2),
            store.notes(first.id),
            store.notes(),
            store.notes(limit=0),
            store.notes(limit=2),
        )

    with closing(TaskStore()) as disk, closing(SessionTasks()) as mac:
        assert run(mac) == run(disk)


def test_closed_session_cannot_recreate_tasks_or_attach_a_late_note():
    with closing(SessionTasks()) as store:
        first = store.add("original")
        store.note("private")
        assert store.get(True) is None and store.get(1.0) is None
    assert not store.list() and not store.notes() and not store.get(first.id)
    assert not store.active() and store.summary() == "none"
    with pytest.raises(ValueError, match="closed"):
        store.add("late")
    with pytest.raises(ValueError, match="closed"):
        store.note("late")


def test_reused_id_cannot_displace_the_active_task():
    with closing(SessionTasks(next_id=lambda: 41)) as store:
        first = store.add("first")
        with pytest.raises(ValueError):
            store.add("other", activate=True)
        assert store.active() == first and store.recent(1) == [first]


def test_session_notes_skip_unrelated_tasks():
    with closing(TaskStore()) as store:
        first = store.add("first")
        second = store.add("second")
        store.note_for(first.id, "first")
        for i in range(2000):
            store.note_for(second.id, str(i))
        store.note_for(None, "unassigned")

        # Interrupt a full scan well before it can visit all 2,000 unrelated rows.
        store.db.set_progress_handler(lambda: 1, 1000)
        assert store.notes(first.id) == ["first"]
        assert store.notes(second.id) == [str(i) for i in range(1990, 2000)]
        assert store.notes(second.id + 1) == []
        assert store.notes(limit=3) == ["1998", "1999", "unassigned"]


def test_summary_fetches_only_unfinished_tasks_in_id_order(tmp_path):
    with closing(TaskStore(tmp_path / "tasks.sqlite")) as store:
        finished = store.add("finished")
        queued = store.add("waiting")
        active = store.add("current", activate=True)
        store.done(finished.id)
        fetched = []

        def record_row(cursor, row):
            fetched.append(row)
            return row

        store.db.row_factory = record_row
        assert store.summary() == f"#{queued.id} [queued] waiting\n#{active.id} [active] current"
        assert len(fetched) == 2

        store.done(queued.id)
        store.done(active.id)
        fetched.clear()
        assert store.summary() == "none"
        assert not fetched


def test_session_planning_and_switches_skip_completed_history():
    with closing(TaskStore()) as store:
        for i in range(2000):
            store.done(store.add(str(i)).id)
        first, second = store.add("one"), store.add("two")
        assert store.db.execute("SELECT count(*) FROM history").fetchone() == (0,)
        store.db.set_progress_handler(lambda: 1, 1000)
        assert store.active() == first
        store.activate(second.id)
        assert store.summary() == f"#{first.id} [queued] one\n#{second.id} [active] two"


@pytest.mark.parametrize("action", ["add", "activate", "done", "note"])
def test_failed_write_leaves_no_pending_status_or_notification(tmp_path, action):
    path = tmp_path / "tasks.sqlite"
    with closing(TaskStore(path)) as store:
        first, second = store.add("opened"), store.add("later")
        events = []
        store.on_change = lambda *args: events.append(args)
        table = "notes" if action == "note" else "history"
        store.db.execute(f"CREATE TRIGGER reject BEFORE INSERT ON {table} BEGIN SELECT RAISE(FAIL,'full'); END")
        with pytest.raises(sqlite3.IntegrityError, match="full"):
            if action == "add":
                store.add("new", activate=True)
            elif action == "note":
                store.note("not saved")
            else:
                getattr(store, action)(second.id)
        assert not store.db.in_transaction
        assert not events
        assert store.list() == [first, second] and not store.notes()
        store.db.execute("DROP TRIGGER reject")
        store.note("next")
        assert events == [(first.id, None)]
    with closing(TaskStore(path)) as reopened:
        assert reopened.list() == [first, second]
        assert reopened.notes(first.id) == ["next"]


def test_activation_is_visible_to_another_reader_before_notifications(tmp_path):
    path = tmp_path / "tasks.sqlite"
    with closing(TaskStore(path)) as writer, closing(TaskStore(path)) as reader:
        first, second = writer.add("old"), writer.add("new")
        seen = []
        writer.on_change = lambda key, old: seen.append((key, old, reader.active().id))
        writer.activate(second.id)
        assert seen == [(first.id, "active", second.id), (second.id, "queued", second.id)]


def test_simultaneous_requests_only_choose_one_active_task(tmp_path):
    path = tmp_path / "tasks.sqlite"
    barrier = Barrier(4)

    def submit(index):
        with closing(TaskStore(path)) as writer:
            barrier.wait(timeout=5)
            return writer.add(str(index)).status

    with closing(TaskStore(path)) as reader, ThreadPoolExecutor(4) as pool:
        assert sorted(pool.map(submit, range(4))) == ["active", "queued", "queued", "queued"]
        assert len(reader.list("active")) == 1 and len(reader.list()) == 4


def test_a_reopened_store_skips_unrelated_history(tmp_path):
    path = tmp_path / "tasks.sqlite"
    with closing(TaskStore(path)) as writer:
        with writer.db:
            writer.db.executemany("INSERT INTO tasks VALUES (?, 'old', 'done', 1, 1)", ((i,) for i in range(2000)))
            writer.db.execute("INSERT INTO notes(task_id, text, created) SELECT id, title, created FROM tasks")
        task = writer.add("only open item")
        writer.note("current")
    with closing(TaskStore(path)) as store:
        store.db.set_progress_handler(lambda: 1, 1000)
        assert store.active() == task
        assert store.notes(task.id) == ["current"]
        assert store.summary() == f"#{task.id} [active] only open item"
