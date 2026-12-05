# Next steps

Run every command from this folder (or add `-c path/to/job.yaml`).

1. **API key.** Copy `.env.example` to `.env` and set `OPENAI_API_KEY`.
2. **Input.** __INPUT_STEP__
3. **Config.** Open `job.yaml`: write the `instructions` for your data and list the `fields` you want back.
   Every key has a comment; the ones starting with `#` are optional. The full reference, with defaults:
   https://github.com/01egP/pileorder/blob/main/docs/CONFIG.md
4. **Check without spending.** `pileorder scan` finds the units; `pileorder sample --dry-run` builds the requests
   and estimates the cost of the whole job, with no API call.
5. **Try a sample.** `pileorder sample` processes 30 random units and writes `output/report.md` with the measured
   cost and a projection for everything. Edit the config and sample again until the results look right.
6. **Run.** `pileorder run` processes every unit. It is safe to stop (Ctrl+C) and run again: finished units are
   never sent twice. `pileorder status` shows where it stands.
7. **Export.** `pileorder export` writes the results to `output/` (csv, json, `review.csv` with the units a person
   should look at). It calls no API; repeat it any time.

## Later: new files

Add the new files, then `pileorder scan` and `pileorder run`: only new and changed units are processed.
`pileorder export --new` writes just those into a folder of their own, `output/deliveries/NNN-date/`
(plus `removed.csv` for units that are gone from the input). The full export keeps everything.
The whole routine, how to read the results and what common errors mean:
https://github.com/01egP/pileorder/blob/main/docs/HANDOVER.md

Changed the `instructions` or `fields` after a run? `run` stops and asks for `--force` to redo the earlier
results with the new config.
