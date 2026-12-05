"""Read the job YAML and turn validation errors into one readable message."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pileorder.errors import ConfigError
from pileorder.job.docs import doc_url, section_for
from pileorder.job.raw_models import RawJob


def load_raw(path: Path) -> RawJob:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ConfigError(f"{path}: not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    try:
        return RawJob.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{path}: invalid config\n{format_validation_error(e)}") from e


def format_validation_error(e: ValidationError) -> str:
    """One line per problem, then a link to each config reference section involved."""
    lines = []
    anchors: dict[str, None] = {}
    for err in e.errors():
        where = ".".join(str(p) for p in err["loc"]) or "(top level)"
        msg = err["msg"].removeprefix("Value error, ")
        if err["type"] == "extra_forbidden":
            msg = "unknown key (check spelling)"
        lines.append(f"  {where}: {msg}")
        anchors[section_for(err["loc"], msg)] = None
    lines += [f"  See {doc_url(a)}" for a in anchors]
    return "\n".join(lines)
