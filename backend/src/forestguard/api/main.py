"""FastAPI app. Serves the newest pipeline run (see ``data``), else mock ``fixtures``."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from forestguard import __version__

from .routes import cases, costmodel, evidence, geo, health, layers, runs, vehicles


@asynccontextmanager
async def _lifespan(_: FastAPI) -> AsyncIterator[None]:
    evidence.warm_report_cache()  # pre-render the /demo case reports in the background
    yield


app = FastAPI(title="ForestGuard API", version=__version__, lifespan=_lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)

api = APIRouter(prefix="/api")
for module in (health, cases, evidence, layers, vehicles, runs, costmodel, geo):
    api.include_router(module.router)
app.include_router(api)
