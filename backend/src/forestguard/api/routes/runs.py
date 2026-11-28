"""Pipeline runs [B3]: ``POST /api/runs`` starts the pipeline in a background task.

Each run writes to ``<data_dir>/runs/<run_id>``.  Stages 2-4 are one shared lookup, so they
finish together.  Stage 1 detects loss between the Sentinel-2 snapshots ``before`` / ``after``
(labels like ``2026_05_MAI`` or dates, see ``pipeline.s1_loss``).  ``aoi="simulated"`` runs on
simulated inputs instead, written inside the run folder (``sim_data/``) so they never
overwrite the curated data.  Run status is kept in memory.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, HTTPException

from ...pipeline.runner import run_stage, write_params
from ...pipeline.simulated import simulate
from ..data import data_dir, runs_dir
from ..schemas import RunRequest, RunStatus, StageStatus

router = APIRouter(prefix="/runs", tags=["runs"])

STAGE_NAMES = ["Detect loss", "Permit check", "Find vehicles", "Map stops", "Journey + cases"]
SIMULATED_AOI = "simulated"

_RUNS: dict[str, RunStatus] = {}


def _set(run: RunStatus, stages: list[int], status: str, error: str | None = None) -> None:
    for s in run.stages:
        if s.stage in stages:
            s.status = status  # type: ignore[assignment]
            s.error = error


def _execute(run: RunStatus, wanted: set[int]) -> None:
    run_dir = runs_dir() / run.id
    run_dir.mkdir(parents=True, exist_ok=True)
    write_params(run_dir, run.aoi, run.before, run.after)
    curated_root: Path = data_dir()
    steps: list[tuple[list[int], object]] = []
    if 1 in wanted:
        if run.aoi == SIMULATED_AOI:
            curated_root = run_dir / "sim_data"
            steps.append(([1], lambda: simulate(curated_root, run_dir)))
        else:
            steps.append(([1], lambda: run_stage(1, run_dir, curated_root)))
    elif run.aoi == SIMULATED_AOI:
        curated_root = run_dir / "sim_data"
    lookup = sorted(wanted & {2, 3, 4})
    if lookup:
        steps.append((lookup, lambda: run_stage(2, run_dir, curated_root)))
    if 5 in wanted:
        steps.append(([5], lambda: run_stage(5, run_dir, curated_root)))

    run.status = "running"
    for stages, fn in steps:
        _set(run, stages, "running")
        try:
            fn()  # type: ignore[operator]
        except Exception as e:  # noqa: BLE001 - reported in the run status
            _set(run, stages, "failed", f"{type(e).__name__}: {e}")
            run.status = "failed"
            return
        _set(run, stages, "done")
    run.status = "done"


@router.post("", response_model=RunStatus, status_code=201)
def create_run(req: RunRequest, background: BackgroundTasks) -> RunStatus:
    wanted = set(req.stages) if req.stages else set(range(1, 6))
    if not wanted <= set(range(1, 6)):
        raise HTTPException(status_code=422, detail="stages must be within 1..5")
    run = RunStatus(
        id=datetime.now(UTC).strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6],
        aoi=req.aoi,
        before=req.before,
        after=req.after,
        status="queued",
        created_at=datetime.now(UTC),
        stages=[
            StageStatus(stage=i, name=n, status="pending")
            for i, n in enumerate(STAGE_NAMES, start=1)
        ],
    )
    _RUNS[run.id] = run
    background.add_task(_execute, run, wanted)
    return run.model_copy(deep=True)


@router.get("", response_model=list[RunStatus])
def list_runs() -> list[RunStatus]:
    return list(_RUNS.values())


@router.get("/{run_id}", response_model=RunStatus)
def get_run(run_id: str) -> RunStatus:
    if run_id not in _RUNS:
        raise HTTPException(status_code=404, detail=f"run {run_id} not found")
    return _RUNS[run_id]
