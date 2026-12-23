"""Pydantic models mirroring the job YAML. Validation and friendly errors live here; nothing else does."""

from __future__ import annotations

import codecs
import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
DEFAULT_EXTENSIONS = {"images": ["gif", "jpeg", "jpg", "png", "webp"], "pdf": ["pdf"], "csv": ["csv"]}
RESERVED_FIELD_NAMES = {"id", "source", "needs_review", "status"}
PATH_FIELD_TYPES = {"string", "enum", "date"}  # a path holds text; numbers and booleans would need parsing rules


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RawCsvInput(_Strict):
    id_column: str = Field(min_length=1)
    text_columns: list[str] = []
    image_url_column: str | None = None
    delimiter: str = Field(",", min_length=1, max_length=1)
    encoding: str = "utf-8"
    max_text_chars: int = Field(20_000, ge=100, description="text per row; the rest is cut")

    @model_validator(mode="after")
    def _columns(self) -> RawCsvInput:
        if not self.text_columns and not self.image_url_column:
            raise ValueError("name the columns sent to the model: `text_columns`, `image_url_column` or both")
        dupes = sorted({c for c in self.text_columns if self.text_columns.count(c) > 1})
        if dupes:
            raise ValueError(f"text_columns: column(s) listed twice: {', '.join(dupes)}")
        try:
            codec = codecs.lookup(self.encoding)
        except LookupError:
            raise ValueError(f"unknown encoding '{self.encoding}'") from None
        if codec.name != "utf-8-sig" and "\n".encode(codec.name) != b"\n":
            raise ValueError(f"encoding '{self.encoding}' is not supported: use utf-8 or another ASCII-compatible one")
        return self


class RawPdfInput(_Strict):
    mode: Literal["auto", "text", "image"] = "auto"
    min_text_chars: int = Field(20, ge=1, description="auto: pages with less text are sent as images")
    max_text_chars: int = Field(40_000, ge=1_000, description="text per unit; the rest is cut")


class RawPathField(_Strict):
    field: str
    regex: str

    @field_validator("regex")
    @classmethod
    def _value_group(cls, v: str) -> str:
        try:
            pattern = re.compile(v)
        except re.error as e:
            raise ValueError(f"invalid regex: {e}") from e
        if "value" not in pattern.groupindex:
            raise ValueError("the regex needs a named group `value`, e.g. '^[^/]+/(?P<value>[^/]+)/'")
        return v


class RawInput(_Strict):
    adapter: str = "images"
    path: str
    extensions: list[str] | None = None  # None: the adapter's default (DEFAULT_EXTENSIONS)
    max_file_mb: float = Field(20, gt=0)
    group_by: Literal["none", "folder", "regex"] = "none"
    group_regex: str | None = None
    max_images_per_unit: int | None = Field(None, ge=1)
    path_hint: Literal["none", "parents", "relative_path"] = "none"
    path_hint_depth: int | None = Field(None, ge=1)
    path_fields: list[RawPathField] = []
    csv: RawCsvInput | None = None
    pdf: RawPdfInput | None = None

    @model_validator(mode="after")
    def _grouping(self) -> RawInput:
        if self.pdf is not None and self.adapter != "pdf":
            raise ValueError("`pdf` settings are only for adapter: pdf")
        if self.csv is not None and self.adapter != "csv":
            raise ValueError("`csv` settings are only for adapter: csv")
        if self.adapter == "csv":
            self._csv_only()
        if self.adapter == "pdf" and self.group_by != "none":
            raise ValueError("group_by is for photos; a PDF document is already one unit (adapter: pdf)")
        if self.group_by == "regex":
            if not self.group_regex:
                raise ValueError("group_by: regex needs `group_regex` with a named group `key`")
            try:
                pattern = re.compile(self.group_regex)
            except re.error as e:
                raise ValueError(f"group_regex: invalid regex: {e}") from e
            if "key" not in pattern.groupindex:
                raise ValueError("group_regex needs a named group `key`, e.g. '^(?P<key>[A-Z0-9-]+)_\\d+'")
        elif self.group_regex is not None:
            raise ValueError("`group_regex` is only for group_by: regex")
        if self.max_images_per_unit is not None and self.group_by == "none":
            raise ValueError("`max_images_per_unit` needs group_by: folder or regex")
        if self.path_hint_depth is not None and self.path_hint != "parents":
            raise ValueError("`path_hint_depth` is only for path_hint: parents")
        names = [pf.field for pf in self.path_fields]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"path_fields: field(s) listed twice: {', '.join(dupes)}")
        return self

    def _csv_only(self) -> None:
        """Rows have no files to group and no folders to hint at: file-only options are refused, not ignored."""
        if self.csv is None:
            raise ValueError("adapter: csv needs a `csv` block with at least `id_column` and `text_columns`")
        file_only = {
            "extensions": self.extensions is not None,
            "group_by": self.group_by != "none",
            "max_images_per_unit": self.max_images_per_unit is not None,
            "path_hint": self.path_hint != "none",
            "path_fields": bool(self.path_fields),
        }
        used = [name for name, on in file_only.items() if on]
        if used:
            raise ValueError(f"{', '.join(used)}: not for adapter: csv (a unit is a row, not a file)")

    @field_validator("extensions")
    @classmethod
    def _normalise_extensions(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        out = sorted({e.lower().lstrip(".") for e in v if e.strip()})
        if not out:
            raise ValueError("at least one extension is required")
        return out


class RawPrice(_Strict):
    input_per_1m: float = Field(ge=0, description="USD per one million input tokens")
    output_per_1m: float = Field(ge=0, description="USD per one million output tokens")


class RawModel(_Strict):
    provider: str = "openai"
    name: str
    price: RawPrice | None = None  # overrides the packaged price table
    image_max_side: int = Field(768, ge=64, le=4096)
    # Sent only when set: reasoning models accept only their default temperature.
    temperature: float | None = Field(None, ge=0, le=2)
    # Reasoning models: how much they think before answering (billed as output tokens). Unset = model default.
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    enum_in_schema_max: int = Field(100, ge=1, description="Longer enum lists are checked locally instead.")


class RawBatching(_Strict):
    chunk_size: int = Field(default=6, ge=1, le=100)
    concurrency: int = Field(default=4, ge=1, le=64)
    max_attempts: int = Field(default=3, ge=1, le=10)
    max_images_per_request: int = Field(default=12, ge=1)
    mode: Literal["realtime", "batch"] = "realtime"


class RawField(_Strict):
    name: str
    type: Literal["string", "integer", "number", "boolean", "date", "enum", "list[string]"]
    required: bool = False
    description: str | None = None
    max_words: int | None = Field(None, ge=1)
    max_items: int | None = Field(None, ge=1)
    max_length: int | None = Field(None, ge=1)
    regex: str | None = None
    values: list[str] | None = None
    values_file: str | None = None
    escape_value: str = "Other"
    in_schema: Literal["auto", "yes", "no"] = "auto"

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not FIELD_NAME.match(v):
            raise ValueError("use lowercase letters, digits and underscores, starting with a letter")
        if v in RESERVED_FIELD_NAMES:
            raise ValueError(f"'{v}' is reserved")
        return v

    @model_validator(mode="after")
    def _consistent(self) -> RawField:
        is_enum = self.type == "enum"
        has_values = self.values is not None or self.values_file is not None
        if is_enum and not has_values:
            raise ValueError("an enum field needs `values` or `values_file`")
        if is_enum and self.values is not None and self.values_file is not None:
            raise ValueError("use either `values` or `values_file`, not both")
        if not is_enum and has_values:
            raise ValueError("`values` / `values_file` are only for enum fields")
        if self.max_items is not None and self.type != "list[string]":
            raise ValueError("`max_items` is only for list[string] fields")
        if self.max_words is not None and self.type not in ("string", "list[string]"):
            raise ValueError("`max_words` is only for string fields")
        if self.regex is not None:
            try:
                re.compile(self.regex)
            except re.error as e:
                raise ValueError(f"invalid regex: {e}") from e
        return self


class RawExample(_Strict):
    input_hint: str
    output: dict[str, Any]


SQL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TABLE_NAME = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*$")  # optional `schema.` prefix
DEFAULT_DB_URL_ENV = "PILEORDER_DB_URL"


class RawDbOutput(_Strict):
    """Where `export --format db` writes. The URL comes from an environment variable (`.env`) by default."""

    url: str | None = None  # a literal URL, for SQLite: `sqlite:///out/results.db` (relative to the config)
    url_env: str | None = None  # the name of the variable that holds the URL; default PILEORDER_DB_URL
    table: str
    columns: dict[str, str] = {}  # export column -> table column; empty: every column under its own name
    create_table: bool = True
    batch_size: int = Field(500, ge=1, le=10_000)
    max_attempts: int = Field(3, ge=1, le=10)

    @field_validator("table")
    @classmethod
    def _table(cls, v: str) -> str:
        if not TABLE_NAME.match(v):
            raise ValueError("use letters, digits and underscores, optionally with a schema: `schema.table`")
        return v

    @field_validator("columns")
    @classmethod
    def _columns(cls, v: dict[str, str]) -> dict[str, str]:
        bad = sorted(c for c in v.values() if not SQL_NAME.match(c))
        if bad:
            raise ValueError(f"column names use letters, digits and underscores: {', '.join(bad)}")
        lowered = [c.lower() for c in v.values()]
        dupes = sorted({c for c in lowered if lowered.count(c) > 1})
        if dupes:
            raise ValueError(f"two values go to the same column: {', '.join(dupes)}")
        if v and "id" not in v:
            raise ValueError("map `id` too: rows are matched by it (upsert)")
        return v

    @model_validator(mode="after")
    def _one_url(self) -> RawDbOutput:
        if self.url is not None and self.url_env is not None:
            raise ValueError("use either `url` or `url_env`, not both")
        if self.url is not None and _has_password(self.url):
            raise ValueError(
                "the URL holds a password: put it in .env (PILEORDER_DB_URL=...) and leave `url` out of the config"
            )
        return self


def _has_password(url: str) -> bool:
    try:
        return urlsplit(url).password is not None
    except ValueError:
        return False


class RawOutput(_Strict):
    formats: list[Literal["csv", "json", "jsonl", "review", "db"]] = ["csv", "json"]
    dir: str = "./out"
    db: RawDbOutput | None = None

    @model_validator(mode="after")
    def _db_settings(self) -> RawOutput:
        if "db" in self.formats and self.db is None:
            raise ValueError("the db format needs `output.db` with at least `table`")
        return self


HIERARCHY_FIELD_TYPES = {"string", "enum"}  # a level separator splits text


class RawEval(_Strict):
    """`pileorder eval`: compare the results with a gold file (CSV with the right answers)."""

    gold: str  # the CSV file, relative to the config
    id_column: str = Field("id", min_length=1)  # gold column holding the unit id
    fields: dict[str, str] = {}  # field -> gold column; empty: every field that has a gold column of its name
    hierarchy: dict[str, str] = {}  # field -> level separator ("-" for `hg-11-7`, " > " for paths)
    rename: dict[str, dict[str, str]] = {}  # field -> {gold value: the value the field uses}
    delimiter: str = Field(",", min_length=1, max_length=1)
    encoding: str = "utf-8"

    @field_validator("hierarchy")
    @classmethod
    def _separators(cls, v: dict[str, str]) -> dict[str, str]:
        empty = sorted(name for name, sep in v.items() if not sep.strip())
        if empty:
            raise ValueError(f"the level separator is empty or blank for: {', '.join(empty)}")
        return v

    @field_validator("encoding")
    @classmethod
    def _encoding(cls, v: str) -> str:
        try:
            codecs.lookup(v)
        except LookupError:
            raise ValueError(f"unknown encoding '{v}'") from None
        return v


class RawJob(_Strict):
    job: str = Field(min_length=1)
    input: RawInput
    model: RawModel
    batching: RawBatching = RawBatching()
    instructions: str = Field(min_length=1)
    fields: list[RawField] = Field(min_length=1)
    examples: list[RawExample] = []
    output: RawOutput = RawOutput()
    eval: RawEval | None = None
    state_dir: str = "./.pileorder"

    @model_validator(mode="after")
    def _cross_checks(self) -> RawJob:
        names = [f.name for f in self.fields]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"fields: duplicate field names: {', '.join(dupes)}")
        by_name = {f.name: f for f in self.fields}
        for pf in self.input.path_fields:
            f = by_name.get(pf.field)
            if f is None:
                raise ValueError(f"input.path_fields: '{pf.field}' is not one of the fields")
            if f.type not in PATH_FIELD_TYPES:
                raise ValueError(
                    f"input.path_fields: '{pf.field}' is {f.type}; a value from the path can fill only "
                    f"{', '.join(sorted(PATH_FIELD_TYPES))} fields"
                )
        if len(self.input.path_fields) == len(self.fields):
            raise ValueError(
                "input.path_fields: every field comes from the path, at least one field must be left to the model"
            )
        if self.output.db is not None and self.output.db.columns:
            known = {"id", "status", *names, "needs_review", "review_reasons", "error"}
            unknown = sorted(set(self.output.db.columns) - known)
            if unknown:
                raise ValueError(
                    f"output.db.columns: unknown export columns {', '.join(unknown)}. "
                    f"Known: {', '.join(['id', 'status', *names, 'needs_review', 'review_reasons', 'error'])}"
                )
        for i, ex in enumerate(self.examples):
            unknown = sorted(set(ex.output) - set(names))
            if unknown:
                raise ValueError(f"examples[{i}].output has unknown fields: {', '.join(unknown)}")
        if self.eval is not None:
            self._eval_fields(by_name)
        return self

    def _eval_fields(self, by_name: dict[str, RawField]) -> None:
        assert self.eval is not None
        for key in ("fields", "hierarchy", "rename"):
            unknown = sorted(set(getattr(self.eval, key)) - set(by_name))
            if unknown:
                raise ValueError(f"eval.{key}: not one of the fields: {', '.join(unknown)}")
        for name in self.eval.hierarchy:
            if by_name[name].type not in HIERARCHY_FIELD_TYPES:
                raise ValueError(
                    f"eval.hierarchy: '{name}' is {by_name[name].type}; levels are for "
                    f"{', '.join(sorted(HIERARCHY_FIELD_TYPES))} fields"
                )
