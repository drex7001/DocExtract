"""Streaming `multipart/form-data` reading for uploads (ARCHITECTURE.md §9, D-026).

python-multipart is a push parser (bytes in, callbacks out); `MultipartReader` turns it into a
pull API over the ASGI body stream: `next_part()` returns each part's headers, and the part's data is
read chunk by chunk (`Part.stream()`), so a 20 MB file flows straight into the BlobStore without
being held in memory. A part must be consumed before asking for the next one.
"""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Union

from python_multipart.exceptions import MultipartParseError
from python_multipart.multipart import MultipartParser, parse_options_header


class MultipartError(ValueError):
    """The body is not valid multipart/form-data."""


class BodyTooLargeError(Exception):
    """More bytes than the reader was allowed to accept."""


class PartTooLargeError(Exception):
    """A text field exceeded its size limit."""

    def __init__(self, name: str, limit: int) -> None:
        super().__init__(f"field {name!r} exceeds {limit} bytes")
        self.name = name
        self.limit = limit


def parse_boundary(content_type: str | None) -> bytes:
    kind, options = parse_options_header(content_type or "")
    boundary = options.get(b"boundary")
    if kind != b"multipart/form-data" or not boundary or len(boundary) > 200:
        raise MultipartError("send the upload as multipart/form-data")
    return boundary


Headers = list[tuple[bytes, bytes]]
# (kind, payload): ("headers", Headers) | ("data", bytes) | ("end", b"") | ("done", b"")
Event = tuple[str, Union[bytes, Headers]]  # noqa: UP007 - a type alias evaluated at runtime


def _text(value: bytes | None) -> str | None:
    return value.decode("utf-8", errors="replace") if value is not None else None


@dataclass
class Part:
    name: str
    filename: str | None
    content_type: str | None
    _reader: MultipartReader = field(repr=False)
    _consumed: bool = field(default=False, repr=False)

    async def stream(self) -> AsyncIterator[bytes]:
        if self._consumed:
            raise RuntimeError("part already consumed")
        self._consumed = True
        while True:
            event = await self._reader._next_event()
            if event[0] == "end":
                return
            if event[0] != "data" or not isinstance(event[1], bytes):
                raise MultipartError("malformed multipart body")
            yield event[1]

    async def read(self, limit: int) -> bytes:
        data = bytearray()
        async for chunk in self.stream():
            data += chunk
            if len(data) > limit:
                raise PartTooLargeError(self.name, limit)
        return bytes(data)

    async def drain(self) -> None:
        if not self._consumed:
            async for _ in self.stream():
                pass


class MultipartReader:
    def __init__(self, body: AsyncIterator[bytes], boundary: bytes, *, max_body_bytes: int) -> None:
        self._body = body.__aiter__()
        self._max_body_bytes = max_body_bytes
        self._received = 0
        self._eof = False
        self._events: deque[Event] = deque()
        self._headers: Headers = []
        self._header_field = bytearray()
        self._header_value = bytearray()
        self._current: Part | None = None
        self._parser = MultipartParser(
            boundary,
            callbacks={
                "on_part_begin": self._on_part_begin,
                "on_header_field": self._on_header_field,
                "on_header_value": self._on_header_value,
                "on_header_end": self._on_header_end,
                "on_headers_finished": self._on_headers_finished,
                "on_part_data": self._on_part_data,
                "on_part_end": self._on_part_end,
                "on_end": self._on_end,
            },
        )

    # -- python-multipart callbacks (synchronous, called from parser.write) --------------------

    def _on_part_begin(self) -> None:
        self._headers = []

    def _on_header_field(self, data: bytes, start: int, end: int) -> None:
        self._header_field += data[start:end]

    def _on_header_value(self, data: bytes, start: int, end: int) -> None:
        self._header_value += data[start:end]

    def _on_header_end(self) -> None:
        self._headers.append((bytes(self._header_field).lower(), bytes(self._header_value)))
        self._header_field.clear()
        self._header_value.clear()

    def _on_headers_finished(self) -> None:
        # Snapshot now: one body chunk can hold several parts, so the parser may already be reading
        # the next part's headers by the time this event is consumed.
        self._events.append(("headers", list(self._headers)))

    def _on_part_data(self, data: bytes, start: int, end: int) -> None:
        if end > start:
            self._events.append(("data", bytes(data[start:end])))

    def _on_part_end(self) -> None:
        self._events.append(("end", b""))

    def _on_end(self) -> None:
        self._events.append(("done", b""))

    # -- pull API -----------------------------------------------------------------------------

    async def _next_event(self) -> Event:
        while not self._events:
            if self._eof:
                raise MultipartError("the multipart body ended unexpectedly")
            chunk = await anext(self._body, None)
            if chunk is None:
                self._eof = True
                continue
            self._received += len(chunk)
            if self._received > self._max_body_bytes:
                raise BodyTooLargeError
            try:
                self._parser.write(chunk)
            except MultipartParseError as exc:
                raise MultipartError("malformed multipart body") from exc
        return self._events.popleft()

    async def next_part(self) -> Part | None:
        """The next part, or None after the closing boundary."""
        if self._current is not None and not self._current._consumed:
            raise RuntimeError("consume the previous part first")
        event = await self._next_event()
        if event[0] == "done":
            return None
        if event[0] != "headers" or isinstance(event[1], bytes):
            raise MultipartError("malformed multipart body")
        headers = dict(event[1])
        kind, options = parse_options_header(headers.get(b"content-disposition", b""))
        name = _text(options.get(b"name"))
        if kind != b"form-data" or not name:
            raise MultipartError("every part needs Content-Disposition: form-data with a name")
        self._current = Part(
            name=name,
            filename=_text(options.get(b"filename")),
            content_type=_text(headers.get(b"content-type")),
            _reader=self,
        )
        return self._current
