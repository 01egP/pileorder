"""A minimal `.env` reader: `KEY=value` lines, `#` comments, optional quotes. Never overrides the environment."""

from __future__ import annotations

import os
from pathlib import Path


def load_env_file(path: Path) -> list[str]:
    """Set variables from `path` that are not set yet. Returns the names it set (never the values)."""
    if not path.is_file():
        return []
    loaded = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


def env_files(config_dir: Path, cwd: Path) -> list[Path]:
    """`.env` files to read, nearest first (an earlier file wins: `load_env_file` never overrides).

    From the config's folder up to the root of its git repository, so one `.env` at the root serves every job
    in the repository (e.g. all of `examples/`); then the working directory. Outside a git repository only the
    config's folder is used: walking further up could pick up an unrelated `.env` (a home folder's, say).
    """
    config_dir = config_dir.resolve()
    folders = [config_dir]
    root = next((d for d in (config_dir, *config_dir.parents) if (d / ".git").exists()), None)
    if root is not None:
        for d in config_dir.parents:
            folders.append(d)
            if d == root:
                break
    folders.append(cwd.resolve())
    return [f / ".env" for f in dict.fromkeys(folders)]
