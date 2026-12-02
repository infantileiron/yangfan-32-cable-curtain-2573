from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from src.business import probes
from src.config.settings import Session
from src.constants.workflow import Stage
from src.models.base import utcnow
from src.models.dataset import Dataset
from src.models.probe import ProbeMeasurement, ProbeShift
from src.services import runs
from src.services.audit import record

MIN_SLOTS, MAX_SLOTS = 1, 10
CLAIMED, REPORTED = "claimed", "reported"


def shift_of(db, run_id):
    return db.scalar(select(ProbeShift).where(ProbeShift.run_id == run_id))


def require_shift(db, shift_id):
    shift = db.get(ProbeShift, shift_id)
    if shift is None:
        raise HTTPException(404, "补测班次不存在。")
    return shift


def lock_shift(db, shift_id):
    """Serialize claims and reports on the shift row; its counter is the shift quota."""
    shift = db.scalar(select(ProbeShift).where(ProbeShift.id == shift_id).with_for_update())
    if shift is None:
        raise HTTPException(404, "补测班次不存在。")
    return shift


def measurements_of(db, run_id):
    return list(db.scalars(
        select(ProbeMeasurement)
        .where(ProbeMeasurement.run_id == run_id)
        .order_by(ProbeMeasurement.claimed_at, ProbeMeasurement.id)
    ))


def settled_of(db, run_id):
    """Reported readings folded into training; each claimed probe contributes at most once."""
    return [
        {"sample_id": item.sample_id, "tension_n": item.tension_n, "measured_drop_mm": item.measured_drop_mm}
        for item in measurements_of(db, run_id) if item.status == REPORTED
    ]


def require_measurement(db, shift_id, probe_id):
    item = db.get(ProbeMeasurement, probe_id)
    if item is None or item.shift_id != shift_id:
        raise HTTPException(404, "补测测点不存在。")
    return item


def recompute(db, shift):
    """Rebuild the board from the run input plus reported readings only."""
    run = runs.require(db, shift.run_id)
    if run.status != Stage.SUCCEEDED.value or run.result is None:
        raise HTTPException(409, "计算完成后才能规划补测。")
    dataset = db.get(Dataset, run.dataset_id)
    if dataset is None:
        raise HTTPException(409, "计算输入数据已不可用。")
    measurements = settled_of(db, shift.run_id)
    data = probes.base_plan(dataset.rows, run.parameter, measurements)
    data["candidates"] = probes.candidates_of(data)
    data["reported"] = len(measurements)
    return data


def available_of(data, items):
    """Candidates not already claimed or measured in this shift."""
    taken = {(item.sample_id, item.tension_n) for item in items}
    return [item for item in data["candidates"] if (item["sample_id"], item["tension_n"]) not in taken]


def held_coverage(items):
    """Curtains already served by probes waiting to be measured, counted once."""
    return {help["sample_id"] for item in items if item.status == CLAIMED for help in item.planned_helps or []}


def board(db, shift):
    """Claimable probes and the curtains each is expected to help decide."""
    data = recompute(db, shift)
    items = measurements_of(db, shift.run_id)
    remaining = max(0, shift.slots - shift.claimed)
    available = available_of(data, items)
    return {
        "shift_id": shift.id,
        "run_id": shift.run_id,
        "slots": shift.slots,
        "claimed": shift.claimed,
        "remaining": remaining,
        "reported": data["reported"],
        "tolerance_mm": data["tolerance"],
        "margin_mm": round(data["margin"], 3),
        "candidates": available,
        "recommended": probes.recommend(available, remaining, held_coverage(items)),
        "settled": data["settled"],
        "measurements": [measurement_view(item) for item in items],
    }


def measurement_view(item):
    return {
        "id": item.id,
        "sample_id": item.sample_id,
        "tension_n": item.tension_n,
        "status": item.status,
        "planned_helps": item.planned_helps or [],
        "claimed_by": item.claimed_by,
        "claimed_at": item.claimed_at,
        "measured_drop_mm": item.measured_drop_mm,
        "reported_by": item.reported_by,
    }


def board_shift(shift_id):
    with Session() as db:
        return board(db, require_shift(db, shift_id))


def plan_shift(run_id, body, actor):
    with Session.begin() as db:
        run = runs.require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算完成后才能规划补测。")
        if shift_of(db, run_id) is not None:
            raise HTTPException(409, "此计算单已安排补测班次。")
        if not MIN_SLOTS <= body.slots <= MAX_SLOTS:
            raise HTTPException(422, f"本班补测名额应为 {MIN_SLOTS}–{MAX_SLOTS} 档。")
        shift = ProbeShift(run_id=run_id, slots=body.slots, claimed=0, actor=actor)
        db.add(shift)
        db.flush()
        record(db, actor, "probe_shift_planned", shift.id)
    return board_shift(shift.id)


def reserve(db, shift, count):
    """Atomically take `count` quota slots; a failed guard means someone else just took them."""
    change = db.execute(
        update(ProbeShift)
        .where(ProbeShift.id == shift.id, ProbeShift.claimed + count <= ProbeShift.slots)
        .values(claimed=ProbeShift.claimed + count, updated_at=utcnow())
    )
    if change.rowcount == 0:
        raise HTTPException(409, "本班补测名额不足，请重新读取待领测点。")
    db.refresh(shift)


def claim(shift_id, body, actor):
    """Take the recommended group (or a bounded count of points) from the shift quota."""
    with Session.begin() as db:
        shift = lock_shift(db, shift_id)
        remaining = shift.slots - shift.claimed
        if remaining <= 0:
            raise HTTPException(409, "本班补测名额已领满。")
        data = recompute(db, shift)
        items = measurements_of(db, shift.run_id)
        available = available_of(data, items)
        wanted = remaining if body.count is None else min(remaining, body.count)
        targets = probes.recommend(available, wanted, held_coverage(items))
        if not targets:
            raise HTTPException(409, "按当前预测没有还能定档的测点可领。")
        reserve(db, shift, len(targets))
        claimed_now = []
        for target in targets:
            item = ProbeMeasurement(
                shift_id=shift.id, run_id=shift.run_id, sample_id=target["sample_id"],
                tension_n=target["tension_n"], planned_helps=target["helps"], claimed_by=actor,
            )
            try:
                with db.begin_nested():
                    db.add(item)
                    db.flush()
            except IntegrityError as exc:
                raise HTTPException(409, "该测点已被其他台架工领走，请重新读取待领测点。") from exc
            claimed_now.append({
                "id": item.id, "sample_id": item.sample_id, "tension_n": item.tension_n,
                "predicted_drop_mm": target["predicted_drop_mm"], "planned_helps": target["helps"],
            })
        record(db, actor, "probe_claimed", shift.id)
        shift_id = shift.id
    return {**board_shift(shift_id), "claimed_now": claimed_now}


def report(shift_id, probe_id, body, actor):
    """Store one reading; retries of the same probe keep the first reading and never duplicate it.

    The guarded status flip is atomic, so exactly one write counts even when retries race.
    """
    with Session.begin() as db:
        change = db.execute(
            update(ProbeMeasurement)
            .where(
                ProbeMeasurement.id == probe_id,
                ProbeMeasurement.shift_id == shift_id,
                ProbeMeasurement.status == CLAIMED,
            )
            .values(
                measured_drop_mm=body.measured_drop_mm, status=REPORTED,
                reported_by=actor, reported_at=utcnow(), updated_at=utcnow(),
            )
        )
        duplicate = change.rowcount == 0
        if duplicate:
            item = require_measurement(db, shift_id, probe_id)
            if item.measured_drop_mm != body.measured_drop_mm:
                raise HTTPException(409, "该测点已回报实测，重试请沿用首次读数。")
        else:
            record(db, actor, "probe_reported", probe_id)
    with Session() as db:
        return {
            **board(db, require_shift(db, shift_id)),
            "measurement": measurement_view(require_measurement(db, shift_id, probe_id)),
            "duplicate": duplicate,
        }
