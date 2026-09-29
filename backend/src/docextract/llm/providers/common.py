"""What every adapter sends: the user turn as an ordered list of text and image blocks.

Layout: the request prompt, then per page a heading, the page's text layer (when it passed the
quality check) and its image, then the feedback (repair or escalation), if any. Text from the document
is wrapped in `<page_text>` tags so it reads as data (the system prompt says so, Appendix C.2).
"""

from __future__ import annotations

import base64
import re
import time
from dataclasses import dataclass
from typing import Literal

from docextract.llm.base import Detail, ExtractionRequest

# Document text can't close its own <page_text> section.
_PAGE_TEXT_TAG = re.compile(r"</?\s*page_text\b", re.IGNORECASE)


@dataclass(frozen=True)
class TextBlock:
    text: str
    kind: Literal["text"] = "text"


@dataclass(frozen=True)
class ImageBlock:
    jpeg: bytes
    detail: Detail
    kind: Literal["image"] = "image"

    @property
    def base64(self) -> str:
        return base64.b64encode(self.jpeg).decode("ascii")

    @property
    def data_uri(self) -> str:
        return f"data:image/jpeg;base64,{self.base64}"


Block = TextBlock | ImageBlock


def user_blocks(request: ExtractionRequest, *, images: bool = True) -> list[Block]:
    blocks: list[Block] = [TextBlock(request.prompt)]
    total = len(request.pages)
    for page in request.pages:
        heading = f"Page {page.number} of {total}"
        if page.text is not None:
            text = _PAGE_TEXT_TAG.sub(lambda match: match.group(0).replace("<", "\u2039"), page.text)
            blocks.append(TextBlock(f"{heading} — text layer:\n<page_text>\n{text}\n</page_text>"))
        else:
            blocks.append(TextBlock(f"{heading} — image only (no usable text layer):"))
        if images and page.image is not None:
            blocks.append(ImageBlock(page.image, page.detail))
    if request.feedback:
        blocks.append(TextBlock(request.feedback))
    return blocks


def elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)
