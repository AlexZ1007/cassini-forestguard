from fastapi import APIRouter, HTTPException

from .. import fixtures
from ..schemas import CaseDetail, CaseSummary, Dashboard, Journey

router = APIRouter(tags=["cases"])


@router.get("/dashboard", response_model=Dashboard)
def dashboard(run: str | None = None) -> Dashboard:
    return fixtures.DASHBOARD


@router.get("/cases", response_model=list[CaseSummary])
def list_cases(
    severity: int | None = None, classification: str | None = None
) -> list[CaseSummary]:
    cases = fixtures.case_summaries()
    if severity is not None:
        cases = [c for c in cases if c.severity >= severity]
    if classification is not None:
        cases = [c for c in cases if c.classification == classification]
    return cases


@router.get("/cases/{case_id}", response_model=CaseDetail)
def get_case(case_id: str) -> CaseDetail:
    case = fixtures.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"case {case_id} not found")
    return case


@router.get("/cases/{case_id}/journey", response_model=Journey)
def get_journey(case_id: str) -> Journey:
    journey = fixtures.get_journey(case_id)
    if journey is None:
        raise HTTPException(status_code=404, detail=f"case {case_id} not found")
    return journey
