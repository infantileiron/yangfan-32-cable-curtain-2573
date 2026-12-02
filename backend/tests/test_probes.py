"""Supplemental bench probes: planning, quota claims and report de-duplication."""
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from src.business import probes as planner
from src.business.demo import demo_rows, record
from src.constants.workflow import Stage
from src.models.base import new_id
from src.models.dataset import Dataset
from src.models.probe import ProbeShift
from src.models.run import Run
from src.services import probes as service
from src.utils.csv_data import digest


def scenario():
    """Seed rows plus pending curtains that each need a different supplemental probe."""
    rows = demo_rows()
    design = [
        ("宽跨", "仿麻", 78, 150, 3, 30, 18),
        ("重布", "细绢", 48, 255, 3, 40, 20),
        ("厚卷", "短绒", 55, 150, 8, 50, 20),
        ("低布", "细绢", 48, 80, 3, 26, 20),
    ]
    for index, (name, fabric, span, weight, fold, target, rack) in enumerate(design, 1):
        rows.append(record(
            f"LM-G{index:02}", "待调", name, fabric, span, weight, fold, None, None, target, rack,
        ))
    return rows


@pytest.fixture()
def store(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path/'test.db'}")
    from src.models.base import Base
    from src.models.account import Account
    from src.models.audit import Event
    from src.models.review import Review

    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)


@pytest.fixture()
def shift(store, monkeypatch):
    rows = scenario()
    with store.begin() as db:
        dataset = Dataset(id=new_id(), checksum=digest(rows), name="场景", rows=rows, author="分析员")
        db.add(dataset)
        db.flush()
        run = Run(
            id=new_id(), dataset_id=dataset.id, label="补测", parameter=2.0, actor="分析员",
            status=Stage.SUCCEEDED.value, result={"rows": [{"sample_id": "LM-P01", "target_drop_mm": 32}]},
        )
        db.add(run)
        db.flush()
        item = ProbeShift(id=new_id(), run_id=run.id, slots=3, claimed=0, actor="分析员")
        db.add(item)
        db.flush()
        shift_id = item.id
    monkeypatch.setattr(service, "Session", store)
    return shift_id


def test_plan_lists_claimable_probes_and_helps(shift):
    board = service.board_shift(shift)
    assert board["slots"] == 3 and board["remaining"] == 3
    assert board["candidates"], "悬空织幕应至少给出一个可领测点"
    first = board["candidates"][0]
    assert {"sample_id", "tension_n", "predicted_drop_mm", "helps"} <= set(first)
    assert all({"sample_id", "exhibit", "stop_n"} <= set(help) for help in first["helps"])


def test_recommend_prefers_distinct_curtains():
    offered = [
        {"sample_id": "A", "tension_n": 5.0, "helps": [{"sample_id": "X"}]},
        {"sample_id": "A", "tension_n": 5.5, "helps": [{"sample_id": "X"}]},
        {"sample_id": "B", "tension_n": 8.0, "helps": [{"sample_id": "Y"}]},
    ]
    chosen = planner.recommend(offered, 2)
    assert [(item["sample_id"], item["tension_n"]) for item in chosen] == [("A", 5.0), ("B", 8.0)]


def test_recommend_does_not_double_count_covered_curtains():
    offered = [
        {"sample_id": "A", "tension_n": 5.0, "helps": [{"sample_id": "X"}]},
        {"sample_id": "B", "tension_n": 8.0, "helps": [{"sample_id": "Y"}]},
    ]
    chosen = planner.recommend(offered, 1, fixed={"X"})
    assert [item["sample_id"] for item in chosen] == ["B"]


def test_claim_uses_the_quota_and_fills_distinct_curtains(shift):
    board = service.claim(shift, type("Body", (), {"count": None})(), "台架工甲")
    assert board["claimed"] == 3 and board["remaining"] == 0
    assert len(board["claimed_now"]) == 3
    helped = {help["sample_id"] for item in board["claimed_now"] for help in item["planned_helps"]}
    assert len(helped) == 3, "三个测点应各自帮助不同的织幕"


def test_claims_never_exceed_the_quota(shift):
    import threading

    outcomes = []
    barrier = threading.Barrier(6)

    def attempt(tag):
        barrier.wait()
        try:
            board = service.claim(shift, type("Body", (), {"count": None})(), tag)
            outcomes.append(("ok", board["claimed"], board["remaining"]))
        except Exception as exc:  # noqa: BLE001 - the race surfaces as HTTP errors
            outcomes.append(("rejected", getattr(exc, "status_code", None)))

    threads = [threading.Thread(target=attempt, args=(f"工{i}",)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    winners = [item for item in outcomes if item[0] == "ok"]
    assert len(winners) == 1
    assert winners[0][1] == 3 and winners[0][2] == 0
    final = service.board_shift(shift)
    assert final["claimed"] == final["slots"] == 3


def test_report_joins_training_once(shift):
    first = service.claim(shift, type("Body", (), {"count": 1})(), "台架工甲")
    probe = first["measurements"][0]
    reading = type("Body", (), {"measured_drop_mm": 40.0})()
    done = service.report(shift, probe["id"], reading, "台架工甲")
    assert done["reported"] == 1
    assert probe["sample_id"] in {item["sample_id"] for item in done["settled"]}

    retry = service.report(shift, probe["id"], reading, "台架工乙")
    assert retry["duplicate"] is True and retry["reported"] == 1
    with service.Session() as db:
        assert sum(item.status == "reported" for item in service.measurements_of(db, retry["run_id"])) == 1


def test_report_retry_with_a_different_reading_is_rejected(shift):
    from fastapi import HTTPException

    first = service.claim(shift, type("Body", (), {"count": 1})(), "台架工甲")
    probe = first["measurements"][0]
    service.report(shift, probe["id"], type("Body", (), {"measured_drop_mm": 40.0})(), "台架工甲")
    with pytest.raises(HTTPException) as caught:
        service.report(shift, probe["id"], type("Body", (), {"measured_drop_mm": 60.0})(), "台架工乙")
    assert caught.value.status_code == 409


def test_concurrent_retried_reports_count_once(shift):
    import threading

    first = service.claim(shift, type("Body", (), {"count": 1})(), "台架工甲")
    probe = first["measurements"][0]
    reading = type("Body", (), {"measured_drop_mm": 40.0})()
    barrier = threading.Barrier(6)
    duplicates = []

    def send(tag):
        barrier.wait()
        result = service.report(shift, probe["id"], reading, tag)
        duplicates.append(result["duplicate"])

    threads = [threading.Thread(target=send, args=(f"工{i}",)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert duplicates.count(False) == 1
    assert service.board_shift(shift)["reported"] == 1


def test_replanning_keeps_claimed_probes_and_refreshes_others(shift):
    """回报后重算待领测点，已领走的测点仍在看板上、照常可回报。"""
    first = service.claim(shift, type("Body", (), {"count": 2})(), "台架工甲")
    claimed = first["claimed_now"]
    done = service.report(shift, claimed[0]["id"], type("Body", (), {"measured_drop_mm": 40.0})(), "台架工甲")
    statuses = {(item["sample_id"], item["tension_n"]): item["status"] for item in done["measurements"]}
    assert statuses[(claimed[0]["sample_id"], claimed[0]["tension_n"])] == "reported"
    assert statuses[(claimed[1]["sample_id"], claimed[1]["tension_n"])] == "claimed"

    remaining_point = done["measurements"][1]
    again = service.report(
        shift, remaining_point["id"], type("Body", (), {"measured_drop_mm": 41.0})(), "台架工乙",
    )
    assert again["reported"] == 2, "已领走的测点不因他人重算而失效"
    taken = {(item["sample_id"], item["tension_n"]) for item in done["candidates"]}
    assert not any((item["sample_id"], item["tension_n"]) in taken for item in claimed), "已领测点不再出现在待领列表"

