"""Time-ordered comparisons and deployment artifact generation. Run as a module."""

import argparse, gzip, hashlib, json, platform, time
from datetime import datetime, timezone
from pathlib import Path
import numpy as np
import pandas as pd
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LinearRegression, Ridge
from sklearn.ensemble import (
    RandomForestRegressor,
    ExtraTreesRegressor,
    HistGradientBoostingRegressor,
)
from sklearn.svm import SVR
from sklearn.metrics import mean_squared_error, mean_absolute_error, r2_score
from sklearn.base import clone
from xgboost import XGBRegressor
from threadpoolctl import threadpool_limits
from .features import NAMES
from .data import observations, examples, partitions, SOURCES, RAW
from .graph import GraphHead, adjacency, messages
from .portable import REGISTRY, predict, score, load_model
from .export import pack
from .queueing import estimate


def metrics(y, p):
    mse = mean_squared_error(y, p)
    return {
        k: round(float(v), 6)
        for k, v in dict(
            r2=r2_score(y, p), rmse=np.sqrt(mse), mse=mse, mae=mean_absolute_error(y, p)
        ).items()
    }


def candidates(task):
    c = 5 if task == "occupancy" else 650
    return {
        "linear": [make_pipeline(StandardScaler(), LinearRegression())],
        "ridge": [make_pipeline(StandardScaler(), Ridge(alpha=a)) for a in (1, 20)],
        "forest": [
            RandomForestRegressor(
                n_estimators=48,
                max_depth=i,
                min_samples_leaf=3,
                n_jobs=1,
                random_state=73,
            )
            for i in (9, 15)
        ],
        "extra_trees": [
            ExtraTreesRegressor(
                n_estimators=48,
                max_depth=i,
                min_samples_leaf=3,
                n_jobs=1,
                random_state=73,
            )
            for i in (10, 18)
        ],
        "svr": [
            make_pipeline(
                StandardScaler(), SVR(C=c * f, epsilon=c * 0.02, gamma="scale")
            )
            for f in (1, 5)
        ],
        "xgboost": [
            XGBRegressor(
                n_estimators=170,
                max_depth=i,
                learning_rate=0.07,
                n_jobs=1,
                random_state=73,
            )
            for i in (4, 7)
        ],
        "histogram": [
            HistGradientBoostingRegressor(
                max_iter=130, early_stopping=False, max_leaf_nodes=i, random_state=73
            )
            for i in (15, 35)
        ],
    }


def plot(path, d, preds, importance):
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(3, 2, figsize=(12, 10), layout="constrained")
    a, b, c, e, f, g = axes.flatten()
    r = d.assign(residual=d.y - preds, error=abs(d.y - preds))
    a.scatter(r.y, preds, alpha=0.28, s=7, color="#0e7490")
    lim = max(r.y.max(), preds.max())
    a.plot([0, lim], [0, lim], color="#f97316")
    a.set(xlabel="Observed", ylabel="Forecast", title="Held-out observations")
    b.hist(r.residual, bins=35, color="#0e7490")
    b.set_title("Residuals · observed minus forecast")
    r.groupby(r.time.dt.date).error.mean().plot(
        ax=c, color="#115e59", rot=25, title="Mean absolute error by issue day"
    )
    r.groupby("site").error.mean().sort_values().plot.bar(
        ax=e, color="#115e59", fontsize=6, title="MAE by facility"
    )
    r.groupby("segment").error.mean().plot.bar(
        ax=f, rot=0, color="#0e7490", title="MAE by period"
    )
    pd.Series(importance).sort_values().plot.barh(
        ax=g, color="#0e7490", title="Validation MAE increase after permutation"
    )
    fig.savefig(path, dpi=220)
    plt.close(fig)


def fit(task, horizon, folder, obs=None, scope=None):
    tic = time.monotonic()
    d = observations(task) if obs is None else obs
    train, val, test = partitions(
        examples(d, task, horizon), "local" if scope else task
    )
    groups = train, val, test
    x, v, t = [s[NAMES].to_numpy(dtype=float) for s in groups]
    y = train.y.to_numpy()
    models = {}
    details = {}

    def clip(p):
        return np.clip(p, 0, 100 if task == "occupancy" else np.inf)

    def trial(name, model, fn, config, graph=False):
        start = time.monotonic()
        pred = clip(fn(1))
        elapsed = (time.monotonic() - start) * 1000
        result = metrics(val.y, pred)
        details.setdefault(name, []).append(
            dict(config=config, validation=result, batch_ms=round(elapsed, 3))
        )
        if name not in models or models[name][0] > result["rmse"]:
            models[name] = (result["rmse"], model, fn, config, graph)

    for op in ["persistence", "seasonal"]:
        m = {"op": op}
        if op == "seasonal":
            m["means"] = {
                f"{site}/{key}": float(vv)
                for (site, key), vv in train.groupby(["site", "season"])
                .y.mean()
                .items()
            }
        trial(
            op,
            m,
            lambda i, m=m: np.array(
                [score(m, [r.level], r.site, r.season) for r in groups[i].itertuples()]
            ),
            {},
        )
    sets = candidates(task)
    for name, options in sets.items():
        for model in options:
            ix = (
                np.linspace(0, len(y) - 1, min(3600, len(y)), dtype=int)
                if name == "svr"
                else slice(None)
            )
            model.fit(x[ix], y[ix])
            trial(name, model, lambda i, m=model: m.predict((x, v, t)[i]), str(model))
    # Stacking uses only strictly earlier training labels to produce out-of-fold inputs.
    bases = [sets["ridge"][0], sets["histogram"][0], sets["extra_trees"][0]]
    oof = []
    truth = []
    for chunk in np.array_split(train.time.unique(), 4)[1:]:
        past = train.label_at < chunk[0]
        hold = train.time.isin(chunk)
        oof.append(
            np.column_stack(
                [clone(m).fit(x[past], y[past]).predict(x[hold]) for m in bases]
            )
        )
        truth.extend(y[hold])
    meta = Ridge(alpha=10).fit(np.vstack(oof), truth)

    def stack(i):
        return meta.predict(np.column_stack([m.predict((x, v, t)[i]) for m in bases]))

    trial("stack", ("stack", bases, meta), stack, meta.coef_.tolist())
    edges = {}
    if task == "occupancy" and scope is None:
        edges = adjacency(train)
        if any(edges.values()):
            gx = [messages(g, d, edges) for g in groups]
            head = GraphHead().fit(gx[0], y)
            trial(
                "graph_sage",
                head,
                lambda i: head.predict(gx[i]),
                {"hidden": 24, "epochs": 42},
                True,
            )
            # Embedding frozen before fitting SVR. Only train-label supervision is used.
            ix = np.linspace(0, len(y) - 1, min(3200, len(y)), dtype=int)
            for c in (3, 15):
                svm = make_pipeline(StandardScaler(), SVR(C=c, epsilon=0.15)).fit(
                    head.embedding(gx[0][ix]), y[ix] - x[ix, 0]
                )
                trial(
                    "graph_svr",
                    ("graph", head, svm),
                    lambda i, m=svm: gx[i][:, 0] + m.predict(head.embedding(gx[i])),
                    {"C": c},
                    True,
                )
    winner = min(models, key=lambda k: models[k][0])

    # Seal selection before computing test metrics.
    def encode(model):
        if isinstance(model, tuple):
            kind, a, b = model
            if kind == "stack":
                return dict(
                    op="stack",
                    coef=b.coef_.tolist(),
                    bias=float(b.intercept_),
                    models=[pack(m) for m in a],
                )
            return dict(pack(a), svr=pack(b))
        return pack(model)

    def export(name):
        _, model, _, _, graph = models[name]
        data = dict(
            task=task,
            horizon=horizon,
            name=name,
            features=NAMES + (["peer_level", "peer_change", "degree"] if graph else []),
            model=encode(model),
            edges=edges if graph else {},
        )
        raw = json.dumps(
            data, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode()
        version = hashlib.sha256(raw).hexdigest()[:16]
        data["version"] = version
        blob = gzip.compress(
            json.dumps(data, allow_nan=False, separators=(",", ":")).encode(), mtime=0
        )
        filename = f"{task}-{name}-{version}.json.gz"
        record = dict(
            task=task,
            file=filename,
            version=version,
            sha256=hashlib.sha256(blob).hexdigest(),
        )
        (folder / filename).write_bytes(blob)
        return record, load_model(folder, record)

    folder.mkdir(parents=True, exist_ok=True)
    record, portable = export(winner)
    extra = {k: export(k)[0] for k in models if k.startswith("graph") and k != winner}
    scores = {}
    for name, (_, model, fn, config, graph) in models.items():
        start = time.perf_counter()
        pred = clip(fn(2))
        scores[name] = dict(
            validation_rmse=models[name][0],
            test=metrics(test.y, pred),
            test_batch_ms=round(1000 * (time.perf_counter() - start), 3),
            parameters=config,
        )
        if name == winner:
            chosen = pred
    input_v, input_t = (gx[1], gx[2]) if models[winner][4] else (v, t)

    # Use the same implementation as the gateway. Test the portable round trip.
    def serve(xx, gg):
        return np.array(
            [
                predict(portable, xx[j].tolist(), r.site, r.season)
                for j, r in enumerate(gg.itertuples())
            ]
        )

    restored = serve(input_t, test)
    if not np.allclose(chosen, restored, atol=0.0005, rtol=2e-5):
        raise ValueError(
            f"{winner} serialization disagreement {np.max(abs(chosen - restored))}"
        )
    sample = val.iloc[: min(400, len(val))]
    data = input_v[: len(sample)]
    base = mean_absolute_error(sample.y, serve(data, sample))
    importance = {}
    for i, key in enumerate(portable["features"]):
        dx = data.copy()
        dx[:, i] = np.random.default_rng(73).permutation(dx[:, i])
        importance[key] = round(
            mean_absolute_error(sample.y, serve(dx, sample)) - base, 5
        )
    test = test.copy()
    test["segment"] = (
        np.where(test.issue.dt.hour.between(10, 13), "10–13", "other")
        if task == "occupancy"
        else np.where(test.issue.dt.weekday >= 5, "weekend", "weekday")
    )
    test["prediction"] = chosen
    test["error"] = abs(chosen - test.y)
    test[["site", "time", "label_at", "y", "prediction", "segment"]].to_csv(
        folder / (task + "-holdout.csv"), index=False
    )
    plot(folder / (task + "-evaluation.png"), test, chosen, importance)
    metadata = dict(
        record,
        trained_at=datetime.now(timezone.utc).isoformat(),
        name=winner,
        horizon_minutes=horizon,
        scope=scope or ("Birmingham" if task == "occupancy" else "SFpark"),
        sources={
            k: v
            for k, v in SOURCES.items()
            if k.endswith(".zip") == (task == "occupancy")
        }
        if not scope
        else {},
        units="percent" if task == "occupancy" else "entries/day",
        test=scores[winner]["test"],
        training_mean=float(y.mean()),
        training_sd=float(y.std()),
        inputs_mean=x.mean(0).tolist(),
        inputs_sd=x.std(0).tolist(),
    )
    report = dict(
        champion=metadata,
        seed=73,
        split=[
            dict(start=str(g.time.min()), last_label=str(g.label_at.max()), n=len(g))
            for g in groups
        ],
        candidates=details,
        comparison=scores,
        edges=edges,
        artifacts=extra,
        importance=importance,
        mae_by_site=test.groupby("site").error.mean().to_dict(),
        mae_by_period=test.groupby("segment").error.mean().to_dict(),
        unseen_sites=sorted(set(test.site) - set(train.site)),
    )
    if report["unseen_sites"]:
        unseen = test[test.site.isin(report["unseen_sites"])]
        report["unseen_metrics"] = metrics(unseen.y, unseen.prediction)
    if task == "demand":
        # Average day sensitivity analysis only. Lane service assumptions are not field measurements.
        scenarios = []
        for c in (1, 2):
            for mu in (120, 240):
                results = [estimate(float(n) / 24, mu, c) for n in chosen]
                stable = [
                    v["wait_minutes"] for v in results if v["wait_minutes"] is not None
                ]
                scenarios.append(
                    {
                        "servers": c,
                        "assumed_per_lane_hour": mu,
                        "overloaded": len(results) - len(stable),
                        "median_stable_minutes": float(np.median(stable))
                        if stable
                        else None,
                    }
                )
        report["scenario_only"] = scenarios
    (folder / (task + ".json")).write_text(
        json.dumps(report, indent=2, allow_nan=False)
    )
    print(task, metadata, report["split"], round(time.monotonic() - tic, 2), flush=True)
    return metadata


if __name__ == "__main__":
    arg = argparse.ArgumentParser()
    arg.add_argument("--task", choices=["occupancy", "demand", "all"], default="all")
    arg.add_argument("--horizon", type=int, default=30)
    arg.add_argument("--out", type=Path, default=RAW / "candidates")
    args = arg.parse_args()
    with threadpool_limits(limits=1):
        for task in ["demand", "occupancy"] if args.task == "all" else [args.task]:
            fit(task, 1440 if task == "demand" else args.horizon, args.out / task)
