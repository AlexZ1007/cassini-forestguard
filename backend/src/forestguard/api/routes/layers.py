from fastapi import APIRouter

from .. import fixtures
from ..schemas import FeatureCollection

router = APIRouter(prefix="/layers", tags=["layers"])


@router.get("/loss", response_model=FeatureCollection)
def loss_layer(bbox: str | None = None) -> FeatureCollection:
    return fixtures.LOSS_LAYER
