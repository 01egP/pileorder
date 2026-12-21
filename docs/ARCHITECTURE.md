# pileorder: architecture

How the tool is shaped: layers, sockets, stages and where planned features plug in. Version 0.1 is the
first public version (images → CSV / JSON); 0.2 adds grouped photos, PDFs, spreadsheet rows, a review sheet
and a database writer; 0.3 adds client hand-off (deliveries of what changed, `init`, config reference); 0.4 adds
an accuracy check against a gold file (`eval`); a Batch API mode comes later.

> **Status (version 0.3 built, `eval` added for 0.4).** This document describes the whole design; what later
> versions add is marked with the version.
>
> - **Built (0.1):** core types (`models/`, `interfaces.py`, `errors.py`), plug registries with planned stubs
>   (`plugins.py`), config compiler, response schema and price resolution (`job/`), SQLite manifest
>   (`manifest/`), images adapter, `Scanner`; the run engine: `RunPlanner`, `Orchestrator`, `ChunkWorker` with
>   its seven actions, `RetryPolicy` with shrinking retry rounds; providers `openai`, `dry-run`, `fake`; field
>   checks (`checks/`); CSV / JSON / JSONL export (`export/`); markdown sample report with measured cost and
>   projection (`report/`); `Pipeline` facade; CLI `scan`, `sample`, `run`, `status`, `export`, `not-included`;
>   the demo on a public dataset (`examples/clothing/`) and the 10⁵-unit scale test (`tests/test_scale.py`,
>   `pytest -m slow`).
> - **Built (0.2):** grouped units (`group_by: folder / regex`, `max_images_per_unit`), the path as a hint
>   (`path_hint`) and fields taken from the path (`path_fields`); PDF documents (`adapters/pdf.py`, 10-page split);
>   spreadsheet rows with image links (`adapters/csv_rows.py`); the review sheet (`export/review.py`); the
>   database writer for SQLite and Postgres (`export/db.py`).
> - **Built (0.3):** deliveries of only what changed (`export --new`, `export/delivery.py`), manifest
>   schema 2 with migration; `pileorder init` with job templates (`scaffold.py`, `data/templates/`); the config
>   reference (`docs/CONFIG.md`), linked from config errors; the guide for running a job
>   (`docs/HANDOVER.md`).
> - **Built (0.4):** `pileorder eval`, accuracy against a gold file (`report/eval.py`, config section `eval`);
>   `status --json`, the status as one JSON object with fixed keys (`tests/test_status_json.py`).
> - **Planned for later versions:** run `pileorder not-included`.

## 0. Idea: frame first, clay second, face last

The first version builds the **whole frame** of the tool (every layer, every socket, every stage of the pipeline) but fills
only what a small first job needs. Every future feature already has a **named place** in the frame (a registered
plug that says "planned for version 0.2"), so adding it later means filling a slot, not reshaping the body.

## 1. Design principles

1. **The engine owns the sockets.** The core declares small interfaces (`Protocol`s) for what it needs:
   input adapters, model providers, checks, exporters, report renderers. Outer modules are plugs. The core
   never imports a concrete plug.
2. **Config is compiled, not read.** Raw YAML → validated (Pydantic) → compiled into one frozen `JobSpec`:
   JSON Schema built, enum lists loaded, checks instantiated, prices resolved. The engine receives a ready
   object and knows nothing about YAML.
3. **One stage, one job.** Each class does one step and returns a typed object: Scanner → Planner →
   Orchestrator → ChunkWorker → Exporter / ReportBuilder. A thin facade wires them; nobody does two steps.
4. **The manifest is the boundary on disk.** Every stage reads from and writes to the manifest (SQLite) and
   nothing else. Any stage can be re-run; the manifest is the only state. Same role a contract file plays
   between "build" and "deliver" in a classic ETL.
5. **Plan is data, execution is separate.** The Planner returns a `RunPlan` (plain data, printable, testable);
   the Orchestrator executes it. Dry-run and sample are just different plans or a different provider.
6. **A worker is a workflow of actions.** Processing a chunk is an ordered list of small `ChunkAction`s
   sharing a `ChunkContext`. A new per-chunk step = one new action in the list.
7. **Registries + factories for plugs.** `register(kind, cls)` per socket; the config names the kind.
   Planned plugs are registered as **stubs** that fail fast with the version they arrive in.
8. **Optional features are no-ops when their config is absent.** A job that doesn't use a feature pays
   nothing and behaves as before.
9. **Results are typed and summarise themselves.** `ChunkOutcome`, `RunResult` etc. are dataclasses with
   `summary()`; no dicts passed between layers.
10. **Constructors are honest.** One signature per class, dependencies injected, no "old/new signature"
    juggling, no global state. One concurrency model for the whole run (asyncio + one semaphore).

## 2. The shape

```mermaid
graph TD
    CLI[cli.py: Typer, thin] --> APP[Pipeline facade: composition root]
    APP --> JOB[job/: config compiler → JobSpec]
    APP --> SCAN[Scanner]
    APP --> PLAN[RunPlanner]
    APP --> ORCH[Orchestrator]
    APP --> EXP[Exporters]
    APP --> REP[ReportBuilder → Renderer]

    SCAN -->|InputAdapter| ADP[adapters/: images · pdf · csv]
    SCAN --> MAN[(ManifestStore, SQLite)]
    PLAN --> MAN
    ORCH --> WRK[ChunkWorker: workflow of ChunkActions]
    WRK -->|ModelProvider| PRV[providers/: openai · dry-run · fake · anthropic* · batch*]
    WRK -->|FieldCheck| CHK[checks/]
    ORCH --> RETRY[RetryPolicy]
    ORCH --> MAN
    EXP --> MAN
    EXP -->|db| DB[(SQLite / Postgres)]
    REP --> MAN
    REP --> COST[CostEstimator + PriceTable]
```
`*` = registered stub in 0.1, filled later.

Layers (imports only go downward):

| Layer | Packages | Knows about |
|---|---|---|
| Interface | `cli` | facade only |
| Composition | `app` | everything (wires plugs from registries) |
| Engine | `engine/`, `manifest/`, `checks/`, `report/`, `export/` | `models/`, `interfaces` |
| Plugs | `adapters/`, `providers/`, renderers, exporters | `models/`, `interfaces`, their own libs (openai, pypdfium2, psycopg…) |
| Core types | `models/`, `interfaces.py`, `errors.py` | nothing |

## 3. Domain model (`models/`, plain frozen dataclasses)

| Object | What it is |
|---|---|
| `JobSpec` | compiled job: `InputSpec`, `ModelSpec`, `BatchingSpec`, `FieldSpec[]`, `OutputSpec`, `instructions`, `examples`, built `response_schema`, `semantic_hash` |
| `FieldSpec` | name, type, required, limits (`max_words`, `max_items`, regex), `EnumSpec` (values, `escape_value`, `in_schema: bool`) |
| `Unit` | one thing → one result row: `id`, `sources` (one file, or several for a grouped unit, 0.2), `kind`, `content_hash`, `duplicate_of` |
| `UnitPayload` | what goes to the model for a unit: list of `Part`s (`TextPart`, `ImagePart(bytes, mime)`), provider-agnostic; a grouped unit is several `ImagePart`s, a path hint is one more `TextPart` |
| `ChunkRequest` | `chunk_id`, units with short ids `u1..uN`, payloads, static prefix (system prompt + schema) |
| `ProviderResponse` | raw items, `Usage` (input/output tokens), refusal / finish reason, latency |
| `UnitResult` | per unit: `values`, `check_failures[]`, `needs_review`, tokens share |
| `ChunkOutcome` | done `UnitResult`s, `missing_ids`, `invalid` (id → reason), usage, error |
| `RunPlan` | mode (`sample` / `full`), chunks (lists of unit ids), seed, limits; `summary()` |
| `RunResult` | totals: done / failed / skipped / needs_review, tokens, cost, elapsed; `summary()` |
| `CheckFailure` | field, value, reason, suggestion |
| `Usage`, `Money` | tokens; cost with currency and price-table date |

Unit status in the manifest: `pending → done | failed | skipped` (+ `submitted` reserved for a planned Batch mode).
`in_flight` is **not** persisted: a crash leaves units `pending`.

## 4. Sockets (`interfaces.py`)

```text
InputAdapter      kind: str
                  scan(spec: InputSpec) -> Iterable[ScanEntry | SkippedEntry]   # cheap: no hashing
                  fingerprint(entry: ScanEntry) -> str   # content hash; raises UnreadableInput
                  load(unit: Unit, spec: JobSpec) -> UnitPayload

ModelProvider     name: str; capabilities: {vision, strict_schema, batch}
                  async send(request: ChunkRequest) -> ProviderResponse

FieldCheck        name: str
                  applies_to(field: FieldSpec) -> bool
                  check(field: FieldSpec, value) -> CheckFailure | None

Exporter          format: str
                  export(store: ManifestStore, spec: JobSpec) -> Path | str   # a file, or where the rows went

ReportRenderer    format: str
                  render(data: ReportData, out_dir: Path) -> Path

ChunkAction       name: str
                  async run(ctx: ChunkContext) -> None   # mutates context, raises on hard failure
```

`ManifestStore` is a concrete class, not a socket (SQLite is the design decision, not a plug).

## 5. Components

### `job/`: config compiler
- `loader.py`: read YAML, resolve relative paths against the config file.
- `raw_models.py`: Pydantic models mirroring the YAML (validation, friendly errors).
- `compiler.py`: `JobCompiler.compile(raw) -> JobSpec`: load enum files, decide `EnumSpec.in_schema`
  (short list → in schema with escape value; long list → string + local check), build the enum lookup
  (`dict` casefolded → canonical value), resolve prices, hash. The hash is taken over the **loaded enum
  values**, not the `values_file` path: editing the list must trip the `run` guard.
- `schema_builder.py`: `FieldSpec[]` → JSON Schema for strict structured output
  (`{"items": [{"id", <fields>}]}`, all keys required, optional = nullable, `additionalProperties: false`).
- The raw models are strict: an unknown key is a config error. Planned plugs and commands are registered
  stubs that raise `NotYetAvailable(feature, milestone)` (§8).
- `docs.py`: a validation error ends with a link to its section of [CONFIG.md](CONFIG.md), the user-facing
  reference of every key. A test keeps the two in step: every field and `Literal` value of the raw models
  must be mentioned in its section, and every linked anchor must exist.

### `adapters/`
- `images.py` (0.1): recursive scan, extensions, size guard, hash; `load()` resizes to `image_max_side`.
  `scan()` yields `size` and `mtime_ns` with each entry; the Scanner rehashes only entries whose
  `(size, mtime_ns)` differ from the manifest. `load()` is CPU-bound and is called via `asyncio.to_thread`.
- `pdf.py` (0.2, `pypdfium2`, Apache/BSD; not PyMuPDF, AGPL): one document = one unit; a document over
  10 pages is split into 10-page units whose id carries the range: `a.pdf#p11-20` (the range lives in
  the id, so `Unit`, the manifest and the planner stay as they are; a document of up to 10 pages keeps the plain
  path). `content_hash` of a part = sha256 of the file hash plus the range, so the parts of one document are never
  duplicates of each other, while copies of a document still are, part by part. `scan()` opens each file to count
  pages (unreadable / password-protected / no pages → skipped with the reason) and reports the split through
  the optional `scan_notes()` hook (`Pipeline.scan` adds it to `ScanReport.notes`). `load()` decides **per page**
  (`pdf.mode: auto`): a page with at least `min_text_chars` non-space characters goes as text, otherwise it is
  rendered to fit `image_max_side` and goes as a JPEG; `text` / `image` force one way. Each page starts with
  "Page N:" (numbered as in the whole document); text pages in a row go as one text part (one document text between
  images); text over `max_text_chars` per unit is cut with a note to the model. PDFium is not thread-safe and `load()` runs in worker threads: every PDFium call holds one module lock.
  The manifest counts one file per unit, so the planner's image cap cannot see page images: for `auto` / `image`
  the compiler lowers `chunk_size` to `max_images_per_request // 10` (at least 1): a rule in the compiler
  instead of an image count in the core.
- `csv_rows.py` (0.2): one spreadsheet row = one unit; `input.path` is the CSV file, the id is the row's value in
  `csv.id_column` (stripped). File-only options (`extensions`, `group_by`, `path_hint`, `path_fields`) are
  refused for it in the config. `scan()` streams the file once; each row's `content_hash` is sha256 of the columns
  sent, with their names (`text_columns` non-empty cells + the image URL), taken during that pass and carried on
  the entry (`RowEntry(ScanEntry)` with `row_hash`; `fingerprint()` returns it), so the row is never read twice at
  scan. `size` / `mtime_ns` of a row entry are the length of that material and a 64-bit stamp of its hash, so the
  Scanner's `(size, mtime_ns)` cache works per row: saving the file re-queues only the rows whose sent content
  changed (other columns, row order and line endings do not count). Empty id, a repeated id (the first row wins;
  the repeat is recorded as `<id>#row<N>`), a row with nothing to send, or an image cell that is not an http(s)
  link → skipped with the reason; blank lines are not rows.
  `load()` finds a row by **byte offset**: an index id → offset is built once per process (one pass, under a
  lock) and rebuilt when the file's size / mtime change; a binary line reader feeds `csv.reader`, which pulls
  exactly the lines a record needs, so quoted multi-line cells keep correct offsets (hence ASCII-compatible
  encodings only: utf-8 with or without BOM, cp1251, latin-1…; utf-16 is refused). A row whose content no
  longer matches its `content_hash` fails with "scan again" rather than send other content under its id.
  Text goes as `column: value` lines (cut at `max_text_chars` with a note). The image is downloaded in `load()`
  (stdlib `urllib`; timeout 30 s, `max_file_mb` cap, 3 attempts on network errors and HTTP 408/425/429/5xx),
  verified with Pillow and kept in `<state_dir>/downloads/<sha256(url)>` (written under a temporary name and
  renamed): one fetch per URL per job; failures are not cached. A failed download raises `UnreadableInput`, so
  only that row fails, with the reason in the manifest (`cannot load: image URL: HTTP 404`); `run --retry-failed`
  tries again. A dry run downloads too: the image size drives its token estimate.
- Grouping (0.2) is built **inside** `images.py`: `scan()` yields one `ScanEntry` per unit with several
  `sources`: `none` (one file = one unit), `folder` (a folder's own files; files at the root are skipped),
  `regex` (named group `key` on the file name, across folders; names that don't match are skipped; holds the
  matching paths until the walk ends, the one scan mode whose memory grows with the pile). Members in
  stable path order, `max_images_per_unit` keeps the first N; oversized / empty / over-the-cap members are
  `dropped` and listed by `scan`. A group's scan-cache key is the total size plus a stamp of every member's
  name, size and mtime; `content_hash` = hash of the sorted member hashes (a one-photo group = that photo).
  The planned separate `UnitGrouper` socket was not needed: PDF pages are split, not grouped, and CSV rows
  carry their own id. Extract it if a second adapter ever groups files.
- Path settings (0.2) live in the engine, not in an adapter (`engine/paths.py`), so every adapter gets them:
  a unit's path is its first file relative to `input.path`. `LoadPayloads` adds `TextPart("Path: …")` before
  the unit's content; the `FillPathFields` action fills `path_fields` after validation, before checks; the
  compiler leaves such fields out of the response schema and the prompt (`JobSpec.model_fields`). When either
  is on, results depend on the path, so the Scanner does not link duplicates (`JobSpec.uses_path`).
- `_files.py`: the folder walk and size guards shared by `images` and `pdf`.
- `registry.py`: `ADAPTERS.register("images", ImagesAdapter)`, `register("pdf", PdfAdapter)`, `register("csv", CsvRowsAdapter)`.

### `manifest/`
- `ManifestStore`: open/create, `scan_writer()`, `select(status, mode, limit, seed)`, `commit_chunk(outcome)`
  in one transaction, `copy_to_duplicates`, `reset_sample`, `stats()`, `runs`.
- `schema.sql` + a `schema_version` table (simple forward migrations; Batch mode will need columns).
  `items` also stores `size`, `mtime_ns` (scan cache). Indexes from day one: `status`, `content_hash`,
  `duplicate_of`, `run_id` (see §12).
- Schema 2 (0.3): deliveries. `items.to_deliver` is 1 while a unit has news for the client (a new full-run
  result, or it left the pile after the client got it), `items.delivered_in` is the last delivery that sent it
  (never cleared, so a removal can be reported after a change); a `deliveries` table numbers them. Every write
  that changes a result sets or clears `to_deliver` (`commit_chunk`, `copy_to_duplicates`, `reset_sample`, the
  scan upserts, `missing`). A version 1 manifest is upgraded on open in one transaction; its processed units
  count as not delivered.
- `delivery(formats)`: one delivery as one transaction. The exporters read `Selection(pending=True)` in it, then
  the units are marked and the delivery recorded; a run that wrote meanwhile makes SQLite refuse the marks
  (stale snapshot), so a unit is never marked delivered without being in the files.
- `scan_writer()` writes scan rows in batches of 2,000 (`executemany`) inside one transaction: never one
  transaction per unit, and never every row held in memory until the end.
- `copy_to_duplicates` joins through the primary key (`+c.status` keeps SQLite off the `status` index, which
  would walk every done row after each chunk, O(N²) per run).
- `select(..., seed)` for sample: fetch candidate ids, then `random.Random(seed).sample` in Python
  (SQLite `random()` cannot be seeded).
- `stats()` runs `COUNT … GROUP BY status`: called at start, end and by `status`, never per chunk.

### `engine/`
- `Scanner`: adapter.scan → manifest upsert; reports new / unchanged / skipped / duplicates / split docs.
- `RunPlanner`: picks units by mode (`sample` seeded random N, `full` pending [+ failed]), excludes
  duplicates, applies `--limit`, cuts into chunks of `chunk_size` → `RunPlan`. A chunk also respects
  `max_images_per_request` (a grouped unit counts its photos; one bigger than the cap goes alone); the cut is
  a single greedy O(N) pass.
- `Orchestrator` (asyncio): one `Semaphore(concurrency)` for the whole run; a **bounded** `asyncio.Queue`
  of chunks consumed by a fixed set of `concurrency` consumer tasks (never one task per chunk created up
  front); each consumer runs a `ChunkWorker` for the chunk it took, so at most `concurrency` chunks have
  payloads in memory. After each: `store.commit_chunk(outcome)`, `RetryPolicy` decides what goes back
  to the queue; progress + running cost from **in-memory counters** seeded from `stats()` at start
  (no per-chunk `COUNT`); `Ctrl+C` = stop taking chunks, finish or drop in-flight, manifest consistent.
  Returns `RunResult`.
- `ChunkWorker`: runs its workflow:
  1. `LoadPayloads`: adapter.load per unit
  2. `BuildRequest`: short ids, static prefix + per-request units
  3. `CallModel`: provider.send (transport retries live in the provider / SDK)
  4. `MatchItems`: map `u1..uN` back; missing, duplicated, unknown ids
  5. `ValidateSchema`: per item, against `JobSpec.response_schema`
  6. `RunChecks`: `FieldCheck`s → `check_failures`, `needs_review`
  7. `SplitUsage`: tokens per unit
  Steps 1-2 are "before the call", 4-7 "after the call"; a planned Batch mode would reuse both halves around
  submit / ingest.
- `RetryPolicy`: `decide(outcome, attempts) -> requeue[unit_ids], give_up[unit_id → reason]`.
  Requeues only missing / invalid units until `max_attempts`; units that cannot be loaded give up at once.
  Retries run in **rounds**: round 1 is the plan, each next round cuts the units to retry into requests of
  half the previous size (`chunk_size >> (round − 1)`, never below 1). A poison unit that breaks every request
  it is in ends up alone and fails on its own; its neighbours finish in the smaller requests.
- Error classes inside a run: a broken item → that unit retries; a broken response (refusal, unparseable or
  empty content, transient error still failing after the SDK's retries) → the units of that request retry;
  a non-transient provider error (bad key, unknown model) → the run stops, units stay `pending`.

### `providers/`
- `openai_chat.py` (0.1): `AsyncOpenAI` Chat Completions, strict `response_format` (JSON Schema), images inline
  as base64 data URLs, SDK retries honouring `retry-after` (5 by default). Refusal, empty / cut-off /
  unparseable content → `ProviderResponse` with the reason (never raises for one bad answer). SDK errors still
  failing after retries: bad key, no access, unknown model, no quota left → `ProviderError(transient=False)`
  (the run stops); anything else, a rejected input included → `transient=True` (the request's units retry in
  smaller requests, so one image the API rejects ends up failing alone). `temperature` and `reasoning_effort`
  are sent only when the config sets them (reasoning models accept only their default temperature); both are
  part of `semantic_hash`. The key comes from `OPENAI_API_KEY`; `OPENAI_BASE_URL` (read by the SDK) points it at
  any OpenAI-compatible endpoint. `.env` files are read without overriding the environment, nearest first
  (`env.env_files`): the config's folder and each parent up to the root of its git repository (so one `.env` at
  the repository root serves every job in it), then the working directory. Outside a git repository only the
  config's folder (no walk up to a home folder's `.env`).
- Every provider factory takes the job's `ModelSpec` (`providers.create_provider`).
- `dry_run.py` (0.1): builds the request, estimates tokens, returns nothing. `--dry-run` = this provider.
  `tokens.py` counts images per model: 32-px patches × model multiplier (newer models) or 512-px tiles
  (older ones), from OpenAI's guide or measured on live runs; unknown models get the highest multiplier and a
  "rough" note. Output is sized from the field limits.
- `fake.py` (0.1, used by tests and the demo-without-key): scripted responses with missing ids, junk JSON, 429.
- `anthropic.py` (stub), batch mode (stub, later).

### `checks/`
- `required` (present and non-empty), `type` (formats the schema cannot express: a real `YYYY-MM-DD` date, a
  finite number), `enum` (trim + casefold, O(1) lookup in the compiled dict; difflib suggestion only on a miss,
  the value is never replaced; escape value → review), `limits` (`max_words`, `max_length` (per item for
  lists) and `max_items`), `regex` (full match, compiled once in the compiler).
- `build_checks(spec)`: field name → the checks that apply, built once per run and handed to `RunChecks`.

### `report/`
- Prices: packaged `data/prices.yaml` (USD per 1M tokens, with an `as_of` date; a dated model name uses its
  base name's entry), resolved by the compiler into `ModelSpec.price`; `model.price` in the config overrides
  it. Not part of `semantic_hash`. Unknown model and no override → no cost is shown, the report says why.
- `CostEstimator`: usage → `Money`. Measured cost per unit from the sample, projection for every unit a full
  `run` would still process, time from the sample's measured throughput; share of input tokens spent on the
  shared system prompt + schema.
- `ReportBuilder`: collects `ReportData` from the manifest (sample rows streamed, table cut at 100 rows).
- Renderers: `md` → `report.md` in `output.dir` (0.1), `html` with thumbnails (stub, later).
- `eval.py` (0.4): `Evaluator` scores the manifest against a gold CSV (`EvalSpec`, compiled from the config's
  `eval` section, not part of `semantic_hash`; `--gold` / `--id-column` override it or stand in for it). Gold
  rows are read into memory (a hand-checked set), units are looked up by id. Only `done` units are scored, in
  the chosen kind of run (`--mode sample|full`, default any); failed and unprocessed ones are counted apart.
  Values are compared by field type (text and enum trimmed and casefolded, booleans, numbers as `Decimal`, ISO
  dates, lists as sets); an empty gold cell means the right answer is empty; `rename` maps gold spellings. A
  field with a level separator (`hierarchy`) is also scored per level k (prefix of k levels equal), and an answer
  on the right path that stops above the right node (`higher node`) or goes below it (`deeper node`) is told
  apart from a wrong branch: this is the measure for a field whose value is a node of a large tree. Review
  score: accuracy among flagged and unflagged units, and the share of wrong units flagged. Cost per 1,000 units
  from the scored units' recorded tokens (`CostEstimator`). A gold value that does not parse as its field's
  type stops the command before anything is written; then `eval.md` and `eval_mismatches.csv` go to
  `output.dir` (temporary name, renamed).

### `export/`
- `csv` (lists joined with `; `, `needs_review` column), `json` / `jsonl` (0.1). All exporters stream rows
  from a manifest cursor (`json` writes the array incrementally), so memory stays flat in N. One row per
  processed unit (done and failed, duplicates included, by id): `id`, `status`, the fields, `needs_review`,
  `review_reasons`, `error`. Files are written under a temporary name and renamed, so an interrupted export
  never leaves a half file. `results.<ext>` in `output.dir`.
- `review` (0.2, `review.py`) writes `review.csv` with `id, source, field, value, reason, suggestion`, one line per failed
  check and one per failed unit (empty field, `failed: <error>`), by id; streamed from
  `ManifestStore.iter_review()` (`needs_review = 1 OR status = 'failed'`). `source` is relative to `input.path`
  (the file name for a CSV input). The suggestion is a hint, never applied.
- `db` (0.2, `db.py`): done units upserted by id into a SQLite (stdlib `sqlite3`) or Postgres (optional
  `psycopg` 3, extra `pileorder[postgres]`) table; no ORM. The URL comes from `output.db.url_env`
  (`PILEORDER_DB_URL` by default, `.env` read first); a literal `output.db.url` is allowed only without a password
  (the config is validated for it), and a relative SQLite path is resolved against the config. The table is
  created from the field types when missing (`create_table`); an existing table is used as it is, never altered:
  missing columns are reported with the fix. `output.db.columns` maps export columns to table columns (`id` must be
  mapped, it is the key). Rows come from the same streamed export rows as `csv`, filtered to `done`: a failed
  unit has no values, and an upsert of empty fields would wipe a row the client already has. They go in batches
  of `batch_size` (500), one transaction each; a connection or lock error retries the batch on a fresh connection
  with backoff, up to `max_attempts`. Export is its own stage after the run, so a slow or locked database never
  holds a model slot. The target is checked (settings, URL, driver) before any export file is written. Returns a
  line such as `48 rows to table catalog in sqlite:///…`.
- Every exporter takes `out_dir` and a `Selection` (default: everything). `delivery.py` (0.3):
  `export --new` writes the pending units into `output.dir/deliveries/NNN-date/` (a temporary folder renamed at
  the end; an existing folder is never overwritten), plus `removed.csv` (`id, source, reason, since`) when units
  the client has left the pile; `export --delivery N` writes a lost folder again from `delivered_in = N`.

### `app.py`: `Pipeline` facade (composition root)
`Pipeline.from_config(path)` → compiles `JobSpec`, opens the manifest, picks plugs from registries.
Methods: `scan()`, `sample(n, seed)`, `run(retry_failed, limit)`, `status()`, `export(formats)`,
`deliver(formats)`, `redeliver(n)`, `last_run()`, `undelivered()`, `report()`, `eval(gold, id_column, run_mode)`. The CLI calls only these.

### `cli.py`
`scan`, `sample`, `run`, `status`, `export` (0.1); `init` (0.3); `eval`, `status --json` (0.4).
`status --json` keys are a public contract (`pileorder_version`, `counts`, `spent`, `last_run`, `undelivered`;
costs as decimal strings or `null`): new keys may be added, existing ones are never renamed or removed.
Maps `PileorderError`s to clean messages and exit codes; never prints a traceback for user errors.

### `errors.py`
`PileorderError` → `ConfigError`, `NotYetAvailable(feature, milestone)`, `ProviderError(transient: bool)`,
`ManifestError`.

## 6. Run flow (sample and full)

1. `Pipeline.from_config` → `JobSpec` (fails fast on config errors, before any API call).
2. `scan` → manifest has every unit, duplicates linked, skipped with reasons.
3. `sample --n 30` → `store.reset_sample()` → `RunPlanner(mode=sample)` → `Orchestrator.execute(plan)` →
   `ReportBuilder` → `report.md`. Repeat freely after editing the config (no `--force`).
4. `run` → if `JobSpec.semantic_hash` ≠ hash of existing **full** results → stop, ask for `--force`
   (`--force` processes those units again with the new config, so the output never mixes two configs).
   Sample results are reused only if their hash equals the current one; reused ones become part of the full
   run, so a later `sample` never resets them.
5. Each finished chunk: one transaction → done units written, results copied to duplicates, missing ones
   requeued or marked `failed`.
6. `export` → files in `output.dir`; `status` any time.

`semantic_hash` covers model, instructions, fields, examples, grouping and path-hint / path-field settings, and
for PDF jobs only the `pdf` settings (so the hash of image jobs did not change),
but not `output`, `concurrency`, input paths.

## 7. Where the "face features" go (extension map)

| Feature | Plugs into | Milestone |
|---|---|---|
| PDF documents, 10-page split | `adapters/pdf.py` | 0.2 ✓ |
| Spreadsheet rows, image links | `adapters/csv_rows.py` | 0.2 ✓ |
| Several photos per unit (group by folder / regex) | `adapters/images.py` + planner image cap per request | 0.2 ✓ |
| Path as a hint; fields taken from the path | `engine/paths.py` + compiler (schema without path fields) | 0.2 ✓ |
| Review sheet | `export/review.py` (data already in manifest since 0.1) | 0.2 ✓ |
| Database writer (SQLite, Postgres) | `export/db.py` | 0.2 ✓ |
| HTML report with thumbnails | `report/renderers/html.py` | later |
| `init` scaffold | `cli` + `scaffold.py` + templates in `data/templates/` (images, pdf, csv) | 0.3 ✓ |
| Re-run on new files | `scan` + `run` take only `pending` (0.1); `export --new`, `removed.csv` (0.3) | 0.3 ✓ |
| Config reference, hand-off guide | `docs/CONFIG.md` (guard test: every key documented), `docs/HANDOVER.md` | 0.3 ✓ |
| Poison-unit isolation (halving) | `RetryPolicy` retry rounds | 0.1 (built) |
| Accuracy vs gold file (`eval`), per level for tree values | `report/eval.py` + config `eval` + CLI command | 0.4 ✓ |
| Machine-readable status (`status --json`) | `cli.py`, keys fixed by `tests/test_status_json.py` | 0.4 ✓ |
| Second provider | `providers/anthropic.py` | after 0.3 |
| Batch API (half price) | `providers/batch` + `BatchOrchestrator` reusing worker halves; status `submitted` | later |

## 8. Stub convention

A planned plug is **registered** and raises `NotYetAvailable(feature, milestone)` on use. The CLI prints:
`` Batch API mode (lower cost, results within 24 h) is planned for a later version; not available in this version. `` The README "Not included yet" list is
generated from the same registry, so claims never run ahead of code.

Registries are `plugins.Registry` instances, one per socket (`ADAPTERS`, `PROVIDERS`, `EXPORTERS`,
`RENDERERS`), plus `FEATURES` for planned options and commands that are not plugs (Batch mode). `pileorder not-included` prints the list.

## 9. Repository layout

```
pileorder/
  pyproject.toml            # uv, Python ≥ 3.11, entry point `pileorder`
  src/pileorder/
    cli.py  app.py  interfaces.py  errors.py
    models/  job/  adapters/  manifest/  engine/  engine/actions/
    providers/  checks/  report/  report/renderers/  export/
    data/prices.yaml
  tests/                    # mirrors src; fake provider; fixtures with tiny images
  examples/clothing/        # the demo: CC0 photos, job.yaml with an eval section, labels
  examples/invoices/        # synthetic PDF invoices (text, scans, mixed, long)
  examples/products/        # synthetic listing sheet (CSV rows with image links), db export to SQLite
  docs/ARCHITECTURE.md
  README.md  LICENSE (MIT)  .env.example  docker-compose.yml (Postgres for the db tests)
```

## 10. First version cut: "the clay" (minimum for the first public version)

**Built:** config compiler + schema builder (types: string, integer, number, boolean, date, enum,
list[string]); images adapter; manifest; planner; async orchestrator with one semaphore; chunk worker with
the seven actions; retry of missing units; checks (required, type, enum, limits); OpenAI, dry-run and fake
providers; CSV / JSON export with `needs_review`; markdown report with measured cost and projection;
CLI `scan / sample / run / status / export`; tests for the failure cases (missing / duplicated ids, invalid JSON, refusal, 429, a poison unit, resume after a kill); the scale rules
of §12 (indexes, bounded consumers, streaming export, scan cache, seeded sample); README with demo.

**Stubbed (registered, fail fast):** pdf, csv rows, grouping (folder / regex), path hint / path fields, review sheet, db, html report, init, eval,
anthropic, batch.

**Done when:** a clean clone + `uv tool install` + an API key runs the demo `sample → run → export`;
killing `run` mid-way and re-running processes nothing twice; tests green without a key.

## 11. Decisions

1. asyncio (one semaphore) instead of a thread pool.
2. Enum strategy: short list in schema + escape value; long list as string + local check (threshold in config).
3. `sample` resets freely; the config-hash guard applies only to `run`.
4. First version cut above (what is built vs stubbed).
5. This design note lives in the repository as `docs/ARCHITECTURE.md`.

## 12. Scale & complexity

Notation: N units, C `chunk_size`, K `concurrency`, E enum list size, F fields.

**Where the cost really is: the model.** Requests ≈ ⌈N/C⌉ × (1 + retry share); retries are bounded by
`max_attempts`; with shrinking retry rounds a poison unit costs at most `max_attempts − 1` extra small requests. Tokens ≈ (N/C) × prefix + N × per-unit.
A long enum list in the instructions costs O(E) tokens **per request**; prompt caching and a larger C
amortise it; the sample report shows the prefix share so the client sees where the price comes from.

**Local code must stay linear in N and flat in memory.** Per chunk: matching, validation, checks, usage
split: O(C·F). Rules that keep it so (all in 0.1):

| # | Rule | Prevents |
|---|---|---|
| 1 | Indexes on `items(status)`, `items(content_hash)`, `items(duplicate_of)`, `items(run_id)` in `schema.sql` | O(N) scan per chunk commit → O(N²/C) run |
| 2 | Progress from in-memory counters; `stats()` only at start / end / `status` | per-chunk `COUNT` → O(N²/C) |
| 3 | Bounded queue + K consumer tasks; payloads loaded only for a taken chunk | O(N) tasks and O(N × image) memory |
| 4 | `adapter.load()` via `asyncio.to_thread` | CPU-bound resize blocking the event loop (K requests degrade to 1) |
| 5 | Rehash only when `(size, mtime_ns)` changed; batch upsert in one transaction | re-`scan` reading every byte again; N fsyncs |
| 6 | Seeded sample picked in Python (`random.Random(seed)`) | non-reproducible sample (SQLite `random()` has no seed) |
| 7 | Enum check via compiled casefold dict; difflib only on a miss; regex compiled once | O(E) per value; recompiling per check |
| 8 | Exporters stream from a cursor | O(N) memory on export |
| 9 | CSV rows: hash taken in the one scan pass; at load an id → byte-offset index built once, then a seek per row | re-reading the file per row → O(N²) run |

Correctness note found in the same pass: `semantic_hash` covers enum **values** (loaded content), not the
`values_file` path.

Tests for this (in `tests/`): a 10⁵-unit synthetic manifest with the fake provider: `run` time grows
linearly with N (no quadratic step), peak memory does not grow with N; seeded `sample` returns the same ids twice.
