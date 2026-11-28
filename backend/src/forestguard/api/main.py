"""FastAPI app. Serves the newest pipeline run (see ``data``), else mock ``fixtures``."""

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from forestguard import __version__

from .routes import cases, costmodel, evidence, geo, health, layers, runs, vehicles

app = FastAPI(title="ForestGuard API", version=__version__)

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
