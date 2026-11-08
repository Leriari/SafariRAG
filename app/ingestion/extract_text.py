"""PDF -> per-page text (+ tables rendered as pipe-separated rows) with pdfplumber."""

from __future__ import annotations

import io
import logging
from dataclasses import dataclass, field
from pathlib import Path

import pdfplumber

log = logging.getLogger(__name__)


@dataclass
class PageText:
    number: int  # 1-based
    text: str
    tables: list[list[list[str]]] = field(default_factory=list)

    def as_prompt(self) -> str:
        parts = [self.text.strip()]
        for t_i, table in enumerate(self.tables, start=1):
            rows = [" | ".join((c or "").strip() for c in row) for row in table]
            parts.append(f"[table {t_i}]\n" + "\n".join(rows))
        return "\n\n".join(p for p in parts if p)


def extract_pages(source: Path | bytes) -> list[PageText]:
    data = source.read_bytes() if isinstance(source, Path) else source
    pages: list[PageText] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for i, page in enumerate(pdf.pages, start=1):
            try:
                text = page.extract_text() or ""
            except Exception:  # noqa: BLE001 - a broken page must not stop the upload
                log.exception("text extraction failed on page %s", i)
                text = ""
            try:
                tables = [
                    [[c if c is not None else "" for c in row] for row in table]
                    for table in page.extract_tables() or []
                ]
            except Exception:  # noqa: BLE001
                tables = []
            pages.append(PageText(number=i, text=text, tables=tables))
    return pages
