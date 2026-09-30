"""Documents export (Appendix D: bulk CSV/XLSX export, D-033).

One row per document: the document's columns (id, status, template, file, pages, timestamps, …) followed
by its data flattened to dotted paths (`vendor.name`). The data columns are the union of the fields of
every template version in the export, in definition order. Arrays: a JSON cell in CSV; in XLSX each array
of objects gets its own sheet (one row per item, keyed by document id and position).

Money keeps its digits: CSV writes the stored decimal verbatim; XLSX stores numbers the way Excel does
(IEEE doubles, exact for amounts up to 15 significant digits) — XlsxWriter formats our Decimals with
`Decimal.__format__`, never through `float`. Text cells are guarded against spreadsheet formula injection
in CSV (a leading `=`, `+`, `-`, `@`, tab or carriage return gets a `'`); XLSX text cells are written as
strings, never formulas.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import xlsxwriter

from docextract import jsonutil
from docextract.extractions.wire import decimal_text
from docextract.templates.definition import FieldDef, TemplateDefinition

ExportFormat = Literal["csv", "xlsx"]
EXPORT_LIMIT = 10_000
BASE_COLUMNS = (
    "id",
    "status",
    "template",
    "template_version",
    "file_name",
    "source",
    "pages",
    "review_reasons",
    "failure_code",
    "created_at",
    "completed_at",
    "approved_at",
)
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")
_SHEET_NAME_BAD = re.compile(r"[\[\]:*?/\\]")


@dataclass
class Layout:
    """Data columns: scalar paths outside arrays, and the item columns of every array path."""

    scalars: list[str] = field(default_factory=list)
    arrays: dict[str, list[str]] = field(default_factory=dict)
    object_arrays: set[str] = field(default_factory=set)

    def add(self, definition: TemplateDefinition) -> None:
        self._walk(definition.fields, "")

    def _walk(self, fields: list[FieldDef], prefix: str) -> None:
        for item in fields:
            path = f"{prefix}{item.key}"
            if item.fields is not None:
                self._walk(item.fields, f"{path}.")
            elif item.items is not None:
                columns = self.arrays.setdefault(path, [])
                if item.items.fields is not None:
                    self.object_arrays.add(path)
                    for column in _item_columns(item.items.fields, ""):
                        if column not in columns:
                            columns.append(column)
                if path not in self.scalars:
                    self.scalars.append(path)  # CSV (and scalar arrays in XLSX): one JSON cell
            elif path not in self.scalars:
                self.scalars.append(path)


def _item_columns(fields: list[FieldDef], prefix: str) -> Iterator[str]:
    for item in fields:
        path = f"{prefix}{item.key}"
        if item.fields is not None:
            yield from _item_columns(item.fields, f"{path}.")
        else:
            yield path


def layout_for(definitions: Iterable[TemplateDefinition]) -> Layout:
    layout = Layout()
    for definition in definitions:
        layout.add(definition)
    return layout


def value_at(data: Any, path: str) -> Any:
    current = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


@dataclass(frozen=True)
class ExportRow:
    """One document: its own columns (`BASE_COLUMNS`) and its current data (None when failed / purged)."""

    base: dict[str, Any]
    data: dict[str, Any] | None


def _plain(value: Any) -> Any:
    """A cell value: numbers stay Decimal/int, datetimes become ISO 8601 UTC, lists become text."""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if isinstance(value, (list, dict)):
        return jsonutil.dumps_str(value)
    return value


def row_cells(row: ExportRow, layout: Layout) -> list[Any]:
    cells = [_plain(row.base.get(column)) for column in BASE_COLUMNS]
    for path in layout.scalars:
        value = value_at(row.data, path) if row.data is not None else None
        if path in layout.arrays and isinstance(value, list) and not value:
            value = None
        cells.append(_plain(value))
    return cells


def array_rows(row: ExportRow, path: str, columns: list[str]) -> list[list[Any]]:
    items = value_at(row.data, path) if row.data is not None else None
    if not isinstance(items, list):
        return []
    return [
        [row.base["id"], index, *(_plain(value_at(item, column)) for column in columns)]
        for index, item in enumerate(items, start=1)
    ]


def header(layout: Layout) -> list[str]:
    return [*BASE_COLUMNS, *layout.scalars]


# ---- CSV ---------------------------------------------------------------------------------------------


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, Decimal)):
        return decimal_text(value)
    text = str(value)
    return f"'{text}" if text.startswith(_FORMULA_START) else text


def csv_chunk(rows: list[list[Any]], *, first: bool = False) -> bytes:
    """CSV text for `rows` (UTF-8; the first chunk starts with a BOM so spreadsheet apps detect UTF-8)."""
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    for cells in rows:
        writer.writerow([_csv_cell(cell) for cell in cells])
    text = buffer.getvalue()
    return ("﻿" + text if first else text).encode()


# ---- XLSX --------------------------------------------------------------------------------------------


def _sheet_name(path: str, taken: set[str]) -> str:
    base = _SHEET_NAME_BAD.sub("_", path)[:31] or "items"
    name, counter = base, 2
    while name.lower() in taken:
        suffix = f"~{counter}"
        name, counter = base[: 31 - len(suffix)] + suffix, counter + 1
    taken.add(name.lower())
    return name


class XlsxExport:
    """An XLSX file written in constant-memory mode, a batch of documents at a time (sync; call in a thread)."""

    def __init__(self, path: Path, layout: Layout) -> None:
        self.layout = layout
        self.workbook = xlsxwriter.Workbook(
            str(path), {"constant_memory": True, "strings_to_formulas": False, "strings_to_urls": False}
        )
        self._bold = self.workbook.add_format({"bold": True})
        taken = {"documents"}
        self.documents = self.workbook.add_worksheet("Documents")
        self._write(self.documents, 0, header(layout), self._bold)
        self._documents_row = 1
        self._next: dict[str, int] = {}  # array path → next row of its sheet
        self.sheets: dict[str, Any] = {}
        for path_name in layout.arrays:
            if path_name not in layout.object_arrays:
                continue
            sheet = self.workbook.add_worksheet(_sheet_name(path_name, taken))
            self._write(sheet, 0, ["document_id", "position", *layout.arrays[path_name]], self._bold)
            self.sheets[path_name] = sheet
            self._next[path_name] = 1

    def _write(self, sheet: Any, row: int, cells: list[Any], cell_format: Any = None) -> None:
        for column, value in enumerate(cells):
            if value is None:
                continue
            if isinstance(value, bool):
                sheet.write_boolean(row, column, value, cell_format)
            elif isinstance(value, (int, Decimal)):
                sheet.write_number(row, column, value, cell_format)
            else:
                sheet.write_string(row, column, str(value), cell_format)

    def add(self, rows: list[ExportRow]) -> None:
        for row in rows:
            self._write(self.documents, self._documents_row, row_cells(row, self.layout))
            self._documents_row += 1
        for path_name, sheet in self.sheets.items():
            for cells in (cells for row in rows for cells in array_rows(row, path_name, self.layout.arrays[path_name])):
                self._write(sheet, self._next[path_name], cells)
                self._next[path_name] += 1

    def close(self) -> None:
        self.workbook.close()


def file_name(fmt: ExportFormat, now: datetime) -> str:
    return f"documents-{now.astimezone(UTC):%Y%m%d-%H%M%S}.{fmt}"
