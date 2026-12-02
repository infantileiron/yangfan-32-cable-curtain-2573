from fastapi import APIRouter, Depends

from src.routes.dependencies import analyst, bench, current_account
from src.schemas.requests import ProbeClaim, ProbeReport, ProbeShiftRequest
from src.services import probes

router = APIRouter(prefix="/probe-shifts", dependencies=[Depends(current_account)])


@router.post("/runs/{run_id}", status_code=201, summary="规划本班补测名额")
def open_shift(run_id: str, body: ProbeShiftRequest, account=Depends(analyst)):
    return probes.plan_shift(run_id, body, account.email)


@router.get("/{shift_id}", summary="读取可领测点及预计定档织幕")
def read_board(shift_id: str):
    return probes.board_shift(shift_id)


@router.post("/{shift_id}/claims", summary="领取补测测点")
def take(shift_id: str, body: ProbeClaim | None = None, account=Depends(bench)):
    return probes.claim(shift_id, body or ProbeClaim(), account.email)


@router.post("/{shift_id}/measurements/{probe_id}", summary="回报测点实测垂量")
def record(shift_id: str, probe_id: str, body: ProbeReport, account=Depends(bench)):
    return probes.report(shift_id, probe_id, body, account.email)
