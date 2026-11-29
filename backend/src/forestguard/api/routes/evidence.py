import logging
import threading

from fastapi import APIRouter, HTTPException, Response

from forestguard.evidence.pack import (
    CaseNotFound,
    build_evidence_pack,
    build_report_pdf,
    pack_filename,
)

router = APIRouter(tags=["evidence"])

# Report generation (map render + PDF) is slow, so keep finished PDFs in-process.
_REPORT_CACHE: dict[str, bytes] = {}


@router.get("/cases/{case_id}/evidence.zip")
def evidence_zip(case_id: str) -> Response:
    try:
        data = build_evidence_pack(case_id)
    except CaseNotFound:
        raise HTTPException(status_code=404, detail=f"case {case_id} not found") from None
    return Response(
        content=data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{pack_filename(case_id)}"'},
    )


def warm_report_cache(top: int = 3) -> None:
    """Pre-render the most severe cases' reports in the background (the /demo shows them)."""

    def run() -> None:
        from .cases import dashboard

        try:
            cases = sorted(dashboard(None).cases, key=lambda c: c.severity, reverse=True)[:top]
            for c in cases:
                if c.id not in _REPORT_CACHE:
                    _REPORT_CACHE[c.id] = build_report_pdf(c.id)
        except Exception:  # warm-up is best effort; requests still build on demand
            logging.getLogger(__name__).exception("report warm-up failed")

    threading.Thread(target=run, name="report-warmup", daemon=True).start()


@router.get("/cases/{case_id}/report.pdf")
def report_pdf(case_id: str) -> Response:
    data = _REPORT_CACHE.get(case_id)
    if data is None:
        try:
            data = build_report_pdf(case_id)
        except CaseNotFound:
            raise HTTPException(status_code=404, detail=f"case {case_id} not found") from None
        _REPORT_CACHE[case_id] = data
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="forestguard-case-{case_id}.pdf"'},
    )
