"""Feature selection from a dataset ``schema.json`` and the frame builder shared by train/inference.

The feature list is derived from the schema (role ``F``) minus the exclusions below, and is stored
with the model; nothing else is hard-coded.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

# role F columns that must never be features
BLOCKED = {
    "os_key",
    "group_os",  # split group, does not generalize
    "vmt_lei_m3",  # price, not a cost driver
    "agg_valid_cell_coverage",  # quality columns: used for flags only
    "agg_nodata_fraction",
    "agg_edge_cell_fraction",
    "volume_basis",  # how the volume was derived; unknown for a new area
}
TARGETS = {
    "exploitation": "exploit_cost_ron_m3",
    "transport": "transport_cost_ron_m3",
}
STRING_TYPES = ("string", "large_string", "utf8", "large_utf8")


@dataclass(frozen=True)
class FeatureSet:
    numeric: tuple[str, ...]
    categorical: tuple[str, ...]

    @property
    def all(self) -> list[str]:
        return [*self.numeric, *self.categorical]

    def to_dict(self) -> dict:
        return {"numeric": list(self.numeric), "categorical": list(self.categorical)}

    @classmethod
    def from_dict(cls, d: dict) -> FeatureSet:
        return cls(tuple(d["numeric"]), tuple(d["categorical"]))


def load_schema(dataset_dir: Path) -> list[dict]:
    return json.loads((dataset_dir / "schema.json").read_text(encoding="utf-8"))


def select_features(schema: list[dict], task: str, columns: list[str] | None = None) -> FeatureSet:
    """Role-F columns minus blocked ones; string columns are categorical, the rest numeric.

    ``columns`` (the columns actually present in the training table) further restricts the set.
    """
    other = TARGETS["transport" if task == "exploitation" else "exploitation"]
    num: list[str] = []
    cat: list[str] = []
    for c in schema:
        name = c["name"]
        if c.get("role") != "F" or name in BLOCKED or name.startswith(other):
            continue
        if columns is not None and name not in columns:
            continue
        (cat if c["type"] in STRING_TYPES else num).append(name)
    return FeatureSet(tuple(num), tuple(cat))


def build_frame(rows: pd.DataFrame | list[dict], fs: FeatureSet) -> pd.DataFrame:
    """Feature frame in the stored column order. Missing -> NaN (never zero-filled)."""
    df = rows if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
    out = pd.DataFrame(index=range(len(df)))
    for c in fs.numeric:
        s = df[c] if c in df else pd.Series([np.nan] * len(df))
        out[c] = pd.to_numeric(s, errors="coerce").astype("float64").to_numpy()
    for c in fs.categorical:
        s = df[c] if c in df else pd.Series([None] * len(df))
        vals = [np.nan if (v is None or (isinstance(v, float) and v != v)) else str(v) for v in s]
        out[c] = pd.Series(vals, dtype="object")
    return out
