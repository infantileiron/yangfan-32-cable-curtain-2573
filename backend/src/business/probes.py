from .curve import DropCurve
from .observations import partition
from .trial import propose

ISSUABLE = "签发试调"
STEP = 0.5
MAX_PER_CURTAIN = 8
MAX_CANDIDATES = 240
MIN_TENSION_N, MAX_TENSION_N = 1.0, 25.0


def measurement_row(curtain, tension, drop):
    """A supplemental reading joins training as a synthetic historical row."""
    return {
        "sample_id": f"{curtain['sample_id']}#补测{float(tension):.1f}",
        "split": "训练",
        "exhibit": curtain["exhibit"],
        "fabric": curtain["fabric"],
        "span_cm": curtain["span_cm"],
        "cloth_g_m2": curtain["cloth_g_m2"],
        "edge_fold_cm": curtain["edge_fold_cm"],
        "trial_tension_n": float(tension),
        "measured_drop_mm": float(drop),
        "target_drop_mm": None,
        "rack_limit_n": None,
    }


def assemble(rows, measurements):
    training, holdout, pending = partition(rows)
    curtains = {row["sample_id"]: row for row in pending}
    extra = [
        measurement_row(curtains[item["sample_id"]], item["tension_n"], item["measured_drop_mm"])
        for item in measurements if item["sample_id"] in curtains
    ]
    return training + extra, holdout, pending


def candidate_tensions(row, curve, margin, tolerance):
    """Bench steps worth trying on this curtain.

    Prefer steps whose predicted sag band can reach the target band. When the curtain cannot reach
    its target at all (for example its span sits outside training coverage), try steps outside the
    modelled tension range instead, which would widen that coverage.
    """
    rack = min(MAX_TENSION_N, float(row["rack_limit_n"]))
    if rack < MIN_TENSION_N:
        return []
    count = int(round((rack - MIN_TENSION_N) / STEP)) + 1
    tensions = [round(MIN_TENSION_N + step * STEP, 1) for step in range(count)]
    estimates = curve.predict(row, tensions)
    below, above = row["target_drop_mm"] - tolerance, row["target_drop_mm"] + tolerance
    inside = [
        (tension, float(estimate))
        for tension, estimate in zip(tensions, estimates, strict=True)
        if estimate - margin <= above and estimate + margin >= below
    ]
    if inside:
        pool = inside
    else:
        pool = [
            (tension, float(estimate))
            for tension, estimate in zip(tensions, estimates, strict=True)
            if tension < curve.tension_min or tension > curve.tension_max
        ]
    if len(pool) <= MAX_PER_CURTAIN:
        return pool
    target = row["target_drop_mm"]
    ordered = sorted(pool, key=lambda item: (abs(item[1] - target), item[0]))
    spread = []
    for item in [pool[0], pool[-1], *ordered]:
        if item not in spread:
            spread.append(item)
        if len(spread) >= MAX_PER_CURTAIN:
            break
    return sorted(spread, key=lambda item: item[0])


def refit(curtain, tension, estimate, training, holdout):
    """Fold one estimated reading into training and return the updated curve plus its holdout margin.

    Returns None when the refit cannot be scored, which means this probe is not worth offering.
    """
    try:
        trial_curve = DropCurve(training + [measurement_row(curtain, tension, estimate)])
        _, margin = trial_curve.evaluate(holdout)
    except ValueError:
        return None
    return trial_curve, margin


def helped_by(curtain, tension, estimate, training, holdout, pending, baseline, tolerance):
    """Refit on the estimated reading and list undecided curtains that gain a stop tier and its tier."""
    refitted = refit(curtain, tension, estimate, training, holdout)
    if refitted is None:
        return []
    trial_curve, margin = refitted
    helped = []
    for row in pending:
        if baseline[row["sample_id"]]["decision"] == ISSUABLE:
            continue
        proposal = propose(row, trial_curve, margin, tolerance)
        if proposal["decision"] == ISSUABLE:
            helped.append({
                "sample_id": row["sample_id"], "exhibit": row["exhibit"],
                "stop_n": proposal["trial_tension_n"], "predicted_drop_mm": proposal["predicted_drop_mm"],
            })
    return helped


def _coverage(indexes, help_sets):
    covered = set()
    for index in indexes:
        covered |= help_sets[index]
    return covered


def recommend(candidates, slots, fixed=()):
    """Pick up to `slots` probes maximizing the count of distinct curtains decided.

    `fixed` curtains are already served by probes still being measured, so they count once and are
    not chased again. Greedy coverage is followed by single swaps until no swap adds a curtain.
    """
    if slots <= 0 or not candidates:
        return []
    help_sets = [frozenset(help["sample_id"] for help in item["helps"]) for item in candidates]
    base = set(fixed)
    chosen = []
    while len(chosen) < slots:
        best_key, best_index = None, None
        for index, helps in enumerate(help_sets):
            if index in chosen:
                continue
            gain = len(helps - base - _coverage(chosen, help_sets))
            if gain == 0:
                continue
            # Prefer more distinct curtains, then fewer duplicate readings, then earlier (higher-ranked).
            key = (gain, -len(helps), -index)
            if best_key is None or key > best_key:
                best_key, best_index = key, index
        if best_index is None:
            break
        chosen.append(best_index)
    improved = True
    while improved:
        improved = False
        count = len(base | _coverage(chosen, help_sets))
        for position in range(len(chosen)):
            for index in range(len(candidates)):
                if index in chosen:
                    continue
                trial = chosen[:position] + [index] + chosen[position + 1:]
                if len(base | _coverage(trial, help_sets)) > count:
                    chosen, improved = trial, True
                    break
            if improved:
                break
    return [candidates[index] for index in chosen]


def base_plan(rows, parameter, measurements):
    """Fit, holdout margin, per-curtain baseline and the curtains already decided without probes."""
    training, holdout, pending = assemble(rows, measurements)
    curve = DropCurve(training)
    metrics, margin = curve.evaluate(holdout)
    baseline = {row["sample_id"]: propose(row, curve, margin, parameter) for row in pending}
    settled = [
        {
            "sample_id": row["sample_id"], "exhibit": row["exhibit"],
            "trial_tension_n": baseline[row["sample_id"]]["trial_tension_n"],
            "predicted_drop_mm": baseline[row["sample_id"]]["predicted_drop_mm"],
        }
        for row in pending if baseline[row["sample_id"]]["decision"] == ISSUABLE
    ]
    return {
        "curve": curve, "training": training, "holdout": holdout, "pending": pending,
        "baseline": baseline, "tolerance": parameter, "margin": margin,
        "metrics": metrics, "settled": settled,
    }


def candidates_of(data):
    """Every curtain/tension probe with its expected sag and the curtains it would decide."""
    candidates = []
    for row in data["pending"]:
        if data["baseline"][row["sample_id"]]["decision"] == ISSUABLE:
            continue
        for tension, estimate in candidate_tensions(
            row, data["curve"], data["margin"], data["tolerance"]
        ):
            helped = helped_by(
                row, tension, estimate, data["training"], data["holdout"],
                data["pending"], data["baseline"], data["tolerance"],
            )
            if not helped:
                continue
            candidates.append({
                "sample_id": row["sample_id"], "exhibit": row["exhibit"], "fabric": row["fabric"],
                "span_cm": row["span_cm"], "target_drop_mm": row["target_drop_mm"],
                "rack_limit_n": row["rack_limit_n"], "tension_n": tension,
                "predicted_drop_mm": round(estimate, 3),
                "predicted_min_mm": round(estimate - data["margin"], 3),
                "predicted_max_mm": round(estimate + data["margin"], 3),
                "helps": helped,
            })
        if len(candidates) >= MAX_CANDIDATES:
            break
    return sorted(
        candidates, key=lambda item: (-len(item["helps"]), item["sample_id"], item["tension_n"])
    )[:MAX_CANDIDATES]
