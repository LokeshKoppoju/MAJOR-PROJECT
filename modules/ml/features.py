"""Shared, causal numeric features for training and serving."""

from math import sin, cos, pi, log1p


def vector(task, at, current, previous, scale):
    d = 2 * pi * at.weekday() / 7
    h = 2 * pi * (at.hour + at.minute / 60) / 24
    return [
        current,
        current - previous,
        log1p(scale),
        sin(h),
        cos(h),
        sin(d),
        cos(d),
        int(at.weekday() >= 5),
        int(at.weekday() == 4),
    ]


NAMES = [
    "level",
    "change",
    "log_capacity_or_site_scale",
    "sin_time",
    "cos_time",
    "sin_week",
    "cos_week",
    "weekend",
    "friday",
]
