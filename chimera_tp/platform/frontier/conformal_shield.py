"""Adaptive conformal prediction with prequential updates for scalars and finite labels."""

from bisect import bisect_left, insort
from collections import deque
from math import ceil, isfinite


class AdaptiveConformal:
    def __init__(self, *, alpha=0.05, gamma=0.02, window=256, calibration=()):
        if not 0 < alpha < 1 or not 0 < gamma <= 1 or type(window) is not int or not 2 <= window <= 8192:
            raise ValueError("invalid ACI parameters")
        self.target = self.level = float(alpha)
        self.gamma, self.window = float(gamma), window
        self.scores, self.sorted = deque(), []
        self.misses = self.steps = 0
        for s in calibration:
            self._insert(s)

    def _insert(self, s):
        if not isfinite(s) or s < 0:
            raise ValueError("scores must be finite and nonnegative")
        if len(self.scores) == self.window:
            self.sorted.pop(bisect_left(self.sorted, self.scores.popleft()))
        self.scores.append(s)
        insort(self.sorted, s)

    def cutoff(self):
        n = len(self.sorted)
        k = ceil((n + 1) * (1 - self.level))
        if self.level <= 0 or k > n:
            return float("inf")
        if self.level >= 1 or k <= 0:
            return -1.0
        return self.sorted[k - 1]

    def update(self, observed_score):
        if not isfinite(observed_score) or observed_score < 0:
            raise ValueError("invalid observed score")
        missed = observed_score > self.cutoff()
        self._insert(observed_score)
        self.level += self.gamma * (self.target - int(missed))
        self.steps += 1
        self.misses += int(missed)
        return missed

    def interval(self, prediction):
        if not isfinite(prediction):
            raise ValueError("prediction must be finite")
        q = self.cutoff()
        if q < 0:
            return dict(kind="empty")
        if not isfinite(q):
            return dict(kind="all")
        return dict(kind="interval", lower=prediction - q, upper=prediction + q)

    def labels(self, probabilities):
        if (
            not 1 <= len(probabilities) <= 256
            or not all(isfinite(v) and 0 <= v <= 1 for v in probabilities)
            or abs(sum(probabilities) - 1) > 1e-9
        ):
            raise ValueError("invalid categorical distribution")
        q = self.cutoff()
        allowed = [i for i, v in enumerate(probabilities) if 1 - v <= q]
        return dict(labels=allowed, escalate=len(allowed) != 1)

    def report(self):
        return dict(
            steps=self.steps,
            misses=self.misses,
            target_coverage=1 - self.target,
            coverage=1 - self.misses / self.steps if self.steps else None,
            final_level=self.level,
            telescoping_error=(self.target - self.level) / self.gamma,
            bounded_score_count=len(self.sorted),
        )


def evaluate(stream, *, calibration=(), mode="scalar", min_accept_probability=None, **options):
    if len(stream) > 65536 or mode not in {"scalar", "labels", "thermal", "quota"}:
        raise ValueError("invalid conformal stream")
    if min_accept_probability is not None and (mode != "labels" or not 0 <= min_accept_probability <= 1):
        raise ValueError("a confidence floor in [0, 1] applies only to label prediction")
    state = AdaptiveConformal(calibration=calibration, **options)
    escalations = accepted_errors = full = final_misses = 0
    last = None
    for prediction, observed in stream:
        if mode == "labels":
            last = state.labels(prediction)
            if type(observed) is not int or not 0 <= observed < len(prediction):
                raise ValueError("unknown label")
            if (
                min_accept_probability is not None
                and len(last["labels"]) == 1
                and len(prediction) > 1
                and prediction[last["labels"][0]] < min_accept_probability
            ):
                # Conservatively enlarge a low-confidence singleton before observing its label.
                (first,) = last["labels"]
                alternate = max((i for i in range(len(prediction)) if i != first), key=prediction.__getitem__)
                last = dict(labels=sorted([first, alternate]), escalate=True)
            final_misses += observed not in last["labels"]
            escalations += last["escalate"]
            accepted_errors += not last["escalate"] and observed not in last["labels"]
            score = 1 - prediction[observed]
        else:
            last = state.interval(prediction)
            full += last["kind"] == "all"
            score = abs(observed - prediction)
        state.update(score)
    return dict(
        ok=True,
        **state.report(),
        mode=mode,
        last=last,
        escalations=escalations,
        accepted_errors=accepted_errors,
        accepted_error_rate=(
            accepted_errors / (state.steps - escalations)
            if mode == "labels" and state.steps > escalations
            else None
        ),
        decision_set_coverage=1 - final_misses / state.steps if mode == "labels" and state.steps else None,
        unbounded_intervals=full,
        auto_activated=False,
    )
