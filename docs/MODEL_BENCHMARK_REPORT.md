# ParkFlow · model comparison

The highlighted methods won by validation RMSE. Test rows were withheld until selection. The batch column times one prediction and scoring pass over each complete test set on this CPU. It excludes upstream feature preparation and service transport, so it cannot establish API latency. R² is a regression statistic. No classification or measured waiting-time task has ground truth here.

## Birmingham · occupancy

Half-hour occupancy. Errors use percentage points and squared percentage points.

| Split | First observation | Last label | Examples |
|---|---|---|---:|
| Train | 2016-10-04 08:25:42 | 2016-11-15 16:30:46 | 16,184 |
| Validation | 2016-11-16 08:27:50 | 2016-11-30 16:28:40 | 5,871 |
| Test | 2016-12-01 08:58:41 | 2016-12-19 16:30:35 | 6,445 |

| Method | Validation RMSE | Test R² | RMSE | MSE | MAE | Batch ms |
|---|---:|---:|---:|---:|---:|---:|
| Persistence | 5.307711 | 0.955992 | 5.286099 | 27.942846 | 3.755551 | 23.844 |
| Seasonal mean | 10.192571 | 0.801605 | 11.223670 | 125.970758 | 8.264914 | 24.692 |
| Linear regression | 2.535985 | 0.991146 | 2.371012 | 5.621698 | 1.591034 | 1.625 |
| Ridge | 2.536035 | 0.991146 | 2.371039 | 5.621828 | 1.591143 | 1.387 |
| Random forest | 2.265444 | 0.992192 | 2.226564 | 4.957587 | 1.493010 | 45.215 |
| Extra Trees | 2.277916 | 0.991570 | 2.313570 | 5.352606 | 1.532358 | 58.907 |
| RBF SVR | 2.525611 | 0.989529 | 2.578481 | 6.648565 | 1.622446 | 848.384 |
| XGBoost | 2.092167 | 0.993268 | 2.067432 | 4.274276 | 1.430181 | 19.831 |
| **Histogram gradient boosting** | 2.072396 | 0.993500 | 2.031482 | 4.126919 | 1.412132 | 35.707 |
| Temporal stack | 2.139712 | 0.993343 | 2.055979 | 4.227050 | 1.415768 | 58.937 |
| GraphSAGE | 2.376550 | 0.991842 | 2.275939 | 5.179897 | 1.532233 | 6.882 |
| GraphSAGE + RBF SVR | 2.257328 | 0.991866 | 2.272620 | 5.164801 | 1.521854 | 905.343 |

Selected version `0aa82ffde1e5ba46`. Held-out MAE by period is 10–13 (1.415), other (1.409). Facility MAE ranges from 0.542 (Others-CCCPS119a) to 3.539 (BHMBCCTHL01).

The previously unseen facility BHMBRTARC01 has R² 0.542193, RMSE 2.466200, MSE 6.082145 and MAE 2.059941. This gap makes the pooled R² unsuitable as a claim about a new city.

[Machine-readable parameters, feature importance and facility errors](../modules/ml/registry/occupancy/occupancy.json)

![Birmingham evaluation](../modules/ml/registry/occupancy/occupancy-evaluation.png)

## SFpark · demand

Next calendar day entries. Errors use entries per day and squared entries per day.

| Split | First observation | Last label | Examples |
|---|---|---|---:|
| Train | 2011-04-07 00:00:00 | 2012-09-30 00:00:00 | 1,626 |
| Validation | 2012-10-01 00:00:00 | 2013-01-31 00:00:00 | 366 |
| Test | 2013-02-01 00:00:00 | 2013-05-31 00:00:00 | 357 |

| Method | Validation RMSE | Test R² | RMSE | MSE | MAE | Batch ms |
|---|---:|---:|---:|---:|---:|---:|
| Persistence | 874.906150 | 0.784805 | 782.869145 | 612884.098039 | 530.154062 | 4.013 |
| Seasonal mean | 870.777818 | 0.905809 | 517.938129 | 268259.905237 | 368.403873 | 4.255 |
| Linear regression | 747.604755 | 0.880987 | 582.197139 | 338953.509086 | 411.823503 | 1.490 |
| Ridge | 747.749078 | 0.880939 | 582.314278 | 339089.918485 | 411.911628 | 1.516 |
| Random forest | 615.233532 | 0.930891 | 443.649150 | 196824.568442 | 295.967403 | 6.061 |
| Extra Trees | 635.753725 | 0.944133 | 398.885724 | 159109.820814 | 260.777436 | 5.974 |
| RBF SVR | 651.419412 | 0.948924 | 381.401039 | 145466.752861 | 242.164819 | 20.639 |
| XGBoost | 643.780275 | 0.916263 | 488.348956 | 238484.702720 | 314.801362 | 4.276 |
| **Histogram gradient boosting** | 582.281225 | 0.936593 | 424.952223 | 180584.391694 | 285.566957 | 4.656 |
| Temporal stack | 592.983368 | 0.945353 | 394.507000 | 155635.773056 | 253.272523 | 8.474 |

Selected version `c3370a595eb29825`. Held-out MAE by period is weekday (251.196), weekend (371.493). Facility MAE ranges from 150.650 (13863) to 454.258 (13852).

SVR performs better on this test interval. Histogram boosting won the preceding validation interval. Reselecting from test scores would compromise independence. Collect a new holdout before changing the selected family.

[Machine-readable parameters, feature importance and facility errors](../modules/ml/registry/demand/demand.json)

![SFpark evaluation](../modules/ml/registry/demand/demand-evaluation.png)
