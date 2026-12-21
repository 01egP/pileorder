"""The compiled job: what the engine receives instead of raw YAML."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any


class FieldType(str, Enum):
    STRING = "string"
    INTEGER = "integer"
    NUMBER = "number"
    BOOLEAN = "boolean"
    DATE = "date"
    ENUM = "enum"
    LIST_STRING = "list[string]"


@dataclass(frozen=True)
class EnumSpec:
    """Allowed values of an enum field.

    `in_schema`: a short list goes into the response schema (plus `escape_value`, so the model can say
    "none of these"); a long list is sent as a plain string field and checked locally.
    `lookup` maps the casefolded value to its canonical spelling (O(1) check).
    """

    values: tuple[str, ...]
    escape_value: str
    in_schema: bool
    lookup: Mapping[str, str]


@dataclass(frozen=True)
class FieldSpec:
    name: str
    type: FieldType
    required: bool = False
    description: str | None = None
    max_words: int | None = None
    max_items: int | None = None
    max_length: int | None = None
    pattern: re.Pattern[str] | None = None
    enum: EnumSpec | None = None
    # Filled locally from the unit's path (named group `value`), not by the model: left out of its schema.
    from_path: re.Pattern[str] | None = None


class GroupBy(str, Enum):
    NONE = "none"  # one file = one unit
    FOLDER = "folder"  # every folder with files = one unit
    REGEX = "regex"  # files whose names share the regex group `key` = one unit


class PathHint(str, Enum):
    NONE = "none"
    PARENTS = "parents"  # the parent folders of the unit's first file (the last `path_hint_depth` of them)
    RELATIVE_PATH = "relative_path"  # the first file's path relative to `input.path`


class PdfMode(str, Enum):
    AUTO = "auto"  # per page: text when the page has a text layer, else the page as an image
    TEXT = "text"  # text only, never images (cheapest; layout is lost)
    IMAGE = "image"  # every page as an image, even with a text layer (layout matters: tables, forms)


PDF_PAGES_PER_UNIT = 10  # longer documents are split into units of this many pages: `doc.pdf#p11-20`


@dataclass(frozen=True)
class PdfSpec:
    mode: PdfMode = PdfMode.AUTO
    min_text_chars: int = 20  # auto: a page with fewer non-space characters of text is sent as an image
    max_text_chars: int = 40_000  # text per unit; the rest is cut, with a note to the model


@dataclass(frozen=True)
class CsvSpec:
    """Spreadsheet rows: one row = one unit. `input.path` is the CSV file."""

    id_column: str
    text_columns: tuple[str, ...] = ()
    image_url_column: str | None = None  # http(s) URL of one image per row; downloaded at load, cached on disk
    delimiter: str = ","
    encoding: str = "utf-8"  # an ASCII-compatible encoding (utf-8, cp1251, latin-1, …): rows are found by byte offset
    max_text_chars: int = 20_000  # text per row; the rest is cut, with a note to the model


@dataclass(frozen=True)
class InputSpec:
    adapter: str
    path: Path
    extensions: tuple[str, ...]
    max_file_bytes: int
    group_by: GroupBy = GroupBy.NONE
    group_regex: re.Pattern[str] | None = None
    max_images_per_unit: int | None = None  # None: no limit per unit (requests are still capped)
    path_hint: PathHint = PathHint.NONE
    path_hint_depth: int | None = None  # None: every parent folder
    pdf: PdfSpec | None = None  # set for the pdf adapter only
    csv: CsvSpec | None = None  # set for the csv adapter only


@dataclass(frozen=True)
class Price:
    """USD per one million tokens. `source` says where it came from: the config or the packaged table."""

    input_per_1m: Decimal
    output_per_1m: Decimal
    as_of: str | None = None
    source: str = "config"


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    name: str
    image_max_side: int
    temperature: float | None = None  # None: not sent, the model's default applies
    reasoning_effort: str | None = None  # None: not sent, the model's default applies
    price: Price | None = None  # None: unknown model and no price in the config, cost is not shown


@dataclass(frozen=True)
class BatchingSpec:
    chunk_size: int
    concurrency: int
    max_attempts: int
    max_images_per_request: int


@dataclass(frozen=True)
class DbSpec:
    """The database target. `url` is a literal URL from the config (never with a password); otherwise the URL
    is read from the environment variable `url_env` at export time, after `.env` is loaded."""

    table: str
    url: str | None = None
    url_env: str = "PILEORDER_DB_URL"
    columns: Mapping[str, str] = field(default_factory=dict)  # export column -> table column, empty: same names
    create_table: bool = True
    batch_size: int = 500
    max_attempts: int = 3


@dataclass(frozen=True)
class OutputSpec:
    formats: tuple[str, ...]
    dir: Path
    db: DbSpec | None = None


@dataclass(frozen=True)
class EvalSpec:
    """`pileorder eval`: where the right answers are and how to read them. Not part of `semantic_hash`."""

    gold: Path
    id_column: str = "id"
    fields: Mapping[str, str] = field(default_factory=dict)  # field -> gold column; empty: same-named columns
    hierarchy: Mapping[str, str] = field(default_factory=dict)  # field -> level separator
    rename: Mapping[str, Mapping[str, str]] = field(default_factory=dict)  # field -> {gold value: field value}
    delimiter: str = ","
    encoding: str = "utf-8"


@dataclass(frozen=True)
class Example:
    """A text-only few-shot example: a short hint of the input and the expected fields."""

    input_hint: str
    output: Mapping[str, Any]


@dataclass(frozen=True)
class JobSpec:
    job: str
    config_path: Path
    state_dir: Path
    input: InputSpec
    model: ModelSpec
    batching: BatchingSpec
    output: OutputSpec
    instructions: str
    fields: tuple[FieldSpec, ...]
    examples: tuple[Example, ...] = ()
    response_schema: Mapping[str, Any] = field(default_factory=dict)
    semantic_hash: str = ""
    eval: EvalSpec | None = None  # None: no `eval` section; `pileorder eval --gold` still works

    @property
    def model_fields(self) -> tuple[FieldSpec, ...]:
        """Fields the model fills: everything except fields taken from the path."""
        return tuple(f for f in self.fields if f.from_path is None)

    @property
    def path_fields(self) -> tuple[FieldSpec, ...]:
        return tuple(f for f in self.fields if f.from_path is not None)

    @property
    def uses_path(self) -> bool:
        """The result depends on where a unit lies, not only on its content: no sharing between duplicates."""
        return self.input.path_hint is not PathHint.NONE or bool(self.path_fields)

    @property
    def manifest_path(self) -> Path:
        return self.state_dir / "manifest.sqlite"

    def field(self, name: str) -> FieldSpec:
        for f in self.fields:
            if f.name == name:
                return f
        raise KeyError(name)
