"""Mac session tasks and the CLI's persistent task history."""

from __future__ import annotations

import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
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


@dataclass(frozen=True, slots=True)
class Task:
    id: int
    title: str
    status: str


class _TaskUpdates:
    on_change: Callable[[int, str | None], None] | None = None

    def changed(self, key: int, previous: str | None = None) -> None:
        """A session observes transitions. New tasks and notes always need delivery."""
        if self.on_change:
            self.on_change(key, previous)

    def activate(self, task_id: int) -> Task | None:
        return self._set_status(task_id, "active", "task_activate")

    def done(self, task_id: int) -> Task | None:
        return self._set_status(task_id, "done", "task_done")

    def note(self, text: str, task_id: int | None = None) -> None:
        if task_id is None and (active := self.active()):
            task_id = active.id
        self.note_for(task_id, text)


class SessionTasks(_TaskUpdates):
    """One session on one event loop. IDs increase across all Mac connections."""

    def __init__(self, next_id: Callable[[], int] | None = None):
        self.next_id = next_id
        self.closed = False
        self._tasks: dict[int, Task] = {}
        self._open: set[int] = set()
        self._active: Task | None = None
        self._notes: dict[int | None, list[str]] = {None: []}

    def close(self) -> None:
        self.closed = True
        self.on_change = self._active = None
        self._tasks.clear()
        self._open.clear()
        self._notes.clear()

    def add(self, title: str, activate: bool = False) -> Task:
        if self.closed:
            raise ValueError("task session closed")
        key = self.next_id() if self.next_id else len(self._tasks) + 1
        if self._tasks and key <= next(reversed(self._tasks)):
            raise ValueError("task IDs must increase")
        return self._save(Task(key, title, "active" if activate or self._active is None else "queued"))

    def _set_status(self, task_id: int, status: str, kind: str) -> Task | None:
        task = self.get(task_id)
        if task is None or task.status == status:
            return task
        return self._save(Task(task_id, task.title, status), task.status)

    def _save(self, task: Task, previous: str | None = None) -> Task:
        # Publish after both snapshots are current, including a displaced active task.
        old = self._active if task.status == "active" else None
        if old:
            self._tasks[old.id] = Task(old.id, old.title, "queued")
        if task.status == "active":
            self._active = task
        elif previous == "active":
            self._active = None
        self._tasks[task.id] = task
        if task.status == "done":
            self._open.discard(task.id)
        else:
            self._open.add(task.id)
        if old:
            self.changed(old.id, "active")
        self.changed(task.id, previous)
        return task

    def get(self, task_id: int) -> Task | None:
        return self._tasks.get(task_id) if type(task_id) is int else None

    def active(self) -> Task | None:
        return self._active

    def list(self, status: str | None = None) -> list[Task]:
        return [t for t in self._tasks.values() if not status or t.status == status]

    def recent(self, limit: int) -> list[Task]:
        return list(islice(reversed(self._tasks.values()), limit if limit >= 0 else None))[::-1]

    def note_for(self, task_id: int | None, text: str) -> None:
        if self.closed:
            raise ValueError("task session closed")
        self._notes[None].append(text)
        if task_id is not None:
            self._notes.setdefault(task_id, []).append(text)
            self.changed(task_id)

    def notes(self, task_id: int | None = None, limit: int = 10) -> list[str]:
        rows = self._notes.get(task_id, [])
        if limit < 0:
            return rows.copy()
        return rows[-limit:] if limit else []

    def summary(self) -> str:
        return "\n".join(f"#{i} [{self._tasks[i].status}] {self._tasks[i].title}" for i in sorted(self._open)) or "none"


class TaskStore(_TaskUpdates):
    """SQLite keeps CLI requests consistent between processes."""

    def __init__(self, path: str | Path = ":memory:", session: str = "", next_id: Callable[[], int] | None = None):
        import sqlite3

        self.persistent = str(path) != ":memory:"
        if self.persistent:
            # Private like the brain's control socket, which shares this folder.
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path))
        try:
            self.db.executescript(SCHEMA)
        except BaseException:
            self.db.close()
            raise
        self.session = session
        self.next_id = next_id

    def close(self) -> None:
        self.on_change = None
        self.db.close()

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
                task = Task(task_id, task.title, status)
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
