"""Data access for evidence packs.

``default_source`` matches what the API routes serve: the active pipeline run when there is
one (``RunSource``), else the mock data (``FixtureSource``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from forestguard.api import fixtures
from forestguard.api.data import RunData, find_run_dir, load_run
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


class RunSource:
    """A pipeline run folder, read through the same ``RunData`` the API routes use."""

    synthetic = True  # tachograph/toll data is still simulated

    def __init__(self, data: RunData, run_dir: Path) -> None:
        self._data = data
        self._dir = run_dir
        self.run_id: str | None = data.run_id

    def case(self, case_id: str) -> CaseDetail | None:
        return self._data.get_case(case_id)

    def journey(self, case_id: str) -> Journey | None:
        return self._data.get_journey(case_id)

    def vehicle_trace(self, vehicle_id: str) -> VehicleTrace | None:
        return self._data.vehicle_trace(vehicle_id)

    def run_dir(self) -> Path | None:
        return self._dir

    def config_snapshot(self) -> dict | None:
        return None  # run manifest (N2) is not written yet


def default_source() -> EvidenceSource:
    run_dir = find_run_dir()
    data = load_run() if run_dir else None
    if data is None or run_dir is None:
        return FixtureSource()
    return RunSource(data, run_dir)
