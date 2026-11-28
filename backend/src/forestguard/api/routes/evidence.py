from fastapi import APIRouter, HTTPException, Response

from forestguard.evidence.pack import CaseNotFound, build_evidence_pack, pack_filename

router = APIRouter(tags=["evidence"])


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
