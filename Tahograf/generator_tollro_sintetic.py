#!/usr/bin/env python3
"""Adauga date TollRo-like sintetice peste un set de telemetrie fictiv.

Nu este un export oficial, o integrare cu TollRo sau un calculator de tarife
oficiale. Rezultatele nu pot fi utilizate pentru plata taxelor, declaratii,
verificari sau orice evidenta legala.
"""

from __future__ import annotations

import argparse
import csv
import random
from pathlib import Path
from typing import Any


REQUIRED_COLUMNS = {
    "timestamp_utc",
    "vehicle_id",
    "registration_number",
    "activity",
    "odometer_km",
}


def as_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


def make_profiles(rows: list[dict[str, str]], seed: int, base_rate: float) -> dict[str, dict[str, Any]]:
    """Creeaza atribute consistente pentru fiecare camion fictiv."""
    rng = random.Random(seed)
    profiles: dict[str, dict[str, Any]] = {}
    for row in rows:
        vehicle_id = row["vehicle_id"]
        if vehicle_id in profiles:
            continue
        mtma = rng.choice((7_500, 12_000, 18_000, 40_000))
        euro_class = rng.choice(("EURO_5", "EURO_6"))
        axles = 2 if mtma <= 12_000 else rng.choice((3, 4, 5))
        mtma_factor = 1.00 if mtma <= 12_000 else 1.18 if mtma <= 18_000 else 1.35
        euro_factor = 1.12 if euro_class == "EURO_5" else 1.00
        unit_rate = round(base_rate * mtma_factor * euro_factor, 4)
        profiles[vehicle_id] = {
            "tollro_vehicle_profile_id": f"SIM-TOLLRO-VEH-{len(profiles) + 1:03d}",
            "tollro_account_id": f"SIM-TOLLRO-ACCOUNT-{len(profiles) + 1:03d}",
            "tollro_mtma_kg": mtma,
            "tollro_euro_class": euro_class,
            "tollro_axles": axles,
            "tollro_unit_rate_ron_per_km": unit_rate,
            "tollro_initial_credit_ron": round(rng.uniform(800, 1_200), 2),
        }
    return profiles


def enrich(
    source_rows: list[dict[str, str]], seed: int, base_rate: float
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Returneaza randurile imbogatite si numai taxarile simulate."""
    profiles = make_profiles(source_rows, seed, base_rate)
    states: dict[str, dict[str, float | None]] = {}
    enriched: list[dict[str, str]] = []
    charges: list[dict[str, str]] = []
    charge_sequence = 0

    for row in source_rows:
        vehicle_id = row["vehicle_id"]
        profile = profiles[vehicle_id]
        state = states.setdefault(
            vehicle_id,
            {
                "previous_odometer": None,
                "unbilled_distance": 0.0,
                "balance": float(profile["tollro_initial_credit_ron"]),
            },
        )

        odometer = as_float(row.get("odometer_km"))
        previous_odometer = state["previous_odometer"]
        distance_observed = 0.0
        if odometer is not None and previous_odometer is not None:
            distance_observed = max(0.0, odometer - float(previous_odometer))
        if odometer is not None:
            state["previous_odometer"] = odometer

        is_driving = row.get("activity") == "DRIVING"
        if is_driving:
            state["unbilled_distance"] = float(state["unbilled_distance"]) + distance_observed
            billed_km = int(float(state["unbilled_distance"]))
            state["unbilled_distance"] = float(state["unbilled_distance"]) - billed_km
        else:
            billed_km = 0

        balance_before = float(state["balance"])
        amount = round(billed_km * float(profile["tollro_unit_rate_ron_per_km"]), 2)
        event_id = ""
        event_type = "DISTANCE_OBSERVATION" if is_driving else "NO_TOLL_EVENT"
        status = "SIMULATED_NO_CHARGE"
        balance_after = balance_before

        if billed_km:
            charge_sequence += 1
            event_id = f"SIM-TOLLRO-CHARGE-{charge_sequence:06d}"
            event_type = "SIMULATED_DISTANCE_CHARGE"
            if amount <= balance_before:
                balance_after = round(balance_before - amount, 2)
                status = "SIMULATED_POSTED"
            else:
                amount = 0.0
                status = "SIMULATED_INSUFFICIENT_CREDIT"
            state["balance"] = balance_after

        extra = {
            "tollro_data_source": "synthetic_model_not_official",
            "tollro_domain": "SETRE_RO_SIMULATED",
            "tollro_vehicle_profile_id": str(profile["tollro_vehicle_profile_id"]),
            "tollro_account_id": str(profile["tollro_account_id"]),
            "tollro_mtma_kg": str(profile["tollro_mtma_kg"]),
            "tollro_euro_class": str(profile["tollro_euro_class"]),
            "tollro_axles": str(profile["tollro_axles"]),
            "tollro_unit_rate_ron_per_km": f"{float(profile['tollro_unit_rate_ron_per_km']):.4f}",
            "tollro_distance_observed_km": f"{distance_observed:.3f}",
            "tollro_billed_km": str(billed_km),
            "tollro_event_type": event_type,
            "tollro_event_id": event_id,
            "tollro_amount_ron": f"{amount:.2f}",
            "tollro_balance_before_ron": f"{balance_before:.2f}",
            "tollro_balance_after_ron": f"{balance_after:.2f}",
            "tollro_status": status,
        }
        enriched_row = row | extra
        enriched.append(enriched_row)

        if billed_km:
            charges.append(
                {
                    "timestamp_utc": row["timestamp_utc"],
                    "tollro_event_id": event_id,
                    "vehicle_id": vehicle_id,
                    "registration_number": row["registration_number"],
                    "tollro_mtma_kg": extra["tollro_mtma_kg"],
                    "tollro_euro_class": extra["tollro_euro_class"],
                    "tollro_domain": extra["tollro_domain"],
                    "tollro_billed_km": extra["tollro_billed_km"],
                    "tollro_unit_rate_ron_per_km": extra["tollro_unit_rate_ron_per_km"],
                    "tollro_amount_ron": extra["tollro_amount_ron"],
                    "tollro_status": extra["tollro_status"],
                    "tollro_data_source": extra["tollro_data_source"],
                }
            )

    return enriched, charges


def write_csv(rows: list[dict[str, str]], destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    columns = sorted({column for row in rows for column in row})
    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Genereaza date TollRo-like sintetice dintr-un CSV de telemetrie fictiva."
    )
    parser.add_argument("--input", type=Path, required=True, help="CSV-ul de telemetrie sintetica.")
    parser.add_argument("--output", type=Path, required=True, help="CSV-ul imbogatit.")
    parser.add_argument(
        "--charges-output",
        type=Path,
        required=True,
        help="CSV separat numai cu taxarile simulate.",
    )
    parser.add_argument(
        "--base-rate",
        type=float,
        default=0.42,
        help="Tarif demonstrativ RON/km; nu este tarif oficial TollRo.",
    )
    parser.add_argument("--seed", type=int, default=42)
    options = parser.parse_args()

    if options.base_rate < 0:
        parser.error("--base-rate trebuie sa fie pozitiv.")
    if not options.input.is_file():
        parser.error(f"Fisierul de intrare nu exista: {options.input}")

    with options.input.open("r", encoding="utf-8", newline="") as handle:
        source_rows = list(csv.DictReader(handle))
    if not source_rows:
        parser.error("Fisierul de intrare nu contine randuri.")
    missing = REQUIRED_COLUMNS.difference(source_rows[0])
    if missing:
        parser.error("Lipsesc coloanele: " + ", ".join(sorted(missing)))

    enriched, charges = enrich(source_rows, options.seed, options.base_rate)
    write_csv(enriched, options.output)
    write_csv(charges, options.charges_output)
    print(f"Au fost scrise {len(enriched)} randuri imbogatite in: {options.output}")
    print(f"Au fost scrise {len(charges)} taxari simulate in: {options.charges_output}")


if __name__ == "__main__":
    main()
