# Forecast to queue sensitivity

For each of 357 held-out SFpark facility-days divide the selected daily forecast by 24. Treat this as a constant hourly arrival rate and compare M/M/c under assumed service rates. These are mathematical scenarios. The source measures neither lane processing speeds nor actual waits.

| Lanes | Assumed vehicles/hour/lane | Overloaded days | Median wait on stable days, min |
|---:|---:|---:|---:|
| 1 | 120 | 119 | 0.6375 |
| 1 | 240 | 18 | 0.1477 |
| 2 | 120 | 18 | 0.0800 |
| 2 | 240 | 0 | 0.0098 |

The daily average hides peaks. No waiting-time accuracy can be calculated. A residual model needs linked queue arrival, service start and service end timestamps plus lane state and rejected arrivals. GNN-to-queue experiments additionally need simultaneous facility-level arrival series with meaningful edges. No artificial queue labels were used for fitting.
