"""Links from config errors to the matching section of `docs/CONFIG.md`.

The anchors are GitHub's heading slugs; a test checks that every one of them exists in the document.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

CONFIG_DOC_URL = "https://github.com/01egP/pileorder/blob/main/docs/CONFIG.md"

# Config path prefix -> section anchor. The longest matching prefix wins; list indices are skipped.
SECTIONS: dict[tuple[str, ...], str] = {
    (): "top-level",
    ("input",): "input",
    ("input", "csv"): "inputcsv",
    ("input", "pdf"): "inputpdf",
    ("input", "path_fields"): "inputpath_fields",
    ("model",): "model",
    ("model", "price"): "modelprice",
    ("batching",): "batching",
    ("fields",): "fields",
    ("examples",): "examples",
    ("output",): "output",
    ("output", "db"): "outputdb",
    ("eval",): "eval",
}


def section_for(loc: Sequence[str | int], message: str = "") -> str:
    """The anchor for an error at `loc` (a pydantic error location such as `('fields', 0, 'type')`).

    Checks across sections run on the whole job and report an empty location; their message starts with the
    key they are about (`input.path_fields: ...`, `examples[0].output ...`), so that key is used instead.
    """
    path = tuple(str(p) for p in loc if not isinstance(p, int))
    if not path and message:
        head = re.split(r"[\s:\[]", message, maxsplit=1)[0]
        path = tuple(head.split("."))
    while path not in SECTIONS:
        path = path[:-1]
    return SECTIONS[path]


def doc_url(anchor: str) -> str:
    return f"{CONFIG_DOC_URL}#{anchor}"
