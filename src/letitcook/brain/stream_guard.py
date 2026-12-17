"""Deliver streamed commands once, in order, across gaps and retries."""

from __future__ import annotations

from io import StringIO

from ..providers.base import Delta

MAX_PENDING = 256


class StreamGuard:
    """Keep one reply. A retry must match the delivered prefix before extending it.

    Offsets count Unicode characters. Plain strings have no position, so even
    identical consecutive lines are intentional. Only overlaps need a read.
    """

    def __init__(self) -> None:
        self._reply = StringIO()
        self._pos = self.attempt = 0  # contiguous characters in the current attempt
        self._pending: dict[int, str] = {}
        self.repeats = self.reordered = self.restarts = 0
        self.diverged: str | None = None

    def __len__(self) -> int:
        return self._reply.tell()

    @property
    def text(self) -> str:
        return self._reply.getvalue()

    @property
    def missing(self) -> int:
        # A shorter retry cannot complete the old attempt's unfinished line.
        return len(self._pending) or int(self._pos < len(self))

    def feed(self, chunk: str) -> str:
        if self.diverged:
            return ""
        start = self._pos
        if isinstance(chunk, Delta):
            if chunk.attempt < self.attempt:
                self.repeats += 1
                return ""
            if chunk.attempt > self.attempt:
                self.attempt = chunk.attempt
                self.restarts += 1
                self._pos = 0
                self._pending.clear()
            start, chunk = chunk.offset, str(chunk)
            if start < 0:
                return self._stop("a chunk with a negative offset")
            if start > self._pos:
                if start in self._pending:
                    if self._pending[start] != chunk:
                        return self._stop("the same part of the reply arrived with different text")
                    self.repeats += 1
                elif len(self._pending) >= MAX_PENDING:
                    return self._stop("too many chunks out of order")
                else:
                    self._pending[start] = chunk
                    self.reordered += 1
                return ""

        before = self._reply.tell()
        if start == self._pos == before and not self._pending:
            self._pos += self._reply.write(chunk)
            return chunk

        while True:
            end = start + len(chunk)
            seen = min(end, self._reply.tell())
            if start < seen and self.text[start:seen] != chunk[: seen - start]:
                # Roll back this entire delivery, including newly closed gaps.
                self._reply.seek(before)
                self._reply.truncate()
                if start >= self._pos:
                    return self._stop("the model started its reply over with different lines")
                return self._stop("the same part of the reply arrived with different text")
            if end <= self._pos:
                self.repeats += 1
            else:
                self._pos = end
                self._reply.write(chunk[seen - start :])
            if not self._pending or (start := min(self._pending)) > self._pos:
                return self.text[before:]
            chunk = self._pending.pop(start)

    def _stop(self, why: str) -> str:
        self.diverged = why
        self._pending.clear()
        return ""
