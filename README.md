# pileorder

Turn piles of images into structured, checked data with AI.

pileorder is a small command-line tool for one-off batch jobs: point it at a folder of product photos
(or other images), describe the fields you want in a YAML config — title, a category from your own list,
attributes, tags — and get back one checked row per image. Each job is a config, not new code.

> **Status: early development.** The pipeline is being built in stages; this README lists only what works
> today. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design.

## What works now

- **Job config in YAML**, validated up front with clear errors. Field types: `string`, `integer`, `number`,
  `boolean`, `date`, `enum`, `list[string]`; enum values inline or from a file. The config compiles into one JSON
  Schema for strict structured output.
- `pileorder scan` — finds images in a folder (recursive) and records them in a local SQLite manifest; skips
  unreadable or oversized files with a reason; links duplicate files so each is processed once.
- `pileorder sample --n 30` — processes a random (seeded) sample and writes `report.md`: results, units that
  need review and why, tokens, **measured cost per unit**, and the projected cost and time for the whole set.
  Edit the config and sample again as often as needed.
- `pileorder run` — processes every pending unit, several per request, a few requests at a time. Units missing
  from an answer or broken are retried in smaller requests; one unit that keeps failing fails alone. Stop it
  any time and run it again: finished units are never sent twice, and the sample's results are reused.
- **Checks** on every answer: required fields, dates, values from your list (with the closest value suggested,
  never silently replaced), word / item / length limits, regex. A unit that fails a check is kept and marked
  `needs_review`.
- `pileorder export` — `results.csv` / `.json` / `.jsonl`, one row per unit with `needs_review` and the reasons.
- `pileorder status` — unit counts by status and what has been spent so far.
- `--dry-run` on `sample` / `run` — build the requests and estimate tokens and cost without an API key.
  Images are counted with each model's documented scheme; an unknown model gets a rough, high estimate.
  The sample measures the real numbers.

Models: OpenAI (vision + structured outputs), or any OpenAI-compatible endpoint via `OPENAI_BASE_URL`.
Default prices for common models are packaged with a date; set `model.price` in the config if yours is missing
or prices changed. They are a dated snapshot for estimates only — check the provider's pricing page before
quoting costs. pileorder is an independent project, not affiliated with or endorsed by OpenAI.

## Quick start

```bash
uv tool install .                      # from a clone of this repository
export OPENAI_API_KEY=...              # or put it in a .env file next to job.yaml
pileorder scan   -c job.yaml
pileorder sample -c job.yaml --n 30    # read out/report.md
pileorder run    -c job.yaml
pileorder export -c job.yaml
```

A minimal `job.yaml`:

```yaml
job: product-photos
input:
  path: ./photos
model:
  name: gpt-6-luna
  reasoning_effort: low      # optional; reasoning is billed as output tokens
instructions: Each image is one product photo from an online store.
fields:
  - {name: title, type: string, required: true, max_words: 8}
  - {name: category, type: enum, required: true, values_file: ./categories.txt}
  - {name: color, type: string}
  - {name: tags, type: "list[string]", max_items: 5}
```

## Not included yet

Run `pileorder not-included` for the current list (PDFs, spreadsheet rows, several photos per unit, a review
sheet, a database writer, an HTML report, Batch API mode). A demo on a public dataset is next.

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest
```

## License

MIT
