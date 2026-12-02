# pileorder

Turn piles of images into structured, checked data with AI.

pileorder is a small command-line tool for one-off batch jobs: point it at a folder of product photos
(or other images), describe the fields you want in a YAML config — title, a category from your own list,
attributes, tags — and get back one checked row per image. Each job is a config, not new code.

> **Status: early development.** The pipeline is being built in stages; this README lists only what works
> today. See [docs/ARCHITECTURE.md](https://github.com/01egP/pileorder/blob/main/docs/ARCHITECTURE.md) for the design.

## How it works

pileorder processes **units**: one thing goes in, one checked row comes out. Today a unit is one image file, and
the image can show anything — the config, not the code, decides which fields come back. A few shapes of jobs:

- product photo → title, category from your list, color, alt text;
- photo of a receipt → vendor, date, total;
- screenshot → the values shown on it.

The demo below is the one measured on real data; the other lines show what a config can ask for, not tested
results. The engine works with units, not images: each kind plugs in as an input adapter — image files, PDF
documents and spreadsheet rows are there now. `pileorder not-included` lists what is not there yet.

## Demo: 50 clothing photos → catalog rows

[`examples/clothing/`](https://github.com/01egP/pileorder/tree/main/examples/clothing) is a complete job: 50 photos of second-hand clothes from a
public-domain dataset ([source and license](https://github.com/01egP/pileorder/blob/main/examples/clothing/SOURCE.md)), a config asking for a title, a category
from a list of ten, whether the item is for kids, color, material, alt text and tags, and the dataset's own labels
to compare against.

Run on `gpt-6-luna` (`reasoning_effort: low`, 6 photos per request, 4 requests at a time), December 2026:

| | |
|---|---|
| Processed | 50 of 50, 0 failed, 1 sent to review |
| Tokens | 22,923 in / 3,304 out — about 460 in / 66 out per photo |
| Cost | $0.0039 for the 50 photos — **about $0.08 per 1,000 photos** at the model's list prices |
| Time | about 0.4 s per photo at 4 parallel requests (limited by the API key's rate limits, not by pileorder) |
| `category` vs the dataset's label | 46 / 50 |
| `for_kids` vs the dataset's label | 44 / 50 |

Of the four category mismatches, two are arguably the label's fault (a blazer labelled `Longsleeve`, a utility
jacket labelled `Shirt` — the model said `Outerwear`), one is a sundress-like item labelled `Skirt`, and one is a
pair of tights labelled `Pants`: the model found no category that fits, answered `Other`, and the row was marked
for review instead of being forced into a wrong category. Four of the six `for_kids` mismatches are items the
dataset calls adult that the model took for children's (among them shoes with a monster-truck print and pink plush
boots); two go the other way. `python examples/clothing/score.py` prints every mismatch.

A few result rows (`out/results.csv`, some columns left out):

| title | category | for_kids | color | tags | needs_review |
|---|---|---|---|---|---|
| Black and white graphic T-shirt | T-Shirt | false | Black and white | short sleeve; graphic; colorblock | false |
| Black two-button blazer | Outerwear | false | Black | blazer; two-button; notched lapels | false |
| Pink embroidered ankle boots | Shoes | true | pink | ankle boots; embroidered; ribbon ties | false |
| Navy footed tights | Other | false | navy | tights; footed | true — `category: no allowed value fits (escape value)` |

The dry-run estimate for this job was 23,429 input tokens before any call; the real runs used 22,923.

## What works now

- **Job config in YAML**, validated up front with clear errors. Field types: `string`, `integer`, `number`,
  `boolean`, `date`, `enum`, `list[string]`; enum values inline or from a file. The config compiles into one JSON
  Schema for strict structured output.
- `pileorder scan` — finds images in a folder (recursive) and records them in a local SQLite manifest; skips
  unreadable or oversized files with a reason; links duplicate files so each is processed once.
- **Several photos per product** — `input.group_by: folder` (one folder = one product) or `regex` (files sharing
  a key such as `SKU-123_1.jpg`, `SKU-123_2.jpg`). The model gets all photos of a product in one item and is
  told they show one thing; `max_images_per_unit` caps the photos sent, and `scan` lists the ones left out.
  Adding or removing a photo sends that product back to the queue.
- **PDF documents** — `input.adapter: pdf`: one document = one unit. Page by page, a page with a text layer
  goes to the model as text and a scanned page as an image (`pdf.mode: auto`); `text` or `image` force one way
  (`image` keeps the layout of tables and forms). A document over 10 pages is split into 10-page units
  (`report.pdf#p11-20`), and `scan` says which documents were split. Password-protected or broken files are
  skipped with a reason. A synthetic invoice set to try it on is in `examples/invoices/`.
- **Spreadsheet rows** — `input.adapter: csv`: one row = one unit, its id from the column you name
  (`csv.id_column`), so results join back to your sheet. `text_columns` go to the model as `column: value`
  lines; `image_url_column` adds the row's photo, downloaded at run time (timeout, size cap, retries) and cached
  once per URL. A link that fails fails only its row, with the reason (`HTTP 404`); `run --retry-failed` tries
  again. Rows with an empty or repeated id are skipped with a reason; editing one row sends only that row back
  to the queue. Delimiter and encoding are set in the config. A synthetic listing sheet is in
  `examples/products/`.
- **Folder names as knowledge** — `input.path_hint: parents` adds a line like `Path: Shoes/Running` to each unit
  (a hint: the photo wins when they disagree); `input.path_fields` fills a field straight from the path with a
  regex, without the model and without tokens, and checks it like any other field. Both are off by default:
  file names can be noise or leak internal codes into prompts.
- `pileorder sample --n 30` — processes a random (seeded) sample and writes `report.md`: results, units that
  need review and why, tokens, **measured cost per unit**, and the projected cost and time for the whole set.
  Edit the config and sample again as often as needed.
- `pileorder run` — processes every pending unit, several per request, a few requests at a time. Units missing
  from an answer or broken are retried in smaller requests; one unit that keeps failing fails alone. Stop it
  any time and run it again: finished units are never sent twice, and the sample's results are reused.
- **Checks** on every answer: required fields, dates, values from your list (with the closest value suggested,
  never silently replaced), word / item / length limits, regex. A unit that fails a check is kept and marked
  `needs_review`.
- `pileorder export` — `results.csv` / `.json` / `.jsonl`, one row per unit with `needs_review` and the reasons,
  and the **review sheet** `review.csv` (format `review`): one line per thing to check — `id, source, field,
  value, reason, suggestion` for each failed check, and a line with the error for each failed unit.
- `pileorder status` — unit counts by status and what has been spent so far.
- `--dry-run` on `sample` / `run` — build the requests and estimate tokens and cost without an API key.
  Images are counted with each model's documented scheme; an unknown model gets a rough, high estimate.
  The sample measures the real numbers.

Models: OpenAI (vision + structured outputs), or any OpenAI-compatible endpoint via `OPENAI_BASE_URL`.
Default prices for common models are packaged with a date; set `model.price` in the config if yours is missing
or prices changed. They are a dated snapshot for estimates only — check the provider's pricing page before
quoting costs. pileorder is an independent project, not affiliated with or endorsed by OpenAI.

## Reliability and scale

- The manifest (SQLite) is the only state: every stage can be stopped and re-run, and a crash loses only the
  requests in flight.
- Tested without an API key against a fake model that drops, duplicates, mistypes and refuses answers: retries
  reach only the missing units, and none is processed twice.
- Scale test (`uv run pytest -m slow`): 100,000 units through `scan → sample → run → export` with the fake model.
  Time grows linearly with the number of units (the whole engine overhead is about 12 s per 100,000 on a laptop;
  real runs are bound by the model API). Images in memory are capped by `concurrency × chunk_size`; what grows with
  the pile is bookkeeping of unit ids, about 0.2 KB per unit. Export streams from the database.

## Quick start

Try the demo (needs an OpenAI API key, or any OpenAI-compatible endpoint via `OPENAI_BASE_URL`; the whole demo
costs well under one cent):

Install the command-line tool (`pipx install pileorder` works too):

```bash
uv tool install pileorder
```

Then run the demo from a clone of this repository:

```bash
git clone https://github.com/01egP/pileorder.git
cd pileorder/examples/clothing
export OPENAI_API_KEY=...              # or a .env next to job.yaml or at the repository root
pileorder scan   -c job.yaml
pileorder sample -c job.yaml --n 20    # read out/report.md
pileorder run    -c job.yaml
pileorder export -c job.yaml           # out/results.csv, out/results.json
python score.py                        # compare with the dataset's labels
```

No key yet? `pileorder sample -c job.yaml --n 20 --dry-run` shows the requests' estimated tokens and cost.

For your own photos, a minimal `job.yaml`:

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

Run `pileorder not-included` for the current list (a database writer, an HTML report, Batch API mode).

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run pytest            # fast tests, no API key
uv run pytest -m slow    # scale test, about a minute and a half
```

## License

MIT. The demo photos in `examples/clothing/photos/` are public domain (CC0), see
[SOURCE.md](https://github.com/01egP/pileorder/blob/main/examples/clothing/SOURCE.md).
