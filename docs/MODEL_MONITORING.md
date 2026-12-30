# Operational monitoring

The gateway obtains authenticated facility snapshots. It rejects naive dates, inconsistent counts, snapshots over three minutes old or more than ten seconds ahead, and unknown facilities. Missing history, unavailable models and invalid queue settings produce separate states. With no model output, continue using authoritative interval results.

The operator endpoint GET /api/admin/ml shows model metadata, shift flags, grouped forecast means, latency, version and matched MAE. Each site, target, half-hour and version retains a single latest event for 90 days. Group status counts measure sampled bins, not every request. Mean time covers feature preparation and inference within the gateway. Age and target timestamps are returned with predictions.

For each vector compare each feature with its training mean and standard deviation. Flag any standardized deviation above three, with a small scale floor. Groups with at least one fifth shifted are flagged for review. Check shifts in the mean forecast, missing bins and matched errors alongside capacity changes. This is a screening heuristic. Rare binary features can raise alerts. No automatic model switch or pager runs.

Occupancy is matched when a later reading falls within three minutes of target. A daily total is matched to its completed local day boundary, allowing two hours for offset transitions. The separate ml_observations table retains up to 730 days of site aggregates. Collection is driven by analytics reads. Low traffic produces sparse labels. Expiry runs on subsequent writes. There is no continuous sensor feed.

Use [the review procedure](MODEL_DEPLOYMENT.md) after checking capture completeness, date offsets, changes in access policy and sample size.
