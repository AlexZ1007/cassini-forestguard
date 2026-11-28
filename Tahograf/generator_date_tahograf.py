#!/usr/bin/env python3
"""Genereaza date sintetice, plauzibile, pentru testarea unui flux telematic.

Acest program NU implementeaza un format oficial de tahograf si nu trebuie
folosit pentru evidenta legala, inspectii sau modificarea datelor reale.
Iesirea este conceputa doar ca date fictive pentru dezvoltare, demo si teste.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator


@dataclass(frozen=True)
class Segment:
    activity: str
    minutes: int
    label: str


# O zi fictiva, deliberat conservatoare: 6 h 55 min la volan si o pauza de
# 45 min dupa mai putin de 4 h 30 min de condus.
SCHEDULE = (
    Segment("WORK", 20, "inspectie_pre_cursa"),
    Segment("DRIVING", 125, "cursa_1"),
    Segment("BREAK", 25, "pauza_scurta"),
    Segment("DRIVING", 130, "cursa_2"),
    Segment("BREAK", 45, "pauza_reglementara"),
    Segment("DRIVING", 100, "cursa_3"),
    Segment("WORK", 35, "incarcare_descarcare"),
    Segment("DRIVING", 60, "cursa_4"),
    Segment("WORK", 15, "inchidere_zi"),
)

# Coordonate aproximative pentru o ruta de demonstratie Bucuresti - Timisoara.
ROUTE = (
    (44.4268, 26.1025),
    (44.8565, 24.8692),
    (45.1000, 24.3700),
    (45.7900, 24.1500),
    (45.8800, 22.9000),
    (45.6900, 21.9000),
    (45.7489, 21.2087),
)

ROMANIAN_COUNTY_CODES = (
    "AB", "AG", "AR", "B", "BC", "BH", "BN", "BR", "BT", "BV", "BZ",
    "CJ", "CL", "CS", "CT", "CV", "DB", "DJ", "GJ", "GL", "GR", "HD",
    "HR", "IF", "IL", "IS", "MH", "MM", "MS", "NT", "OT", "PH", "SB",
    "SJ", "SM", "SV", "TL", "TM", "TR", "VL", "VN", "VS",
)
PLATE_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"


def parse_start(value: str) -> datetime:
    """Citeste un moment ISO 8601 si il normalizeaza la UTC."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        # Pentru un exemplu usor de folosit, un timp fara fus este UTC.
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(second=0, microsecond=0)


def total_driving_minutes(schedule: tuple[Segment, ...]) -> int:
    return sum(part.minutes for part in schedule if part.activity == "DRIVING")


def interpolate_route(progress: float) -> tuple[float, float, float]:
    """Returneaza latitudine, longitudine si directie aproximativa."""
    progress = min(1.0, max(0.0, progress))
    scaled = progress * (len(ROUTE) - 1)
    index = min(int(scaled), len(ROUTE) - 2)
    local = scaled - index
    lat_a, lon_a = ROUTE[index]
    lat_b, lon_b = ROUTE[index + 1]
    lat = lat_a + (lat_b - lat_a) * local
    lon = lon_a + (lon_b - lon_a) * local
    heading = (math.degrees(math.atan2(lon_b - lon_a, lat_b - lat_a)) + 360) % 360
    return lat, lon, heading


def speed_for_minute(rng: random.Random, minute_in_segment: int, length: int) -> int:
    """Viteza realista de autoutilitara/camion, cu plecare si sosire lente."""
    edge = min(minute_in_segment, length - minute_in_segment - 1)
    if edge < 3:
        return max(0, int(12 + edge * 15 + rng.gauss(0, 4)))
    if edge < 8:
        return max(20, min(58, int(45 + rng.gauss(0, 7))))
    return max(48, min(89, int(78 + rng.gauss(0, 6))))


def iter_records(
    start: datetime, vehicle_id: str, driver_id: str, initial_odometer_km: float, seed: int
) -> Iterator[dict[str, object]]:
    rng = random.Random(seed)
    timestamp = start
    odometer = initial_odometer_km
    fuel_litres = round(rng.uniform(270, 410), 1)
    driven_so_far = 0
    all_driving = total_driving_minutes(SCHEDULE)

    yield {
        "timestamp_utc": timestamp.isoformat().replace("+00:00", "Z"),
        "event_type": "CARD_INSERTED",
        "activity": "WORK",
        "activity_label": "inceput_tura",
        "vehicle_id": vehicle_id,
        "driver_card_id": driver_id,
        "source": "synthetic_demo",
    }

    for segment in SCHEDULE:
        for minute in range(segment.minutes):
            if segment.activity == "DRIVING":
                speed = speed_for_minute(rng, minute, segment.minutes)
                distance_km = speed / 60
                odometer += distance_km
                driven_so_far += 1
                fuel_litres = max(0, fuel_litres - distance_km * rng.uniform(0.22, 0.31))
                progress = driven_so_far / all_driving
                latitude, longitude, heading = interpolate_route(progress)
                latitude += rng.uniform(-0.00035, 0.00035)
                longitude += rng.uniform(-0.00035, 0.00035)
                engine_rpm = int(950 + speed * 19 + rng.gauss(0, 90))
            else:
                speed = 0
                distance_km = 0
                progress = driven_so_far / all_driving
                latitude, longitude, heading = interpolate_route(progress)
                engine_rpm = 0

            yield {
                "timestamp_utc": timestamp.isoformat().replace("+00:00", "Z"),
                "event_type": "TELEMATICS_SAMPLE",
                "activity": segment.activity,
                "activity_label": segment.label,
                "vehicle_id": vehicle_id,
                "driver_card_id": driver_id,
                "speed_kmh": speed,
                "odometer_km": round(odometer, 1),
                "latitude": round(latitude, 6),
                "longitude": round(longitude, 6),
                "heading_deg": round(heading, 1),
                "engine_rpm": engine_rpm,
                "fuel_litres_estimate": round(fuel_litres, 1),
                "gnss_accuracy_m": round(rng.uniform(3.5, 10.0), 1),
                "source": "synthetic_demo",
            }
            timestamp += timedelta(minutes=1)

    yield {
        "timestamp_utc": timestamp.isoformat().replace("+00:00", "Z"),
        "event_type": "CARD_EJECTED",
        "activity": "REST",
        "activity_label": "sfarsit_tura",
        "vehicle_id": vehicle_id,
        "driver_card_id": driver_id,
        "source": "synthetic_demo",
    }


def synthetic_romanian_plate(rng: random.Random, used: set[str]) -> str:
    """Creeaza un identificator cu aspect de numar romanesc, doar pentru test."""
    while True:
        county = rng.choice(ROMANIAN_COUNTY_CODES)
        digits = f"{rng.randint(1, 999):03d}" if county == "B" else f"{rng.randint(1, 99):02d}"
        letters = "".join(rng.choice(PLATE_LETTERS) for _ in range(3))
        plate = f"{county}-{digits}-{letters}"
        if plate not in used:
            used.add(plate)
            return plate


def generate_fleet_records(
    count: int, vehicle_count: int, start: datetime, initial_odometer_km: float, seed: int
) -> list[dict[str, object]]:
    """Genereaza exact numarul cerut de randuri pentru o flota fictiva."""
    rng = random.Random(seed)
    used_plates: set[str] = set()
    profiles: list[dict[str, object]] = []
    for index in range(vehicle_count):
        profiles.append(
            {
                "vehicle_id": f"SIM-TRK-{index + 1:03d}",
                "driver_card_id": f"SIM-RO-{100_001 + index:07d}",
                "registration_number": synthetic_romanian_plate(rng, used_plates),
                "registration_country": "RO",
                "vehicle_class": "N3",
                "tachograph_unit_id": f"SIM-DTCO-{70_000 + index:06d}",
                "dataset_kind": "synthetic_tachograph_telematics",
                "is_synthetic": True,
            }
        )

    per_shift = sum(segment.minutes for segment in SCHEDULE) + 2
    required_days = math.ceil(count / (vehicle_count * per_shift))
    records: list[dict[str, object]] = []
    for day in range(required_days):
        for index, profile in enumerate(profiles):
            shift_start = start + timedelta(days=day, minutes=index * 7)
            shift_odometer = initial_odometer_km + index * 13_500 + day * 500
            shift_seed = seed + day * 10_000 + index
            for record in iter_records(
                shift_start,
                str(profile["vehicle_id"]),
                str(profile["driver_card_id"]),
                shift_odometer,
                shift_seed,
            ):
                records.append(record | profile)

    records.sort(key=lambda record: str(record["timestamp_utc"]))
    return records[:count]


def write_jsonl(records: list[dict[str, object]], destination: Path) -> None:
    with destination.open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def write_csv(records: list[dict[str, object]], destination: Path) -> None:
    columns = sorted({key for record in records for key in record})
    with destination.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(records)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Genereaza telemetrie sintetica inspirata de datele unui camion."
    )
    parser.add_argument("--output", type=Path, default=Path("date_tahograf_sintetice.jsonl"))
    parser.add_argument("--format", choices=("jsonl", "csv"), default="jsonl")
    parser.add_argument("--start", default="2026-11-28T05:30:00Z", help="Moment ISO 8601 (implicit UTC).")
    parser.add_argument("--vehicle-id", default="DEMO-B-742-TRK")
    parser.add_argument("--driver-id", default="SIM-RO-0001842")
    parser.add_argument("--odometer", type=float, default=182_450.0)
    parser.add_argument("--seed", type=int, default=42, help="Pastreaza aceleasi date la rulare repetata.")
    parser.add_argument(
        "--records",
        type=int,
        default=0,
        help="Numar exact de randuri pentru o flota simulata; 0 pastreaza o singura tura.",
    )
    parser.add_argument(
        "--vehicles",
        type=int,
        default=24,
        help="Numar de camioane fictive folosit impreuna cu --records.",
    )
    options = parser.parse_args()

    if options.odometer < 0:
        parser.error("--odometer trebuie sa fie pozitiv.")
    if options.records < 0:
        parser.error("--records nu poate fi negativ.")
    if options.vehicles < 1:
        parser.error("--vehicles trebuie sa fie cel putin 1.")

    start = parse_start(options.start)
    if options.records:
        records = generate_fleet_records(
            options.records, options.vehicles, start, options.odometer, options.seed
        )
    else:
        records = list(
            iter_records(
                start,
                options.vehicle_id,
                options.driver_id,
                options.odometer,
                options.seed,
            )
        )
    options.output.parent.mkdir(parents=True, exist_ok=True)
    if options.format == "jsonl":
        write_jsonl(records, options.output)
    else:
        write_csv(records, options.output)

    driving = total_driving_minutes(SCHEDULE)
    print(f"Au fost scrise {len(records)} inregistrari in: {options.output}")
    print(f"Timp total de condus: {driving // 60} h {driving % 60} min (date sintetice).")


if __name__ == "__main__":
    main()
