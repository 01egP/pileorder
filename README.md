# pileorder

Turn piles of images into structured, checked data with AI.

pileorder is a small command-line tool for one-off batch jobs: point it at a folder of product photos
(or other images), describe the fields you want in a YAML config — title, a category from your own list,
attributes, tags — and get back one checked row per image. Each job is a config, not new code.

> **Status: early development.** The pipeline is being built in stages; this README lists only what works
> today. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design.

## What works now

- Job config in YAML, validated up front with clear errors (unknown keys, bad field definitions, empty lists).
- Field types: `string`, `integer`, `number`, `boolean`, `date`, `enum`, `list[string]`; enum values inline or
  from a file. The config compiles into one JSON Schema for strict structured output.
- `pileorder scan` — finds images in a folder (recursive), records them in a local SQLite manifest, skips
  unreadable or oversized files with a reason, links duplicate files so each is processed once, and on
  re-scan rehashes only files whose size or modification time changed.
- `pileorder status` — unit counts by status.

## Not included yet

Run `pileorder not-included` for the current list. The run engine (planning, concurrent requests, retries,
resume after a crash) is built and tested with a fake model; the OpenAI provider, field checks, the
`sample` / `run` / `export` commands, the cost report and export are the next stage.

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
```

## License

MIT
