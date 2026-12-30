# Features and leakage controls

Both training and serving call modules/ml/features.py. Inputs are the latest observed level, change since the preceding observation, log(1 + scale), hour and weekday sine/cosine pairs, and weekend and Friday indicators. Scale is known capacity for occupancy and the trailing seven completed days’ mean for entries. Day attributes describe the latest observed date. The next target is absent from the feature vector.

Seasonal means use training labels by site and target half-hour of week. The baseline reverts to persistence for unknown keys. Standardization fits on training samples only. The graph adds three aggregate peer features. No future neighbour readings, outcome fields, ticket identities or payment totals are inputs. A regression test perturbs a future label while checking that the current features stay fixed.
