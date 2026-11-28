from fastapi import APIRouter, HTTPException

from .. import fixtures
from ..data import load_run
from ..schemas import VehicleTrace

router = APIRouter(prefix="/vehicles", tags=["vehicles"])


@router.get("/{vehicle_id}/trace", response_model=VehicleTrace)
def vehicle_trace(vehicle_id: str) -> VehicleTrace:
    data = load_run()
    trace = data.vehicle_trace(vehicle_id) if data else fixtures.get_vehicle_trace(vehicle_id)
    if trace is None:
        raise HTTPException(status_code=404, detail=f"vehicle {vehicle_id} not found")
    return trace
