# Model lifecycle

The gateway reads the two pinned numeric tree models directly. No training package or model server is needed to serve them. Files are gzip JSON and evaluated with an allowlisted arithmetic interpreter. Pinning binds the report to the artifact. Protect the release directory independently. Anyone able to replace both pins and models is inside the trust boundary.

## Rebuild outside the live registry

Use Python 3.12 in a separate environment and the project root.

```sh
python -m pip install -r requirements.txt -r modules/ml/requirements.txt
python -m modules.ml.data
python -m modules.ml.train
python -m pytest -q tests/test_ml.py -k "not authorized"
```

The default command trains both workloads at the served horizons. To reduce compute select `--task demand` or `--task occupancy`. Training uses a single thread and writes runtime_data/ml/candidates. Alternate occupancy horizons 60, 180, 360 and 1440 minutes are research options subject to sufficient aligned observations. They are outside the served interface. The reports, portable winners, additional graph models, holdout CSVs and six-panel evaluation plots are generated together. Row-level holdouts remain local. Timing and artifact encoding may vary across platforms.

## Review a local challenger

Run `python -m modules.ml.local occupancy --site PARK-001 --out runtime_data/ml/review-001` against a private copy of the gateway DB. Pass `--database` for another path. A run needs at least 160 distinct observations, five different levels and at least 30 eligible examples per time partition. Local partitions use the first 60%, next 20% and final 20% of timestamps with purging. Empty data, flat demo lots and sparse coverage are rejected. Repeat for demand only with adequate daily observations. This path has no local accuracy claim.

Compare challenger and incumbent on the same sites, dates and units, including late and missing observations. Check the graphs, coverage, latency, per-site errors and hashes. A release maintainer can stage a reviewed change on a writable, offline copy of the release. Substitute the actual reviewed SHA-256 of the report.

```powershell
Get-FileHash runtime_data/ml/review-001/occupancy.json -Algorithm SHA256
python -m modules.ml.governance occupancy --candidate runtime_data/ml/review-001 --approve-sha256 <lowercase-digest>
python -m modules.ml.governance occupancy --approve-sha256 <previous-digest>
```

The last command rolls back. The tool checks the model hash, feature order, horizon, minimum split sizes, finite scores, winner and a numeric probe. A reviewed version is archived and a single atomic manifest change selects it. reviews.jsonl records the prior digest. Rebuild read-only images after approval. Only one active version per target is supported. A site-scoped version refuses other sites. Avoid promoting it over a multi-site deployment. Drift never triggers promotion.
