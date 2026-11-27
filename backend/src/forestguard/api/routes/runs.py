"""In-memory runs. Status is simulated: each stage finishes STAGE_SECONDS after the previous."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from fastapi import APIRouter, HTTPException

from ..schemas import RunRequest, RunStatus, StageStatus

router = APIRouter(prefix="/runs", tags=["runs"])

STAGE_NAMES = ["Detect loss", "Permit check", "Find vehicles", "Map stops", "Journey + cases"]
STAGE_SECONDS = 1.0

_RUNS: dict[str, tuple[RunRequest, datetime]] = {}


def _status(run_id: str, req: RunRequest, created: datetime) -> RunStatus:
    elapsed = (datetime.now(UTC) - created).total_seconds()
    wanted = set(req.stages) if req.stages else set(range(1, 6))
    stages = []
    for i, name in enumerate(STAGE_NAMES, start=1):
        if i not in wanted:
            status = "pending"
        elif elapsed >= i * STAGE_SECONDS:
            status = "done"
        elif elapsed >= (i - 1) * STAGE_SECONDS:
            status = "running"
        else:
            status = "pending"
        stages.append(StageStatus(stage=i, name=name, status=status))
    active = [s.status for s in stages if s.stage in wanted]
    if all(s == "done" for s in active):
        overall = "done"
    elif all(s == "pending" for s in active):
        overall = "queued"
    else:
        overall = "running"
    return RunStatus(
        id=run_id,
        aoi=req.aoi,
        before=req.before,
        after=req.after,
        status=overall,
        created_at=created,
        stages=stages,
    )


@router.post("", response_model=RunStatus, status_code=201)
def create_run(req: RunRequest) -> RunStatus:
    run_id = uuid.uuid4().hex[:8]
    created = datetime.now(UTC)
    _RUNS[run_id] = (req, created)
    return _status(run_id, req, created)


@router.get("", response_model=list[RunStatus])
def list_runs() -> list[RunStatus]:
    return [_status(rid, req, created) for rid, (req, created) in _RUNS.items()]


@router.get("/{run_id}", response_model=RunStatus)
def get_run(run_id: str) -> RunStatus:
    if run_id not in _RUNS:
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")
    req, created = _RUNS[run_id]
    return _status(run_id, req, created)
