"""Learn empirical affine invariants on linear and pair-product telemetry features."""

from __future__ import annotations

from math import fsum, isfinite, sqrt
from statistics import fmean


def _value(frame, name):
    v = frame
    for key in name.split("."):
        v = v[key]
    if type(v) not in (float, int) or not isfinite(v):
        raise ValueError(f"missing finite telemetry for {name}")
    return float(v)


def _features(frame, names, terms):
    values = {k: _value(frame, k) for k in names}
    result = [values[t[0]] if len(t) == 1 else values[t[0]] * values[t[1]] for t in terms]
    if not all(map(isfinite, result)):
        raise ValueError("product exceeds numerical range")
    return result


def _dot(a, b):
    return fsum(x*y for x, y in zip(a, b))


def _deviation(features, relation):
    return fsum(w*(x-c)/s for w, x, c, s in zip(
        relation["weights"], features, relation["centers"], relation["scales"]
    ))


def discover(train, holdout, fields, *, products=True, tolerance=1e-5):
    """Chronological fit and independent acceptance. Tolerance is dimensionless per relation."""
    if not 1 <= len(fields) <= 12 or any(not isinstance(k, str) or not k for k in fields):
        raise ValueError("expected 1..12 named telemetry fields")
    if len(set(fields)) != len(fields) or not 0 < tolerance <= 0.1:
        raise ValueError("invalid fields or normalized tolerance")
    terms = [[k] for k in fields]
    if products:
        terms.extend([a, b] for i, a in enumerate(fields) for b in fields[i:])
    if not max(8, len(terms)+2) <= len(train) <= 2048 or not 4 <= len(holdout) <= 2048:
        raise ValueError("need more training frames than features and at least four holdout frames")
    data = [_features(frame, fields, terms) for frame in train]
    valid = [_features(frame, fields, terms) for frame in holdout]
    columns = list(zip(*data))
    centers = [fmean(c) for c in columns]
    scales = [max(abs(v-c) for v in col) for col, c in zip(columns, centers)]
    count = len(terms)
    basis = []
    relations = []
    # Each orthonormal column retains its coordinates in the original feature
    # dictionary. A dependent column therefore supplies an explicit invariant.
    for j, (column, center) in enumerate(zip(columns, centers)):
        weights = [0.0] * count
        weights[j] = 1.0
        if scales[j] <= tolerance * max(1.0, abs(center)):
            scales[j] = max(1.0, abs(center))
            residual = [(x-center)/scales[j] for x in column]
        else:
            residual = [(x-center)/scales[j] for x in column]
            for _ in range(2):
                for u, coeff in basis:
                    projection = _dot(residual, u)
                    residual = [v-projection*b for v, b in zip(residual, u)]
                    weights = [v-projection*b for v, b in zip(weights, coeff)]
        if max(map(abs, residual)) > tolerance:
            norm = sqrt(_dot(residual, residual))
            basis.append(([v/norm for v in residual], [v/norm for v in weights]))
            continue
        # Only prior columns with nonzero weights participate in this model.
        indices = [i for i, v in enumerate(weights) if abs(v) > 1e-12]
        model = {
            "terms": [terms[i] for i in indices], "weights": [weights[i] for i in indices],
            "centers": [centers[i] for i in indices], "scales": [scales[i] for i in indices],
            "threshold": tolerance,
        }
        train_peak = max(abs(_deviation([row[i] for i in indices], model)) for row in data)
        holdout_peak = max(abs(_deviation([row[i] for i in indices], model)) for row in valid)
        if max(train_peak, holdout_peak) <= tolerance:
            relations.append(dict(model, train_linf=train_peak, holdout_linf=holdout_peak))
    return dict(ok=True, fields=list(fields), relations=relations, training_frames=len(train),
                holdout_frames=len(holdout), model_kind="empirical_algebraic_invariants")


def discover_from_exports(freeze, causal_frames, fields, *, train_count, max_age_ms=5000, **options):
    """Chronologically join a FlightRecorder freeze with the latest preceding causal edit frame."""
    from bisect import bisect_right
    frames = freeze["frames"]
    if len(frames) > 4096 or len(causal_frames) > 4096 or type(train_count) is not int:
        raise ValueError("invalid telemetry window")
    if not 0 <= max_age_ms <= 3_600_000 or not 1 <= train_count < len(frames):
        raise ValueError("invalid chronological split or event age")
    times = [f["ts_ms"] for f in frames]
    if any(type(t) is not int for t in times) or times != sorted(times):
        raise ValueError("recorder frames must have monotone millisecond timestamps")
    events = sorted(causal_frames, key=lambda f: f["ts"])
    event_ms = [round(1000*f["ts"]) for f in events]
    joined = []
    for t, frame in zip(times, frames):
        pos = bisect_right(event_ms, t)-1
        row = {"recorder": frame}
        if pos >= 0 and t-event_ms[pos] <= max_age_ms:
            event = events[pos]
            row["spine"] = {"seq": event["seq"], "changed_files": len(event["files"]),
                            "age_ms": t-event_ms[pos]}
        joined.append(row)
    return discover(joined[:train_count], joined[train_count:], fields, **options)


def inspect_frames(model, frames):
    """Return the broken relations and signed normalized residuals for each input frame."""
    if len(frames) > 2048 or len(model["relations"]) > 90:
        raise ValueError("observation window or relation count exceeds model bounds")
    violations = []
    for frame_index, frame in enumerate(frames):
        for i, relation in enumerate(model["relations"]):
            terms = relation["terms"]
            if not 1 <= len(terms) <= 90 or any(len(t) not in (1, 2) for t in terms):
                raise ValueError("invalid invariant terms")
            if any(len(relation[k]) != len(terms) or not all(map(isfinite, relation[k]))
                   for k in ("weights", "centers", "scales")):
                raise ValueError("invalid invariant coefficients")
            if not all(s > 0 for s in relation["scales"]) or not 0 < relation["threshold"] <= 0.1:
                raise ValueError("invalid invariant calibration")
            residual = _deviation(_features(frame, model["fields"], terms), relation)
            if abs(residual) > relation["threshold"]:
                violations.append(dict(frame=frame_index, relation=i, residual=residual))
    return dict(ok=True, frames=len(frames), violations=violations, alert=bool(violations))
