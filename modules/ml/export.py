"""Translate fitted regressors into the small read-only arithmetic format."""

import json


def pack(m):
    if isinstance(m, dict):
        return m
    if hasattr(m, "steps"):
        scaler = m[0]
        p = m[-1]
        d = dict(
            mean=scaler.mean_.tolist(),
            scale=scaler.scale_.tolist(),
            bias=float(p.intercept_.item()),
        )
        if hasattr(p, "support_vectors_"):
            return dict(
                d,
                op="svr",
                gamma=float(p._gamma),
                sv=p.support_vectors_.tolist(),
                coef=p.dual_coef_[0].tolist(),
            )
        return dict(d, op="linear", coef=p.coef_.tolist())
    if hasattr(m, "params"):
        w, b, v = m.params
        return dict(
            op="sage",
            w=w.T.tolist(),
            b=b.tolist(),
            v=(v * m.scale).tolist(),
            mean=m.scaler.mean_.tolist(),
            scale=m.scaler.scale_.tolist(),
        )
    trees = []
    bias = 0.0
    if hasattr(m, "get_booster"):
        booster = m.get_booster()
        bias = float(
            json.loads(booster.save_config())["learner"]["learner_model_param"][
                "base_score"
            ].strip("[]")
        )
        for text in booster.get_dump(dump_format="json"):
            nodes = {}

            def visit(n):
                if "leaf" in n:
                    nodes[n["nodeid"]] = [n["leaf"]]
                else:
                    nodes[n["nodeid"]] = [
                        int(n["split"][1:]),
                        n["split_condition"],
                        n["yes"],
                        n["no"],
                    ]
                    for c in n["children"]:
                        visit(c)

            visit(json.loads(text))
            trees.append([nodes[i] for i in range(len(nodes))])
    elif hasattr(m, "_predictors"):
        bias = float(m._baseline_prediction.item())
        for (p,) in m._predictors:
            trees.append(
                [
                    [float(n["value"])]
                    if n["is_leaf"]
                    else [
                        int(n["feature_idx"]),
                        float(n["num_threshold"]),
                        int(n["left"]),
                        int(n["right"]),
                    ]
                    for n in p.nodes
                ]
            )
    else:
        for t in m.estimators_:
            a = t.tree_
            trees.append(
                [
                    [float(a.value[i].item() / len(m.estimators_))]
                    if a.children_left[i] < 0
                    else [
                        int(a.feature[i]),
                        float(a.threshold[i]),
                        int(a.children_left[i]),
                        int(a.children_right[i]),
                    ]
                    for i in range(a.node_count)
                ]
            )
    return dict(op="trees", trees=trees, bias=bias, strict=hasattr(m, "get_booster"))
