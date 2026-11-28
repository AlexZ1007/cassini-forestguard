from fastapi import APIRouter

from .. import fixtures
from ..data import load_run
from ..schemas import FeatureCollection

router = APIRouter(prefix="/layers", tags=["layers"])


@router.get("/loss", response_model=FeatureCollection)
def loss_layer(bbox: str | None = None) -> FeatureCollection:
    data = load_run()
    return data.loss_layer() if data else fixtures.LOSS_LAYER
