"""Dashboard and case endpoints [B4, B5]: the active run's stage 5 output, else mock data."""

from fastapi import APIRouter, HTTPException

from .. import fixtures
from ..data import load_run
from ..schemas import CaseDetail, CaseSummary, Dashboard, Journey

router = APIRouter(tags=["cases"])


@router.get("/dashboard", response_model=Dashboard)
def dashboard(run: str | None = None) -> Dashboard:
    data = load_run(run)
    if data is None:
        if run:
            raise HTTPException(status_code=404, detail=f"run {run} has no results")
        return fixtures.DASHBOARD
    return data.dashboard()


@router.get("/cases", response_model=list[CaseSummary])
def list_cases(severity: int | None = None, classification: str | None = None) -> list[CaseSummary]:
    data = load_run()
    cases = data.case_summaries() if data else fixtures.case_summaries()
    if severity is not None:
        cases = [c for c in cases if c.severity >= severity]
    if classification is not None:
        cases = [c for c in cases if c.classification == classification]
    return cases


@router.get("/cases/{case_id}", response_model=CaseDetail)
def get_case(case_id: str) -> CaseDetail:
    data = load_run()
    case = data.get_case(case_id) if data else fixtures.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"case {case_id} not found")
    return case


@router.get("/cases/{case_id}/journey", response_model=Journey)
def get_journey(case_id: str) -> Journey:
    data = load_run()
    journey = data.get_journey(case_id) if data else fixtures.get_journey(case_id)
    if journey is None:
        raise HTTPException(status_code=404, detail=f"case {case_id} not found")
    return journey
