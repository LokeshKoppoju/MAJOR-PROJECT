"""A one-layer mean GraphSAGE network with a learned residual regression head."""

import numpy as np
import pandas as pd
from sklearn.preprocessing import StandardScaler
from .features import NAMES


def adjacency(train):
    # Changes instead of levels. Require repeatability across disjoint training periods.
    d = train.assign(bucket=train.time.dt.round("30min"))
    wide = d.pivot_table(index="bucket", columns="site", values="change")
    mid = len(wide) // 2
    a, b = [f.corr(min_periods=140) for f in (wide.iloc[:mid], wide.iloc[mid:])]
    edges = (a > 0.75) & (b > 0.75) & (a < 0.99999) & (b < 0.99999)
    return {s: sorted(edges.index[edges[s] & (edges.index != s)]) for s in edges}


def messages(rows, obs, edges):
    # Rolling as-of joins never use a neighbour reporting later than the issue time.
    pieces = []
    for site, g in obs.groupby("site"):
        h = g[["time", "value"]].copy()
        h["change"] = h.value.diff().where(
            h.time.diff().dt.total_seconds().between(1440, 2160)
        )
        pieces.append((site, h.dropna()))
    out = np.zeros((len(rows), 3))
    for site, h in pieces:
        dest = rows.site.isin(edges.get(site, []))
        if not dest.any():
            continue
        join = pd.merge_asof(
            rows.loc[dest, ["time"]],
            h,
            on="time",
            direction="backward",
            tolerance=pd.Timedelta(minutes=8),
        )
        out[dest] += np.column_stack(
            [join.value.fillna(0), join.change.fillna(0), join.value.notna()]
        )
    out[:, :2] /= np.maximum(out[:, 2:], 1)
    return np.column_stack([rows[NAMES], out])


class GraphHead:
    # H = tanh(X W_self + mean_neighbour(X) W_neighbour + b)
    def fit(self, x, y):
        self.scaler = StandardScaler().fit(x)
        z = self.scaler.transform(x)
        rng = np.random.default_rng(73)
        w = rng.normal(0, 0.2, (x.shape[1], 24))
        bias = np.zeros(24)
        v = rng.normal(0, 0.1, 24)
        self.scale = max(np.std(y - x[:, 0]), 0.001)
        target = (y - x[:, 0]) / self.scale
        for _ in range(42):
            for batch in np.array_split(rng.permutation(len(x)), max(1, len(x) // 192)):
                a = z[batch]
                h = np.tanh(a @ w + bias)
                err = (h @ v - target[batch]) / len(batch)
                grad = err[:, None] * v * (1 - h * h)
                w -= 0.055 * (a.T @ grad + 0.0001 * w)
                bias -= 0.055 * grad.sum(0)
                v -= 0.055 * h.T @ err
        self.params = w, bias, v
        return self

    def embedding(self, x):
        w, b, _ = self.params
        return np.tanh(self.scaler.transform(x) @ w + b)

    def predict(self, x):
        return x[:, 0] + self.scale * (self.embedding(x) @ self.params[-1])
