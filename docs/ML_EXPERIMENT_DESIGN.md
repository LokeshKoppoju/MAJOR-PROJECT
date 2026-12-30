# Time-ordered experiment

Run the two public tasks independently. The split boundaries are 16 November and 1 December 2016 for Birmingham and 1 October 2012 and 1 February 2013 for SFpark. Exclude any earlier observation with a label crossing a boundary. Later predictions may use observations that actually became available since the start of that period. This is rolling one-step evaluation.

Seed 73 and one numerical thread bound cost. Compare persistence, seasonal means, ordinary and ridge regression, random forest, Extra Trees, RBF SVR, XGBoost, histogram gradient boosting and temporal stacking. The occupancy experiment adds GraphSAGE and its SVR head. Compare two depth or regularization settings per tunable family. Ordinary SVR uses at most 3,600 evenly spaced training cases. The graph SVR cap is 3,200. The ridge stack trains on three forward validation blocks internal to training. No random split or shuffling across partitions occurs.

Select each family's settings by validation RMSE. Lock the lowest validation RMSE before test scoring. R² = 1 − SSE/SST, MSE = mean squared residual, RMSE = square root of MSE, MAE = mean absolute residual. Clip occupancy to 0–100 percent and entries at zero. Each report records configuration, timings, sample sizes, facility errors and test metrics. Importance is the change in MAE after a seeded one-column permutation on up to 400 validation examples. Observed time bands are descriptive. The data cannot establish causal effects or citywide peak periods.

See [the comparison](MODEL_BENCHMARK_REPORT.md). One chronological holdout per task cannot quantify year-to-year stability or local calibration.
