# pileorder

Turn piles of images, PDFs or spreadsheet rows into structured, checked data with AI.

pileorder is a small command-line tool for one-off batch jobs: point it at a folder of photos or PDF documents,
or at a CSV sheet, describe the fields you want in a YAML config (a title, a category from your own list,
attributes, tags, values read off a document) and get back one checked row per item, as CSV, JSON or rows in your
database. Each job is a config, not new code.

> **Status: 0.4.** Images, PDF documents and spreadsheet rows in; CSV, JSON, a review sheet and SQLite or
> Postgres out; deliveries of only what changed, for a job that is re-run on new files; accuracy against a gold
> file (`eval`) and the status as JSON for scripts (`status --json`). This README lists only what works today; `pileorder not-included` lists what does not yet.
> The design is in [docs/ARCHITECTURE.md](https://github.com/01egP/pileorder/blob/main/docs/ARCHITECTURE.md).

## How it works

pileorder processes **units**: one thing goes in, one checked row comes out. A unit is an image (or several
photos of one product), a PDF document or a row of a spreadsheet, and it can show anything: the config, not the
code, decides which fields come back. A few shapes of jobs:

- product photos → title, category from your list, color, alt text;
- invoices or receipts as PDF → vendor, date, total;
- a seller's spreadsheet of listings → clean catalog fields, written straight into the store's database.

Each kind of input plugs into the engine as an adapter, and each output as an exporter, so a new kind of job is
a config. The demo below is measured on real data; [`examples/`](https://github.com/01egP/pileorder/tree/main/examples)
has synthetic invoices and a product sheet to try the PDF and CSV inputs on.

## Demo: 50 clothing photos → catalog rows

[`examples/clothing/`](https://github.com/01egP/pileorder/tree/main/examples/clothing) is a complete job: 50 photos
of second-hand clothes from a public-domain dataset
([source and license](https://github.com/01egP/pileorder/blob/main/examples/clothing/SOURCE.md)), a config asking
for a title, a category from a list of ten, whether the item is for kids, color, material, alt text and tags, and
the dataset's own labels to compare against.

Run on `gpt-6-luna` (`reasoning_effort: low`, 6 photos per request, 4 requests at a time), December 2026:

| | |
|---|---|
| Processed | 50 of 50, 0 failed, 1 sent to review |
| Tokens | 22,923 in / 3,304 out, about 460 in / 66 out per photo |
| Cost | $0.0039 for the 50 photos, **about $0.08 per 1,000 photos** at the model's list prices |
| Time | about 0.4 s per photo at 4 parallel requests (limited by the API key's rate limits, not by pileorder) |
| `category` vs the dataset's label | 46 / 50 |
| `for_kids` vs the dataset's label | 44 / 50 |

Of the four category mismatches, two are arguably the label's fault (a blazer labelled `Longsleeve`, a utility
jacket labelled `Shirt`; the model said `Outerwear`), one is a sundress-like item labelled `Skirt`, and one is a
pair of tights labelled `Pants`: the model found no category that fits, answered `Other`, and the row was marked
for review instead of being forced into a wrong category. Four of the six `for_kids` mismatches are items the
dataset calls adult that the model took for children's (among them shoes with a monster-truck print and pink plush
boots); two go the other way. `pileorder eval` prints these numbers and writes every mismatch to
`out/eval_mismatches.csv`.

A few result rows (`out/results.csv`, some columns left out):

| title | category | for_kids | color | tags | needs_review |
|---|---|---|---|---|---|
| Black and white graphic T-shirt | T-Shirt | false | Black and white | short sleeve; graphic; colorblock | false |
| Black two-button blazer | Outerwear | false | Black | blazer; two-button; notched lapels | false |
| Pink embroidered ankle boots | Shoes | true | pink | ankle boots; embroidered; ribbon ties | false |
| Navy footed tights | Other | false | navy | tights; footed | true: `category: no allowed value fits (escape value)` |

The dry-run estimate for this job was 23,429 input tokens before any call; the real runs used 22,923.

## What works now

**Input**

- **Images** from a folder (recursive). `pileorder scan` records them in a local SQLite manifest, skips unreadable
  or oversized files with a reason and links duplicate files, so each is processed once.
- **Several photos per product**: `input.group_by: folder` (one folder = one product) or `regex` (files sharing
  a key such as `SKU-123_1.jpg`, `SKU-123_2.jpg`). The model gets all photos of a product in one item and is
  told they show one thing; `max_images_per_unit` caps the photos sent, and `scan` lists the ones left out.
  Adding or removing a photo sends that product back to the queue.
- **PDF documents**, `input.adapter: pdf`: one document = one unit. Page by page, a page with a text layer
  goes to the model as text and a scanned page as an image (`pdf.mode: auto`); `text` or `image` force one way
  (`image` keeps the layout of tables and forms). A document over 10 pages is split into 10-page units
  (`report.pdf#p11-20`), and `scan` says which documents were split. Password-protected or broken files are
  skipped with a reason. Try it on `examples/invoices/`.
- **Spreadsheet rows**, `input.adapter: csv`: one row = one unit, its id from the column you name
  (`csv.id_column`), so results join back to your sheet. `text_columns` go to the model as `column: value`
  lines; `image_url_column` adds the row's photo, downloaded at run time (timeout, size cap, retries) and cached
  once per URL. A link that fails fails only its row, with the reason (`HTTP 404`); `run --retry-failed` tries
  again. Rows with an empty or repeated id are skipped with a reason; editing one row sends only that row back
  to the queue. Delimiter and encoding are set in the config. Try it on `examples/products/`.
- **Folder names as knowledge**: `input.path_hint: parents` adds a line like `Path: Shoes/Running` to each unit
  (a hint: the photo wins when they disagree); `input.path_fields` fills a field straight from the path with a
  regex, without the model and without tokens, and checks it like any other field. Both are off by default:
  file names can be noise or leak internal codes into prompts.

**Processing**

- **Job config in YAML**, validated up front with clear errors that link to the key's section of the
  [config reference](https://github.com/01egP/pileorder/blob/main/docs/CONFIG.md). Field types: `string`,
  `integer`, `number`, `boolean`, `date`, `enum`, `list[string]`; enum values inline or from a file. The config
  compiles into one JSON Schema for strict structured output.
- `pileorder sample --n 30` processes a random (seeded) sample and writes `report.md`: results, units that
  need review and why, tokens, **measured cost per unit**, and the projected cost and time for the whole set.
  Edit the config and sample again as often as needed.
- `pileorder run` processes every pending unit, several per request, a few requests at a time. Units missing
  from an answer or broken are retried in smaller requests; one unit that keeps failing fails alone. Stop it
  any time and run it again: finished units are never sent twice, and the sample's results are reused.
- **Checks** on every answer: required fields, dates, values from your list (with the closest value suggested,
  never silently replaced), word, item and length limits, regex. A unit that fails a check is kept and marked
  `needs_review`.
- `pileorder eval` compares the results with a gold file (a CSV with the right answers for some units): accuracy
  per field, how many of the wrong answers the review sheet catches, tokens and **cost per 1,000 units**. Values
  are compared by type (text ignoring case, numbers by value, lists as sets); a field that is a node of a tree
  (`hg-11-7-41`, `Home > Kitchen > Kettles`) is also scored level by level. Reads the manifest, calls no API.
- `pileorder status` shows unit counts by status, what has been spent so far, the last run with its cost, and
  how many results are not delivered yet. `status --json` prints the same as one JSON object for scripts and
  schedulers (cron, n8n); costs are decimal strings in USD, `null` when the model has no known price.
- `--dry-run` on `sample` and `run` builds the requests and estimates tokens and cost without an API key.
  Images are counted with each model's documented scheme; an unknown model gets a rough, high estimate.
  The sample measures the real numbers.

**Output**

- `pileorder export` writes `results.csv`, `.json` or `.jsonl`: one row per unit with `needs_review` and the
  reasons.
- **Review sheet** `review.csv` (format `review`): one line per thing to check, `id, source, field, value,
  reason, suggestion` for each failed check, and a line with the error for each failed unit.
- **Database** (format `db`): finished units go into a SQLite or Postgres table, upserted by id, so a second
  export updates rows instead of duplicating them. The table is created if it does not exist; an existing table
  is used as it is, and `output.db.columns` maps export columns to its column names (`id` must be mapped, it is
  the upsert key; columns left out are not written). Rows go in batches of 500, one transaction each, and a batch that hits a dropped connection or a
  lock is retried on a fresh connection. Failed units are never written (an empty upsert would wipe a row you
  already have); they are in the review sheet instead.
- **Only what changed** (`pileorder export --new`): add files to the input folder, `scan` and `run` process only
  the new and changed ones, and `export --new` writes just those results into a folder of its own,
  `out/deliveries/002-2026-12-11/`, in the formats of the config. Units the client already has that left the pile
  (deleted, or unreadable now) are listed in `removed.csv`; nothing is deleted from a database table. A unit is
  marked delivered only after every file is written, so a failed export is simply repeated, and
  `export --delivery 2` writes a lost folder again. The plain `export` still writes the whole current pile.

```yaml
output:
  formats: [csv, review, db]
  dir: ./out
  db:
    table: catalog_import
    columns: {id: sku, title: name, category: category_name, needs_review: needs_review}
```

The database URL is read from `PILEORDER_DB_URL` (in the environment or `.env`; `output.db.url_env` names
another variable): `sqlite:///path/to/file.db` or `postgresql://user:password@host:5432/db`. A URL without a
password may sit in the config as `output.db.url`, such as `sqlite:///out/catalog.db` (relative to the config);
a URL with a password there is rejected, so passwords stay out of files you share. Postgres needs the optional
driver: `uv tool install "pileorder[postgres]"`.

Models: OpenAI (vision + structured outputs), or any OpenAI-compatible endpoint via `OPENAI_BASE_URL`.
Default prices for common models are packaged with a date; set `model.price` in the config if yours is missing
or prices changed. They are a dated snapshot for estimates only: check the provider's pricing page before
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
costs well under one cent).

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
pileorder eval   -c job.yaml           # compare with the dataset's labels: out/eval.md
```

No key yet? `pileorder sample -c job.yaml --n 20 --dry-run` shows the requests' estimated tokens and cost.

`examples/products/` runs the same way and also writes its rows to a SQLite file, `out/products.db`.

For your own data, start a job folder from a template (`images`, `pdf` or `csv`):

```bash
pileorder init my-job --template images   # job.yaml with a comment on every key, input/, output/,
cd my-job                                 # .env.example, .gitignore, NEXT_STEPS.md; existing files are kept
pileorder scan && pileorder sample --dry-run
```

Or write a `job.yaml` by hand (every key is in the
[config reference](https://github.com/01egP/pileorder/blob/main/docs/CONFIG.md)); a minimal one for photos:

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

## Hand-off

A job is meant to be handed over: the person who owns the data runs it again on new files, with their own API
key, without a developer. [docs/HANDOVER.md](https://github.com/01egP/pileorder/blob/main/docs/HANDOVER.md) is
the guide for them: install with `pipx` or `uv tool`, set the key, `scan → sample → run → export`, the weekly
`export --new`, how to read `report.md` and `review.csv`, and what common errors mean.

## Not included yet

Batch API mode, an HTML report with thumbnails, an Anthropic provider:
`pileorder not-included` keeps the current list.

## Development

Requires [uv](https://docs.astral.sh/uv/). The Postgres tests need a database; the others run without one.

```bash
uv sync
uv run pytest            # fast tests, no API key
uv run pytest -m slow    # scale test, about a minute and a half
uv run ruff check .      # linter
uv run pyright           # types
```

CI runs the linter, the type check and the fast tests on every pull request.

For the Postgres tests, set the `PILEORDER_PG_*` variables in `.env` (names in `.env.example`), start the
container with `docker compose up -d` and point `PILEORDER_TEST_PG_URL` at it. Without it those tests are skipped.

## License

MIT. The demo photos in `examples/clothing/photos/` are public domain (CC0), see
[SOURCE.md](https://github.com/01egP/pileorder/blob/main/examples/clothing/SOURCE.md).
