"""Task store (SQLite): active / queued / done tasks, notes and history."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  status TEXT NOT NULL CHECK (status IN ('active','queued','done')),
  created REAL NOT NULL,
  updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER,
  text TEXT NOT NULL,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_id INTEGER,
  session TEXT,
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  created REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS notes_by_task ON notes(task_id);
CREATE INDEX IF NOT EXISTS active_task ON tasks(status) WHERE status='active';
CREATE INDEX IF NOT EXISTS open_tasks ON tasks(id) WHERE status!='done';
"""


@dataclass
class Task:
    id: int
    title: str
    status: str


class TaskStore:
    """Sessions share a process counter. Standalone stores use SQLite AUTOINCREMENT."""

    def __init__(self, path: str | Path = ":memory:", session: str = "", next_id: Callable[[], int] | None = None):
        self.persistent = str(path) != ":memory:"
        if self.persistent:
            # Private like the brain's control socket, which shares this folder.
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        self.db.executescript(SCHEMA)
        self.session = session
        self.next_id = next_id
        self.on_change: Callable[[int, str | None], None] | None = None

    def close(self) -> None:
        self.on_change = None
        self.db.close()

    def changed(self, key: int, previous: str | None = None) -> None:
        """A session observes transitions. New tasks and notes always need delivery."""
        if self.on_change:
            self.on_change(key, previous)

    @contextmanager
    def _edit(self):
        """Read under the writer lock and publish only committed transitions."""
        changes = []
        with self.db:
            if self.persistent:  # another CLI process may be choosing the active task
                self.db.execute("BEGIN IMMEDIATE")
            yield changes
        for key, previous in changes:
            self.changed(key, previous)

    def add(self, title: str, activate: bool = False) -> Task:
        with self._edit() as changes:
            now = time.time()
            status = "active" if activate or self.active() is None else "queued"
            if activate:
                self._deactivate(changes)
            key = self.db.execute(
                "INSERT INTO tasks (id, title, status, created, updated) VALUES (?,?,?,?,?)",
                (self.next_id() if self.next_id else None, title, status, now, now),
            ).lastrowid
            self._record("task_add", title, key)
            changes.append((key, None))
        return Task(key, title, status)

    def _deactivate(self, changes) -> None:
        rows = self.db.execute(
            "UPDATE tasks SET status='queued', updated=? WHERE status='active' RETURNING id", (time.time(),)
        )
        changes.extend((key, "active") for (key,) in rows)

    def activate(self, task_id: int) -> Task | None:
        return self._set_status(task_id, "active", "task_activate")

    def done(self, task_id: int) -> Task | None:
        return self._set_status(task_id, "done", "task_done")

    def _set_status(self, task_id: int, status: str, kind: str) -> Task | None:
        with self._edit() as changes:
            task = self.get(task_id)
            if task is None:
                return None
            if task.status != status:
                if status == "active":
                    self._deactivate(changes)
                self.db.execute("UPDATE tasks SET status=?, updated=? WHERE id=?", (status, time.time(), task_id))
                changes.append((task_id, task.status))
                task.status = status
            self._record(kind, "", task_id)
        return task

    def _tasks(self, clause: str, *args):
        rows = self.db.execute("SELECT id, title, status FROM tasks " + clause, args)
        return (Task(*row) for row in rows)

    def get(self, task_id: int) -> Task | None:
        return next(self._tasks("WHERE id=?", task_id), None)

    def active(self) -> Task | None:
        return next(self._tasks("WHERE status='active' ORDER BY updated DESC LIMIT 1"), None)

    def list(self, status: str | None = None) -> list[Task]:
        return list(self._tasks("WHERE status=? ORDER BY id", status) if status else self._tasks("ORDER BY id"))

    def recent(self, limit: int) -> list[Task]:
        """The last tasks, in the same order as list()."""
        return list(self._tasks("ORDER BY id DESC LIMIT ?", limit))[::-1]

    def note(self, text: str, task_id: int | None = None) -> None:
        if task_id is None:
            a = self.active()
            task_id = a.id if a else None
        self.note_for(task_id, text)

    def note_for(self, task_id: int | None, text: str) -> None:
        """Save to the chosen task. An unassigned note stays unassigned."""
        with self.db:
            self.db.execute("INSERT INTO notes (task_id, text, created) VALUES (?,?,?)", (task_id, text, time.time()))
        if task_id is not None:
            self.changed(task_id)

    def notes(self, task_id: int | None = None, limit: int = 10) -> list[str]:
        if task_id is None:
            rows = self.db.execute("SELECT text FROM notes ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self.db.execute("SELECT text FROM notes WHERE task_id=? ORDER BY id DESC LIMIT ?", (task_id, limit))
        return [r[0] for r in rows][::-1]

    def _record(self, kind: str, text: str, task_id: int) -> None:
        # Only the CLI keeps a separate history. Commit it together with the change.
        if self.persistent:
            self.db.execute(
                "INSERT INTO history (task_id, session, kind, text, created) VALUES (?,?,?,?,?)",
                (task_id, self.session, kind, text, time.time()),
            )

    def summary(self) -> str:
        rows = self.db.execute("SELECT id, title, status FROM tasks WHERE status!='done' ORDER BY id")
        return "\n".join(f"#{task_id} [{status}] {title}" for task_id, title, status in rows) or "none"
