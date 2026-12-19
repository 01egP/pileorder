# Job config reference

A pileorder job is one YAML file, usually `job.yaml` (`pileorder init` writes one with a comment on every key).
This page lists every key: its type, its default and what it does. The config is checked before anything runs;
an unknown key or a wrong value stops the command with the key's path and a link to its section here.

- Paths in the config are relative to the config file's folder (`~` works too).
- Keys marked **hash** change what the model returns. They are part of the config hash; after a `run`, changing
  one makes the next `run` stop and ask for `--force` (see [Changing the config after a run](#changing-the-config-after-a-run)).
  The other keys can be changed at any time.

Contents: [Top level](#top-level) · [input](#input) · [input.csv](#inputcsv) · [input.pdf](#inputpdf) ·
[input.path_fields](#inputpath_fields) · [model](#model) · [model.price](#modelprice) · [batching](#batching) ·
[fields](#fields) · [examples](#examples) · [output](#output) · [output.db](#outputdb) · [eval](#eval) ·
[Environment and .env](#environment-and-env) · [Changing the config after a run](#changing-the-config-after-a-run)

A minimal job for photos:

```yaml
job: product-photos
input:
  path: ./photos
model:
  name: gpt-6-luna
instructions: Each image is one product photo from an online store.
fields:
  - {name: title, type: string, required: true, max_words: 8}
  - {name: category, type: enum, required: true, values: [Clothing, Shoes, Bags]}
```

## Top level

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `job` | string | required | | A name for the job, shown in the report. |
| `input` | mapping | required | | What to read: [input](#input). |
| `model` | mapping | required | | Which model and at what price: [model](#model). |
| `batching` | mapping | see [batching](#batching) | | How units are packed into requests. |
| `instructions` | string | required | hash | What the model is told about every unit. Say what the data is and what not to guess. |
| `fields` | list | required, at least one | hash | The columns of the result: [fields](#fields). |
| `examples` | list | `[]` | hash | Worked answers that show the model the format: [examples](#examples). |
| `output` | mapping | see [output](#output) | | Where and in which formats results are written. |
| `eval` | mapping | none | | The gold file for `pileorder eval`: [eval](#eval). |
| `state_dir` | path | `./.pileorder` | | The manifest (what is done, what is pending) and the download cache. Keep it between runs; deleting it starts the job from zero. |

A long `instructions` text reads best as a folded block:

```yaml
instructions: >
  Each image is one photo of an item for an online store.
  Describe only what is visible in the photo; do not guess a brand.
```

## input

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `adapter` | `images` \| `pdf` \| `csv` | `images` | | What a unit is: a photo (or a group of photos), a PDF document, a spreadsheet row. |
| `path` | path | required | | `images`, `pdf`: a folder, read with its subfolders. `csv`: one CSV file with a header row. |
| `extensions` | list of strings | `images`: `gif jpeg jpg png webp`; `pdf`: `pdf` | | File types to pick up, with or without the dot, any case. Not for `csv`. |
| `max_file_mb` | number | `20` | | Larger files are skipped at scan, with the reason. For `csv`, the size cap of a downloaded photo. |
| `group_by` | `none` \| `folder` \| `regex` | `none` | hash | Several photos of one item (`images` only). `folder`: one folder is one unit. `regex`: files that share a key are one unit (needs `group_regex`). |
| `group_regex` | regex | none | hash | With `group_by: regex`: a regex with a named group `key`, matched against the path relative to `input.path`. `'^(?P<key>[A-Z0-9-]+)_\d+'` makes `IMG-123_1.jpg` and `IMG-123_2.jpg` one unit. |
| `max_images_per_unit` | integer ≥ 1 | no cap | hash | With `group_by`: the first N photos of a unit (by path) are sent; `scan` lists the ones left out. |
| `path_hint` | `none` \| `parents` \| `relative_path` | `none` | hash | Adds a `Path:` line to each unit as a hint for the model. `parents`: the folders above the file (`Shoes/Running`); `relative_path`: the whole path with the file name. The content wins when the two disagree. |
| `path_hint_depth` | integer ≥ 1 | all folders | hash | With `path_hint: parents`: how many folders up, counted from the file. |
| `path_fields` | list | `[]` | hash | Fields filled from the path instead of by the model: [input.path_fields](#inputpath_fields). |
| `csv` | mapping | none | | Required with `adapter: csv`, refused otherwise: [input.csv](#inputcsv). |
| `pdf` | mapping | defaults below | | Only with `adapter: pdf`: [input.pdf](#inputpdf). |

Both path options are off by default: folder and file names can be noise, or leak internal codes into prompts.
With either one on, two identical files in different folders are processed separately.

Adding or removing a photo of a group sends that unit back to the queue on the next `scan`, like any changed file.

### input.csv

One row is one unit. Options for files (`extensions`, `group_by`, `max_images_per_unit`, `path_hint`,
`path_fields`) are refused with `adapter: csv`.

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `id_column` | string | required | | A column with a unique value per row. Results carry it as `id`, so they join back to the sheet. Rows with an empty or repeated id are skipped at scan. |
| `text_columns` | list of strings | `[]` | | Columns sent to the model as `column: value` lines. |
| `image_url_column` | string | none | | A column with a photo link: downloaded at run time (30 s timeout, `max_file_mb` cap, retries), cached once per URL. A link that fails fails only its row. |
| `delimiter` | one character | `,` | | `;` for many European spreadsheet exports, `"\t"` for tab-separated files. |
| `encoding` | string | `utf-8` | | `utf-8-sig`, `cp1252` and other ASCII-compatible encodings. UTF-16 and similar are refused. |
| `max_text_chars` | integer ≥ 100 | `20000` | hash | Text per row; the rest is cut. |

At least one of `text_columns` and `image_url_column` is needed. The columns sent are part of each row's
content: changing `text_columns` or `image_url_column` sends the affected rows back to the queue on the next
`scan`, without `--force`.

```yaml
input:
  adapter: csv
  path: ./input/items.csv
  csv:
    id_column: sku
    text_columns: [title, description]
    image_url_column: image_url
    delimiter: ";"
```

### input.pdf

One document is one unit; a document over 10 pages is split into 10-page units (`report.pdf#p11-20`).

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `mode` | `auto` \| `text` \| `image` | `auto` | hash | `auto`: page by page, a page with a text layer goes as text, a scanned page as an image. `text`: text only. `image`: every page as an image (keeps the layout of tables and forms). |
| `min_text_chars` | integer ≥ 1 | `20` | hash | With `auto`: a page with less text than this is sent as an image. |
| `max_text_chars` | integer ≥ 1000 | `40000` | hash | Text per unit; the rest is cut. |

With pages sent as images, fewer documents go into one request, so a request stays within
`batching.max_images_per_request`.

### input.path_fields

Each entry fills one field from the unit's path relative to `input.path`, with no model call and no tokens. The
value is checked like any other field (an enum value is matched to the list's spelling, so a folder `shoes`
gives `Shoes`). The field is left out of what the model is asked for.

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `field` | string | required | hash | One of the `fields`, of type `string`, `enum` or `date`. |
| `regex` | regex | required | hash | A regex with a named group `value`, searched in the path. No match leaves the field empty (a `required` field then goes to review). |

```yaml
input:
  path: ./input            # input/Shoes/IMG_001.jpg, input/Bags/IMG_002.jpg
  path_fields:
    - field: category
      regex: '^(?P<value>[^/]+)/'
```

At least one field must be left to the model.

## model

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `provider` | string | `openai` | hash | `openai`: OpenAI or any OpenAI-compatible endpoint (`OPENAI_BASE_URL`, see [Environment and .env](#environment-and-env)). To try a config without a key or spending, use `sample --dry-run`. |
| `name` | string | required | hash | The model name, such as `gpt-6-luna`. A name with a date suffix (`name-2026-05-18`) uses the price of its base name. |
| `price` | mapping | the packaged price | | Overrides the packaged price table: [model.price](#modelprice). |
| `image_max_side` | integer 64-4096 | `768` | hash | Photos and page images are scaled down to this many pixels on the long side before sending. Bigger means more detail and more tokens. |
| `temperature` | number 0-2 | not sent | hash | Sent only when set. Leave it unset for reasoning models: they accept only their default. |
| `reasoning_effort` | `none` \| `minimal` \| `low` \| `medium` \| `high` \| `xhigh` \| `max` | not sent | hash | For reasoning models: how much they think before answering. Reasoning is billed as output tokens. |
| `enum_in_schema_max` | integer ≥ 1 | `100` | hash | An enum field with more values than this is not put into the response schema; its list goes into the instructions and the value is checked locally. See `in_schema` in [fields](#fields). |

### model.price

USD per one million tokens. The packaged table is a dated snapshot for estimates (the report prints its date); set `price` when your model is missing from it or prices changed. A model with no price runs,
but the report shows tokens without a cost.

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `input_per_1m` | number ≥ 0 | required | | USD per 1M input tokens. |
| `output_per_1m` | number ≥ 0 | required | | USD per 1M output tokens (reasoning included). |

```yaml
model:
  name: gpt-6-luna
  price: {input_per_1m: 0.10, output_per_1m: 0.50}
```

## batching

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `chunk_size` | integer 1-100 | `6` | | Units per request. More units per request means fewer instructions sent again, but a broken answer costs more to retry. |
| `concurrency` | integer 1-64 | `4` | | Requests at the same time. Lower it if the provider answers with rate limits. |
| `max_attempts` | integer 1-10 | `3` | | Tries per unit before it is marked failed. Units missing from an answer are retried in smaller requests; `run --retry-failed` tries failed units again. |
| `max_images_per_request` | integer ≥ 1 | `12` | | A request never carries more images than this; a unit with more is sent alone. |
| `mode` | `realtime` \| `batch` | `realtime` | | `batch` (the provider's Batch API: cheaper, answers within 24 hours) is planned for a later version and refused for now. |

## fields

The columns of the result, in this order. Every entry:

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `name` | string | required | hash | Lowercase letters, digits and underscores, starting with a letter. `id`, `source`, `needs_review` and `status` are reserved. |
| `type` | `string` \| `integer` \| `number` \| `boolean` \| `date` \| `enum` \| `list[string]` | required | hash | `date` is asked for as `YYYY-MM-DD`. Quote `"list[string]"` in flow style (`{type: "list[string]"}`). |
| `required` | boolean | `false` | hash | An empty value sends the unit to review. A field that is not required may come back empty (`null`). |
| `description` | string | none | hash | Told to the model with the field: what to put there, with an example. |
| `max_words` | integer ≥ 1 | no limit | hash | `string` and `list[string]`: words per value (for a list, per item). |
| `max_items` | integer ≥ 1 | no limit | hash | `list[string]` only: items in the list. |
| `max_length` | integer ≥ 1 | no limit | hash | Characters per value (for a list, per item). |
| `regex` | regex | none | hash | The whole value must match it (for a list, each item): `'^[A-Z]{2}-\d{4}$'` and `'[A-Z]{2}-\d{4}'` mean the same. |
| `values` | list of strings | none | hash | `enum` only: the allowed values. |
| `values_file` | path | none | hash | `enum` only, instead of `values`: one value per line; empty lines and lines starting with `#` are skipped. The values are in the hash, not the file name. |
| `escape_value` | string | `Other` | hash | `enum` only: what the model answers when no value fits. Such units go to review. |
| `in_schema` | `auto` \| `yes` \| `no` | `auto` | hash | `enum` only: put the values into the response schema (strict, the model cannot answer anything else) or into the instructions with a local check. `auto`: in the schema up to `model.enum_in_schema_max` values. |

Limits and checks run on every answer. A value that breaks one is kept, never silently replaced, and the unit
is marked `needs_review` with the reason; for an enum, the closest allowed value is suggested. Two enum values
that differ only in case or spacing are refused.

```yaml
fields:
  - name: title
    type: string
    required: true
    max_words: 8
    description: Short catalog title, e.g. "Blue denim shorts with rolled hems".
  - name: category
    type: enum
    required: true
    values_file: ./categories.txt
  - name: tags
    type: list[string]
    max_items: 5
```

## examples

A few worked answers help the model keep the format. Optional.

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `input_hint` | string | required | hash | A short description of the input the answer belongs to. |
| `output` | mapping | required | hash | The answer: field name to value. Only names from `fields`. |

```yaml
examples:
  - input_hint: a photo of black leather ankle boots
    output: {title: "Black leather ankle boots", category: Shoes, tags: [boots, leather]}
```

## output

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `formats` | list of `csv` \| `json` \| `jsonl` \| `review` \| `db` | `[csv, json]` | | What `export` writes. `csv`, `json`, `jsonl`: `results.*`, one row per unit with `needs_review` and the reasons. `review`: `review.csv`, one line per thing a person should check (`id, source, field, value, reason, suggestion`). `db`: a database table, needs [output.db](#outputdb). |
| `dir` | path | `./out` | | Where files go. `export --new` writes into `deliveries/NNN-date/` inside it. |
| `db` | mapping | none | | Required with the `db` format: [output.db](#outputdb). |

`export` calls no API and can be repeated any time. `export --new` writes only the results not delivered yet,
plus `removed.csv` for units that left the input; `export --delivery N` writes delivery N again.

### output.db

Finished units go into a SQLite or Postgres table, upserted by `id`: a second export updates rows instead of
duplicating them. Failed units are never written; they are in the review sheet.

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `table` | string | required | | The table, optionally with a schema: `catalog_import`, `staging.catalog_import`. |
| `url` | string | none | | A database URL without a password, such as `sqlite:///out/catalog.db` (relative to the config; `sqlite:////abs/path.db` for an absolute path). A URL with a password is refused: put it in `.env`. |
| `url_env` | string | `PILEORDER_DB_URL` | | The environment variable that holds the URL, when `url` is not set. Use either `url` or `url_env`. |
| `columns` | mapping | every column under its own name | | Export column to table column, for a table that exists already. `id` must be mapped (it is the upsert key); columns left out are not written. Export columns: `id`, `status`, the field names, `needs_review`, `review_reasons`, `error`. |
| `create_table` | boolean | `true` | | Create the table if it does not exist. An existing table is used as it is. |
| `batch_size` | integer 1-10000 | `500` | | Rows per transaction. |
| `max_attempts` | integer 1-10 | `3` | | Tries per batch after a dropped connection or a lock, each on a fresh connection. |

```yaml
output:
  formats: [csv, review, db]
  dir: ./out
  db:
    table: catalog_import
    columns: {id: sku, title: name, category: category_name, needs_review: needs_review}
```

Postgres needs the optional driver: `uv tool install "pileorder[postgres]"` (or `pipx install "pileorder[postgres]"`).

## eval

`pileorder eval` compares the results with a gold file: a CSV with the right answers for some units, checked by
a person. It reads the manifest (no `export` needed), calls no API and writes `eval.md` (accuracy per field,
coverage, the review sheet, cost per 1,000 units) and `eval_mismatches.csv` (`id, field, got, want, kind,
needs_review`) into `output.dir`. None of these keys is in the config hash: change them at any time.

| Key | Type | Default | Hash | What it does |
|---|---|---|---|---|
| `gold` | path | required | | The gold CSV. `pileorder eval --gold FILE` overrides it, or works without an `eval` section. |
| `id_column` | string | `id` | | The gold column holding the unit id: the file's path relative to `input.path` for files (`a.pdf#p11-20` for a part of a long PDF), the `input.csv.id_column` value for rows. `--id-column` overrides it. |
| `fields` | mapping | every field with a gold column of its name | | Field to gold column, when the names differ: `{category: label, for_kids: kids}`. Fields left out are not scored. |
| `hierarchy` | mapping | none | | Field to level separator, for a value that is a node of a tree: `"-"` for ids like `hg-11-7-41`, `" > "` for paths like `Home > Kitchen > Kettles`. Such a field is also scored level by level, and an answer that stops at a node above the right one (`higher node`) or goes below it (`deeper node`) is told apart from a wrong branch. For `string` and `enum` fields. |
| `rename` | mapping | none | | Field to `{gold value: value}`, when the gold file names a value differently from the field: `{category: {Outwear: Outerwear}}`. |
| `delimiter` | one character | `,` | | The gold file's column separator. |
| `encoding` | string | `utf-8` | | The gold file's text encoding (a BOM is fine). |

Values are compared by the field's type: text and enum values after trimming and ignoring case, booleans as
`true` / `false` (also `yes` / `no`, `1` / `0`), numbers by value (`12.50` = `12.5`), dates as `YYYY-MM-DD`,
lists as sets (gold items separated by `;`). An empty gold cell means the right answer is an empty field. A gold
value that cannot be read as the field's type stops the command with its row, before anything is written.

Only `done` units are scored; failed units and units without a result are counted apart. `--mode sample` or
`--mode full` scores only the results of that kind of run. The review sheet part says whether the checks catch
the errors: how many of the units with a wrong field were flagged for review.

```yaml
eval:
  gold: ./labels.csv
  id_column: sku
  fields: {category: label, for_kids: kids}
  rename: {category: {Outwear: Outerwear}}
```

## Environment and .env

Secrets never go into the config. pileorder reads them from the environment, and from `.env` files: the one next to the config, then the folders above it up to the root of its git repository,
then the working directory. A variable already set in the environment is never overridden, and a nearer file
wins over a farther one.

| Variable | What it does |
|---|---|
| `OPENAI_API_KEY` | The API key for `provider: openai`. Not needed for `--dry-run`. |
| `OPENAI_BASE_URL` | An OpenAI-compatible endpoint instead of `api.openai.com`. Leave it empty for OpenAI. |
| `PILEORDER_DB_URL` | The database URL for the `db` format (or the variable named in `output.db.url_env`): `sqlite:///path/to/file.db` or `postgresql://user:password@host:5432/db`. |

```bash
# .env, next to job.yaml; never commit it
OPENAI_API_KEY=<your key>
PILEORDER_DB_URL=postgresql://USER:PASSWORD@HOST:5432/DB
```

## Changing the config after a run

Results are stored with the hash of the config that produced them. The hash covers what changes the answers:

- `instructions`, `fields` (with the enum values loaded from `values_file`), `examples`;
- `model`: `provider`, `name`, `image_max_side`, `temperature`, `reasoning_effort`, and `enum_in_schema_max`
  through the fields it moves in or out of the schema;
- `input`: `group_by`, `group_regex`, `max_images_per_unit`, `path_hint`, `path_hint_depth`, `path_fields`;
  `pdf.mode`, `pdf.min_text_chars`, `pdf.max_text_chars`; `csv.max_text_chars`.

When one of these changes after `run` has finished some units, the next `run` stops instead of mixing old and
new answers. Then either:

- `pileorder run --force`: process those units again with the new config (they are paid again);
- or put the old config back and continue.

`sample` results made with the current config are reused by `run`, so sampling, editing and sampling again
costs only the samples.

Everything else (`job`, `input.path`, `extensions`, `max_file_mb`, `csv` columns, `model.price`, `batching`,
`output`, `state_dir`) can be changed without `--force`. A change to what is read (new, changed or removed
files, other CSV columns) shows up on the next `scan`, and only the affected units go back to the queue.
