# Running your pileorder job

This guide is for the person who runs a pileorder job day to day: you have a job folder (a `job.yaml` and
your files) and want to process new files yourself, without a developer. It needs no programming; you type a few
commands in a terminal. Every config key is described in the
[config reference](https://github.com/01egP/pileorder/blob/main/docs/CONFIG.md).

## 1. Install once

pileorder needs Python 3.11 or newer. Install it as a command-line tool with either
[pipx](https://pipx.pypa.io/) or [uv](https://docs.astral.sh/uv/):

```bash
pipx install pileorder
```

```bash
uv tool install pileorder
```

If your results go into a Postgres database, install the version with the Postgres driver instead:
`pipx install "pileorder[postgres]"` or `uv tool install "pileorder[postgres]"`. SQLite needs nothing extra.

Check it works:

```bash
pileorder --version
```

To update later: `pipx upgrade pileorder` or `uv tool upgrade pileorder`.

## 2. Set up the job folder

If you were handed a job folder, use it as it is. To start a new one from a template (`images`, `pdf` or `csv`):

```bash
pileorder init my-job --template images
cd my-job
```

A job folder looks like this:

| Path | What it is | Share it? |
|---|---|---|
| `job.yaml` | What to read, what to ask the model, which fields come back | Yes |
| `input/` | Your files (photos, PDFs or a CSV sheet) | As you like |
| `.env` | Your API key and database address | **Never** |
| `.pileorder/` | The manifest: what is done, what is pending | Keep it, do not edit it |
| `output/` | Results, the review sheet, the sample report | Yes |

**Keep `.pileorder/`.** It is what lets pileorder process only new files and never pay for the same file twice.
If it is deleted, the next run processes everything again. Back it up together with `output/`.

Run every command below from the job folder, or add `-c path/to/job.yaml` to it.

## 3. Add your API key

Copy `.env.example` to `.env` and fill it in:

```bash
OPENAI_API_KEY=<your key>
# only with an OpenAI-compatible service instead of OpenAI itself:
OPENAI_BASE_URL=<the service's address>
# only if results go into a database:
PILEORDER_DB_URL=postgresql://USER:PASSWORD@HOST:5432/DB
```

The key is billed by your provider for every request: pileorder itself is free. Keep `.env` out of email, chats
and git (the job folder's `.gitignore` already leaves it out).

## 4. First run: check, sample, run, export

```bash
pileorder scan                 # find the files and record them
pileorder run --dry-run        # estimate tokens and cost of the whole job, no API call, no charge
pileorder sample               # process 30 random items, write output/report.md
pileorder run                  # process everything that is left
pileorder export               # write the results to output/
```

- **`scan`** prints what it found: `new`, `changed`, `unchanged`, files that are gone, files skipped with the
  reason (unreadable, too large, a broken PDF) and duplicates, which are processed once.
- **`sample`** is the cheap check before the real spend. Read `output/report.md` (below), change the
  `instructions` or `fields` in `job.yaml` if the answers are not right, and sample again. `run` reuses the
  sample's results, so they are not paid twice.
- **`run`** can be stopped any time (Ctrl+C) and started again: finished items are never sent twice.
  `pileorder run --limit 200` processes at most 200 items, if you want to go in steps.
- **`export`** calls no API and can be repeated as often as you like.

## 5. Every week (or whenever new files arrive)

Put the new files into `input/` (or replace the CSV with the new version of the sheet), then:

```bash
pileorder scan
pileorder run
pileorder export --new
```

`scan` finds what is new or changed, `run` processes only those, and `export --new` writes just their results into
a folder of their own, numbered and dated, so nothing you delivered before is overwritten:

```
output/deliveries/001-2026-12-04/
output/deliveries/002-2026-12-11/
```

If something left the pile since the last delivery (a file was deleted, or a row removed from the sheet), the
delivery folder also has `removed.csv` listing those items. Nothing is deleted from your database: decide
yourself whether to remove those rows.

Good to know:

- An **edited file** (or an edited CSV row) is processed again; an untouched one never is.
- A **renamed or moved file** counts as one item gone and one new item.
- **`export --delivery 2`** writes delivery 2 again if its folder was lost.
- The plain **`pileorder export`** still writes the whole pile, all deliveries together.
- **`pileorder status`** tells where things stand: how many items are pending, done and failed, the last run and
  its cost, the total spent, and how many results are not delivered yet. Files that left the input folder are
  counted there as `skipped`. **`pileorder status --json`** gives the same numbers as JSON, for a script that checks
  the weekly run or adds up the cost.

You can put the three commands into a scheduled task (cron on macOS or Linux, Task Scheduler on Windows); run them
from the job folder so the `.env` there is found.

## 6. Reading the results

### `output/report.md` (after `sample`)

- **Results**: how many items were processed, how many need review, how many failed; requests, tokens and time.
- **Cost**: what the sample cost and the cost per item, measured on your data.
- **Projection for the full run**: items still to process, the estimated cost and time, and the cost per 1,000
  items. Prices are a dated snapshot packaged with pileorder; check your provider's price page before quoting
  costs, or set `model.price` in `job.yaml`.
- **Problems**: which fields sent items to review and why failed items failed.
- **Units**: the sampled items with their answers, then the config that was used.

### `results.csv` / `results.json`

One row per item: `id` (the file path or the CSV id), `status`, one column per field, then `needs_review`,
`review_reasons` and `error`. Lists are joined with `; ` in the CSV.

### `review.csv`: what a person should look at

One line per thing to check, with the columns `id, source, field, value, reason, suggestion`:

- a **failed check**: a required field left empty, a value not in your list (with the closest allowed value as
  the `suggestion`; pileorder never replaces it silently), a title over the word limit, a date that is not a date;
- a **failed item**, with the error in `reason`.

An item in review still has its answer in the results, marked `needs_review: true`. Fix it by hand, or improve
the `instructions` and run again with `--force` (see below).

### The database (format `db`)

Done items are written into the table, matched by `id`: a second export updates rows instead of adding them again.
Failed items are never written; they are in `review.csv`.

## 7. Common problems

| You see | What to do |
|---|---|
| `OPENAI_API_KEY is not set` | Create `.env` next to `job.yaml` (step 3), or run the command from the job folder. |
| `OpenAI API error 401` | The key is wrong or revoked. With a service other than OpenAI, `OPENAI_BASE_URL` must be set too. |
| `no quota left on this API key` | Add credit or raise the limit at your provider, then run `pileorder run` again: it continues where it stopped. |
| `OpenAI API error 429` (rate limit) | pileorder retries by itself. If it keeps happening, lower `batching.concurrency` in `job.yaml`. |
| `the config changed since N units were processed` | You edited `instructions`, `fields` or the model after a run. `pileorder run --force` redoes those items with the new config (they are paid again); or put the old config back. |
| Items `failed` after a run | `pileorder run --retry-failed` tries them again. The reason is in `review.csv`. |
| `response cut off at the output token limit` | Lower `batching.chunk_size` (fewer items per request). |
| A config error with a link | The message names the key; the link opens its section of the config reference. |
| A file is `skipped` at scan | The reason is printed: unreadable, over `max_file_mb`, password-protected PDF. Fix the file and scan again. |
| A CSV row failed with `HTTP 404` | The row's image link is broken. Fix the link in the sheet, then `scan` and `run`: the edited row goes back to the queue. |

What may be changed in `job.yaml` without `--force`, and what not, is listed in the config reference under
[Changing the config after a run](https://github.com/01egP/pileorder/blob/main/docs/CONFIG.md#changing-the-config-after-a-run).
