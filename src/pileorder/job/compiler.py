"""Raw config → one frozen `JobSpec`: enum lists loaded, schema built, paths resolved, hash taken."""

from __future__ import annotations

import hashlib
import json
import re
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import Any

from pileorder.errors import ConfigError
from pileorder.job.docs import doc_url
from pileorder.job.loader import load_raw
from pileorder.job.prices import packaged_price
from pileorder.job.raw_models import (
    DEFAULT_DB_URL_ENV,
    DEFAULT_EXTENSIONS,
    RawBatching,
    RawDbOutput,
    RawEval,
    RawField,
    RawInput,
    RawJob,
    RawModel,
)
from pileorder.job.schema_builder import build_response_schema
from pileorder.models import (
    PDF_PAGES_PER_UNIT,
    BatchingSpec,
    CsvSpec,
    DbSpec,
    EnumSpec,
    EvalSpec,
    Example,
    FieldSpec,
    FieldType,
    GroupBy,
    InputSpec,
    JobSpec,
    ModelSpec,
    OutputSpec,
    PathHint,
    PdfMode,
    PdfSpec,
    Price,
)
from pileorder.plugins import FEATURES

_MB = 1024 * 1024


class JobCompiler:
    def compile_file(self, path: Path) -> JobSpec:
        path = Path(path).resolve()
        return self.compile(load_raw(path), path)

    def compile(self, raw: RawJob, config_path: Path) -> JobSpec:
        base = config_path.parent
        self._reject_planned(raw)

        from_path = {pf.field: re.compile(pf.regex) for pf in raw.input.path_fields}
        fields = tuple(
            self._field(f, raw.model.enum_in_schema_max, base, from_path.get(f.name)) for f in raw.fields
        )
        spec = JobSpec(
            job=raw.job,
            config_path=config_path,
            state_dir=_resolve(base, raw.state_dir),
            input=InputSpec(
                adapter=raw.input.adapter,
                path=_resolve(base, raw.input.path),
                extensions=tuple(_extensions(raw.input)),
                max_file_bytes=int(raw.input.max_file_mb * _MB),
                group_by=GroupBy(raw.input.group_by),
                group_regex=re.compile(raw.input.group_regex) if raw.input.group_regex else None,
                max_images_per_unit=raw.input.max_images_per_unit,
                path_hint=PathHint(raw.input.path_hint),
                path_hint_depth=raw.input.path_hint_depth,
                pdf=_pdf(raw.input),
                csv=_csv(raw.input),
            ),
            model=ModelSpec(
                provider=raw.model.provider,
                name=raw.model.name,
                image_max_side=raw.model.image_max_side,
                temperature=raw.model.temperature,
                reasoning_effort=raw.model.reasoning_effort,
                price=_price(raw.model),
            ),
            batching=BatchingSpec(
                chunk_size=_chunk_size(raw.batching, _pdf(raw.input)),
                concurrency=raw.batching.concurrency,
                max_attempts=raw.batching.max_attempts,
                max_images_per_request=raw.batching.max_images_per_request,
            ),
            output=OutputSpec(
                formats=tuple(dict.fromkeys(raw.output.formats)),
                dir=_resolve(base, raw.output.dir),
                db=_db(raw.output.db, base),
            ),
            instructions=raw.instructions.strip(),
            fields=fields,
            examples=tuple(Example(e.input_hint, MappingProxyType(dict(e.output))) for e in raw.examples),
            response_schema=MappingProxyType(build_response_schema(f for f in fields if f.from_path is None)),
            semantic_hash=semantic_hash(raw, fields),
            eval=_eval(raw.eval, base),
        )
        return spec

    @staticmethod
    def _reject_planned(raw: RawJob) -> None:
        if raw.batching.mode == "batch":
            FEATURES.reject_planned("batch_mode")

    @staticmethod
    def _field(
        raw: RawField, enum_in_schema_max: int, base: Path, from_path: re.Pattern[str] | None = None
    ) -> FieldSpec:
        enum = None
        if raw.type == "enum":
            values = _load_enum_values(raw, base)
            lookup: dict[str, str] = {}
            for v in values:
                key = v.casefold()
                if key in lookup:
                    raise _field_error(raw, f"values '{lookup[key]}' and '{v}' differ only in case or spacing")
                lookup[key] = v
            in_schema = {"yes": True, "no": False}.get(raw.in_schema, len(values) <= enum_in_schema_max)
            enum = EnumSpec(
                values=tuple(values),
                escape_value=raw.escape_value,
                in_schema=in_schema,
                lookup=MappingProxyType(lookup),
            )
        return FieldSpec(
            name=raw.name,
            type=FieldType(raw.type),
            required=raw.required,
            description=raw.description,
            max_words=raw.max_words,
            max_items=raw.max_items,
            max_length=raw.max_length,
            pattern=re.compile(raw.regex) if raw.regex else None,
            enum=enum,
            from_path=from_path,
        )


def _extensions(raw: RawInput) -> list[str]:
    if raw.extensions is not None:
        return raw.extensions
    return DEFAULT_EXTENSIONS.get(raw.adapter, DEFAULT_EXTENSIONS["images"])


def _pdf(raw: RawInput) -> PdfSpec | None:
    if raw.adapter != "pdf":
        return None
    p = raw.pdf
    if p is None:
        return PdfSpec()
    return PdfSpec(mode=PdfMode(p.mode), min_text_chars=p.min_text_chars, max_text_chars=p.max_text_chars)


def _csv(raw: RawInput) -> CsvSpec | None:
    c = raw.csv
    if raw.adapter != "csv" or c is None:
        return None
    return CsvSpec(
        id_column=c.id_column,
        text_columns=tuple(c.text_columns),
        image_url_column=c.image_url_column,
        delimiter=c.delimiter,
        encoding=c.encoding,
        max_text_chars=c.max_text_chars,
    )


def _chunk_size(raw: RawBatching, pdf: PdfSpec | None) -> int:
    """PDF pages sent as images: a unit may carry up to `PDF_PAGES_PER_UNIT` of them, but the manifest counts
    one file per unit, so the planner's image cap cannot see them. Fewer units per request keep a request within
    `max_images_per_request` (a 10-page scan goes alone with the default cap of 12)."""
    if pdf is None or pdf.mode is PdfMode.TEXT:
        return raw.chunk_size
    return max(1, min(raw.chunk_size, raw.max_images_per_request // PDF_PAGES_PER_UNIT))


def _price(raw: RawModel) -> Price | None:
    if raw.price is not None:
        return Price(Decimal(str(raw.price.input_per_1m)), Decimal(str(raw.price.output_per_1m)), source="config")
    return packaged_price(raw.provider, raw.name)


def _db(raw: RawDbOutput | None, base: Path) -> DbSpec | None:
    if raw is None:
        return None
    return DbSpec(
        table=raw.table,
        url=sqlite_url_relative_to(raw.url, base) if raw.url is not None else None,
        url_env=raw.url_env or DEFAULT_DB_URL_ENV,
        columns=MappingProxyType(dict(raw.columns)),
        create_table=raw.create_table,
        batch_size=raw.batch_size,
        max_attempts=raw.max_attempts,
    )


def _eval(raw: RawEval | None, base: Path) -> EvalSpec | None:
    if raw is None:
        return None
    return EvalSpec(
        gold=_resolve(base, raw.gold),
        id_column=raw.id_column,
        fields=MappingProxyType(dict(raw.fields)),
        hierarchy=MappingProxyType(dict(raw.hierarchy)),
        rename=MappingProxyType({name: MappingProxyType(dict(m)) for name, m in raw.rename.items()}),
        delimiter=raw.delimiter,
        encoding=raw.encoding,
    )


def sqlite_url_relative_to(url: str, base: Path) -> str:
    """`sqlite:///out/results.db` is relative to the config's folder (like every path in the config);
    `sqlite:////abs/path.db` is absolute. Other URLs are left as they are."""
    prefix = "sqlite:///"
    if not url.startswith(prefix) or url.startswith(prefix + "/"):
        return url
    return prefix + "/" + _resolve(base, url[len(prefix):]).as_posix().lstrip("/")


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def _field_error(raw: RawField, message: str) -> ConfigError:
    return ConfigError(f"field '{raw.name}': {message}\n  See {doc_url('fields')}")


def _load_enum_values(raw: RawField, base: Path) -> list[str]:
    if raw.values is not None:
        values = [v.strip() for v in raw.values]
    else:
        assert raw.values_file is not None
        path = _resolve(base, raw.values_file)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as e:
            raise _field_error(raw, f"cannot read values_file {path}: {e.strerror}") from e
        values = [line.strip() for line in text.splitlines()]
        values = [v for v in values if v and not v.startswith("#")]
    values = [v for v in values if v]
    if not values:
        raise _field_error(raw, "the list of values is empty")
    return values


def semantic_hash(raw: RawJob, fields: tuple[FieldSpec, ...]) -> str:
    """Hash of everything that changes what the model returns.

    Covers model, instructions, fields (with the loaded enum values, not the file path), examples,
    grouping and path settings, PDF and CSV settings. Not covered: output, concurrency, chunking, input/state paths.
    """
    material: dict[str, Any] = {
        "model": {
            "provider": raw.model.provider,
            "name": raw.model.name,
            "image_max_side": raw.model.image_max_side,
            "temperature": raw.model.temperature,
            "reasoning_effort": raw.model.reasoning_effort,
        },
        "instructions": raw.instructions.strip(),
        "fields": [_field_material(f) for f in fields],
        "examples": [{"input_hint": e.input_hint, "output": e.output} for e in raw.examples],
        "input": {
            "group_by": raw.input.group_by,
            "group_regex": raw.input.group_regex,
            "max_images_per_unit": raw.input.max_images_per_unit,
            "path_hint": raw.input.path_hint,
            "path_hint_depth": raw.input.path_hint_depth,
            "path_fields": [pf.model_dump() for pf in raw.input.path_fields],
        },
    }
    if raw.input.adapter == "pdf":  # only for PDF jobs: the hash of image jobs stays as it was
        pdf = _pdf(raw.input)
        assert pdf is not None
        material["input"]["pdf"] = {
            "mode": pdf.mode.value,
            "min_text_chars": pdf.min_text_chars,
            "max_text_chars": pdf.max_text_chars,
            "pages_per_unit": PDF_PAGES_PER_UNIT,
        }
    if raw.input.adapter == "csv" and raw.input.csv is not None:
        # The columns sent are in each row's content hash; what is cut and how is the job's.
        material["input"]["csv"] = {"max_text_chars": raw.input.csv.max_text_chars}
    blob = json.dumps(material, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _field_material(f: FieldSpec) -> dict[str, Any]:
    return {
        "name": f.name,
        "type": f.type.value,
        "required": f.required,
        "description": f.description,
        "max_words": f.max_words,
        "max_items": f.max_items,
        "max_length": f.max_length,
        "regex": f.pattern.pattern if f.pattern else None,
        "enum": None
        if f.enum is None
        else {"values": list(f.enum.values), "escape_value": f.enum.escape_value, "in_schema": f.enum.in_schema},
    }
