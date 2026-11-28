"""Data access for evidence packs.

This is the single place to change when the API moves from fixtures to real run data:
implement ``EvidenceSource`` over the run store and pass it to ``build_evidence_pack``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from forestguard.api import fixtures
from forestguard.api.schemas import CaseDetail, Journey, VehicleTrace


class EvidenceSource(Protocol):
    run_id: str | None
    synthetic: bool  # True while tachograph/toll data is synthetic

    def case(self, case_id: str) -> CaseDetail | None: ...

    def journey(self, case_id: str) -> Journey | None: ...

    def vehicle_trace(self, vehicle_id: str) -> VehicleTrace | None: ...

    def run_dir(self) -> Path | None:
        """Directory of the run (with ``overlays/``), or None when there is no run data."""
        ...

    def config_snapshot(self) -> dict | None:
        """The run's config snapshot, or None when no run manifest exists."""
        ...


class FixtureSource:
    """Default source: the same mock data the API routes serve today."""

    synthetic = True

    def __init__(self) -> None:
        self.run_id: str | None = fixtures.RUN_ID

    def case(self, case_id: str) -> CaseDetail | None:
        return fixtures.get_case(case_id)

    def journey(self, case_id: str) -> Journey | None:
        return fixtures.get_journey(case_id)

    def vehicle_trace(self, vehicle_id: str) -> VehicleTrace | None:
        return fixtures.get_vehicle_trace(vehicle_id)

    def run_dir(self) -> Path | None:
        return None

    def config_snapshot(self) -> dict | None:
        return None


def default_source() -> EvidenceSource:
    return FixtureSource()
