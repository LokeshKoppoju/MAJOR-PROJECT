# Preprocessing

1. Run `python -m modules.ml.data` after installing training requirements. Downloads are size-bounded and hash checked in runtime_data/ml. Cached inputs are checked again during training.
2. Verify the four Birmingham columns, remove 216 exact duplicates and 385 invalid counts (12 negative and 373 above capacity). No missing cells were found. Retain 35,116 rows with unique site-time keys. Convert to 100 × count / capacity. Gaps in time remain gaps.
3. For SFpark, skip two title lines and propagate only merged usage-type headings within a file. Parse the local date and numeric thousands separators. Validate unique category/day keys and nonnegative totals. Sum 5,910 category rows to 2,376 garage-days. Six zero counts are retained as reported. Missing counts are never imputed.
4. Sort within each site. For Birmingham require a previous reading 24–36 minutes earlier and a target reading within six minutes of the half-hour horizon. For SFpark require consecutive days and a trailing seven-day scale. Construct labels by timestamp. Purge split-crossing samples.
5. Use local historical wall clocks for the public exports. They provide no per-row offsets. Live PMS times require offsets. The site clocks are Europe/London and America/Los_Angeles. No local-to-UTC conversion is inferred from an ambiguous public timestamp.
