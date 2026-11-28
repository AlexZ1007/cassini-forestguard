"""report.pdf, generated with fpdf2 (pure Python; core Helvetica font, Latin-1 only)."""

from __future__ import annotations

import io
import unicodedata
from collections.abc import Collection
from datetime import UTC, date, datetime
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace

from forestguard.api.schemas import CaseDetail, Journey, VehicleTrace
from forestguard.config import Settings

_REPLACEMENTS = {
    "→": "->", "←": "<-", "–": "-", "—": "-", "−": "-",
    "‘": "'", "’": "'", "“": '"', "”": '"', "…": "...",
    "×": "x", "Δ": "Delta", "δ": "delta", "≈": "~", "≤": "<=",
    "≥": ">=", "·": "-", "•": "-", " ": " ",
    "ș": "s", "ț": "t", "Ș": "S", "Ț": "T",
}


def latin1(text: Any) -> str:
    """Make text safe for the core Latin-1 fonts: transliterate, never crash.

    Romanian s/t with comma below and other non-Latin-1 letters fall back to their
    base letter (e.g. U+0219 -> s); anything else unknown becomes '?'.
    """
    s = str(text)
    for k, v in _REPLACEMENTS.items():
        s = s.replace(k, v)
    out = []
    for ch in s:
        try:
            ch.encode("latin-1")
            out.append(ch)
        except UnicodeEncodeError:
            base = unicodedata.normalize("NFKD", ch).encode("ascii", "ignore").decode()
            out.append(base or "?")
    return "".join(out)


def fmt_day(value: datetime | date | str | None) -> str:
    if value is None:
        return "Unknown"
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value[:10])
        except ValueError:
            return value[:10]
    if isinstance(value, datetime):
        value = value.astimezone(UTC).date()
    return value.strftime("%d %b %Y").lstrip("0")


def fmt_ts(ts: datetime) -> str:
    return f"{fmt_day(ts)} {ts.astimezone(UTC):%H:%M}"


_FACTOR_LABELS = {
    "area_ha": "Cleared area",
    "classification": "Permit classification",
    "journey_confidence": "Journey confidence",
    "border_crossed": "Border crossing",
    "tamper_flag": "Possible tachograph tampering",
    "unregistered_deposit": "Unregistered deposit",
}

_INK = (30, 46, 40)
_MUTED = (78, 94, 86)
_GREEN = (27, 75, 53)
_PALE = (240, 245, 241)
_LINE = (218, 227, 221)
_HEAD = FontFace(emphasis="BOLD", color=_GREEN, fill_color=_LINE)
_HIGHLIGHT = FontFace(emphasis="BOLD", fill_color=_PALE)

SYNTHETIC_NOTE = "Synthetic vehicle data - for demonstration."
PSEUDO_NOTE = "SUMAL holder and vehicle plate fields are pseudonymised."
GENERATOR_VERSION = "forestguard-evidence/1"


class _Pdf(FPDF):
    def __init__(self, synthetic: bool, case_id: str) -> None:
        super().__init__(format="A4")
        self.synthetic = synthetic
        self.case_id = latin1(case_id)
        self.set_auto_page_break(True, margin=22)
        self.set_margins(15, 15, 15)
        self.alias_nb_pages()

    def header(self) -> None:
        if self.page_no() > 1:
            self.set_font("Helvetica", "B", 8)
            self.set_text_color(*_MUTED)
            self.cell(0, 5, f"ForestGuard  /  {self.case_id}",
                      new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            self.ln(4)

    def footer(self) -> None:
        self.set_y(-18)
        self.set_draw_color(*_LINE)
        self.line(self.l_margin, self.y, self.w - self.r_margin, self.y)
        self.ln(2)
        self.set_font("Helvetica", "", 7)
        self.set_text_color(*_MUTED)
        notes = ([SYNTHETIC_NOTE] if self.synthetic else []) + [PSEUDO_NOTE]
        self.cell(self.epw - 26, 4, " ".join(notes))
        self.cell(26, 4, f"Page {self.page_no()} of {{nb}}", align="R")

    def section(self, text: str) -> None:
        if self.will_page_break(26):
            self.add_page()
        else:
            self.ln(4)
        self.set_font("Helvetica", "B", 13)
        self.set_text_color(*_GREEN)
        self.cell(0, 7, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def paragraph(self, text: str, *, muted: bool = False, size: int = 9) -> None:
        self.set_font("Helvetica", "", size)
        self.set_text_color(*(_MUTED if muted else _INK))
        self.multi_cell(0, 4.5, latin1(text), align="L",
                        new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def data_table(self, headings: tuple[str, ...], rows: list[tuple[str, ...]],
                   widths: tuple[int, ...], *, bold_rows: Collection[int] = (),
                   right_columns: Collection[int] = ()) -> None:
        self.set_font("Helvetica", "", 9)
        self.set_text_color(*_INK)
        self.set_draw_color(*_LINE)
        self.set_fill_color(255, 255, 255)
        align = tuple("RIGHT" if i in right_columns else "LEFT" for i in range(len(headings)))
        with self.table(col_widths=widths, text_align=align, line_height=4.5,
                        padding=(0.8, 2), borders_layout="HORIZONTAL_LINES",
                        headings_style=_HEAD) as table:
            table.row(headings)
            for i, values in enumerate(rows):
                row = table.row(style=_HIGHLIGHT if i in bold_rows else None)
                for value in values:
                    row.cell(latin1(value))


def _severity_color(sev: int) -> tuple[int, int, int]:
    if sev >= 70:
        return 146, 42, 39
    if sev >= 40:
        return 138, 77, 20
    return _GREEN


_STOP_LABELS = {"deposit": "Deposit stop", "border": "Border stop", "other": "Stop"}
_KEY_EVENTS = {"Deposit stop", "Timber handoff", "Border crossing"}


def timeline(journey: Journey) -> list[tuple[datetime, str, str, str]]:
    names = {stop.id: stop.name or stop.id for stop in journey.stops}

    def location(node: str) -> str:
        kind, separator, identifier = node.partition(":")
        if not separator:
            return names.get(node, node)
        if kind == "zone":
            return "Cleared area"
        return names.get(identifier, identifier or kind)

    events = [
        (leg.dep_ts, "Departure", leg.vehicle_id,
         f"{location(leg.from_node)} to {location(leg.to_node)}")
        for leg in journey.legs
    ]
    for stop in journey.stops:
        details = stop.name or "Unnamed location"
        if stop.departure:
            minutes = round((stop.departure - stop.arrival).total_seconds() / 60)
            details += f" ({minutes} min)"
        events.append((stop.arrival, _STOP_LABELS[stop.kind], stop.vehicle_id, details))
    for handoff in journey.handoffs:
        deposit = names.get(handoff.deposit_id, handoff.deposit_id)
        events.append((handoff.ts, "Timber handoff",
                       f"{handoff.from_vehicle} to {handoff.to_vehicle}",
                       f"{deposit} ({handoff.score:.0%} match)"))
    for border in journey.border_events:
        events.append((border.ts, "Border crossing", border.vehicle_id, border.name))
    return sorted(events, key=lambda event: event[0])


def tamper_notes(t: VehicleTrace | None) -> list[str]:
    if t is None:
        return []
    notes = []
    for x in t.toll_passages:
        if not x.matched:
            notes.append(f"Unmatched toll at {x.gantry_id} ({fmt_ts(x.ts)} UTC)")
    for g in t.gaps:
        mins = round((g.end.ts - g.start.ts).total_seconds() / 60)
        notes.append(f"{mins}-minute tachograph gap from {fmt_ts(g.start.ts)} UTC")
    return notes


def _overview(pdf: _Pdf, case: CaseDetail, map_png: bytes, now: datetime) -> None:
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(*_GREEN)
    pdf.cell(0, 7, "ForestGuard  /  Case report", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "B", 24)
    pdf.set_text_color(*_INK)
    pdf.multi_cell(0, 10, latin1(case.title), align="L", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.paragraph(f"{case.id}  |  Exported {fmt_ts(now)} UTC", muted=True)
    pdf.ln(5)

    metrics = (
        ("Severity", f"{case.severity}/100"),
        ("Cleared area", f"{case.area_ha:.2f} ha"),
        ("Permit coverage", f"{case.coverage:.0%}"),
        ("Permit classification", case.classification.capitalize()),
    )
    gap = 3
    width = (pdf.epw - gap * (len(metrics) - 1)) / len(metrics)
    y = pdf.y
    for i, (label, value) in enumerate(metrics):
        x = pdf.l_margin + i * (width + gap)
        is_severity = i == 0
        pdf.set_fill_color(*(_severity_color(case.severity) if is_severity else _PALE))
        pdf.rect(x, y, width, 20, style="F")
        pdf.set_xy(x + 3, y + 2.5)
        pdf.set_text_color(*((255, 255, 255) if is_severity else _INK))
        pdf.set_font("Helvetica", "", 9)
        pdf.cell(width - 6, 5, label)
        pdf.set_xy(x + 3, y + 8)
        pdf.set_font("Helvetica", "B", 17)
        pdf.cell(width - 6, 9, value)
    pdf.set_y(y + 23)

    pdf.section("Case map")
    pdf.image(io.BytesIO(map_png), w=pdf.epw)

    pdf.section("Satellite evidence")
    zone = case.zone.properties
    before, after = zone.get("t_before"), zone.get("t_after")
    if before or after:
        pdf.paragraph(f"Before image: {fmt_day(before)}  |  After image: {fmt_day(after)}")
    detection = [f"Detected {fmt_ts(case.detected_at)} UTC", case.method.upper()]
    if zone.get("confidence") is not None:
        detection.append(f"{zone['confidence']:.0%} detection confidence")
    delta = zone.get("delta", zone.get("ndvi_delta"))
    if delta is not None:
        detection.append(f"Change: {delta:.3g}" if isinstance(delta, float) else f"Change: {delta}")
    pdf.paragraph("  |  ".join(detection), muted=True)


def _imagery(pdf: _Pdf, imagery: dict[str, bytes]) -> None:
    labels = {"before": "Before", "after": "After", "delta": "Detected change"}
    thumbnails = [(label, imagery[f"imagery/{key}.png"]) for key, label in labels.items()
                  if f"imagery/{key}.png" in imagery]
    if not thumbnails:
        return
    pdf.section("Satellite images")
    gap, height = 4, 37
    width = (pdf.epw - 2 * gap) / 3
    y = pdf.y
    for i, (label, data) in enumerate(thumbnails):
        x = pdf.l_margin + i * (width + gap)
        pdf.set_xy(x, y)
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_text_color(*_INK)
        pdf.cell(width, 5, label, align="C")
        pdf.image(io.BytesIO(data), x=x, y=y + 6, w=width, h=height, keep_aspect_ratio=True)
    pdf.set_y(y + 6 + height)


def build_report(case: CaseDetail, journey: Journey | None, traces: list[VehicleTrace],
                 cfg: Settings, map_png: bytes, imagery: dict[str, bytes],
                 now: datetime, synthetic: bool) -> bytes:
    pdf = _Pdf(synthetic, case.id)
    pdf.set_title(latin1(f"ForestGuard case {case.id}"))
    pdf.set_creator(GENERATOR_VERSION)
    pdf.set_creation_date(now)
    pdf.add_page()
    _overview(pdf, case, map_png, now)

    pdf.add_page()
    _imagery(pdf, imagery)

    pdf.section("Permit check")
    if case.permits:
        pdf.data_table(("Permit ID", "Issued", "Volume (m³)"), [
            (p.permit_id, fmt_day(p.emitted_at), f"{p.volume_m3:g}") for p in case.permits
        ], (90, 55, 35), right_columns=(2,))
    else:
        pdf.paragraph("No matching permits.")
    permits = cfg.stage2
    pdf.paragraph(f"Search: within {permits.PERMIT_RADIUS_M:g} m and up to "
                  f"{permits.PERMIT_LOOKBACK_DAYS} days before the loss. "
                  f"Legal coverage threshold: {permits.LEGAL_COVERAGE_MIN:.0%}.", muted=True)

    pdf.section("Journey timeline")
    events = timeline(journey) if journey is not None else []
    if journey is not None and events:
        pdf.paragraph(f"{journey.confidence:.0%} reconstruction confidence", muted=True)
        pdf.data_table(("Time (UTC)", "Event", "Vehicle", "Location or route"), [
            (fmt_ts(ts), label, vehicle, details) for ts, label, vehicle, details in events
        ], (35, 31, 34, 80),
            bold_rows={i for i, (_, label, _, _) in enumerate(events) if label in _KEY_EVENTS})
    else:
        pdf.paragraph("No journey events available.")

    pdf.section("Vehicles")
    if case.vehicle_list:
        pdf.data_table(("Vehicle / plate", "Class", "Toll match", "Tampering flag"), [
            (f"{v.vehicle_id} / {v.plate}", v.vehicle_class.replace("_", " ").capitalize(),
             "No toll passages" if v.toll_consistency is None else f"{v.toll_consistency:.0%}",
             "Flagged" if v.tamper_flag else "No flag") for v in case.vehicle_list
        ], (56, 42, 35, 47),
            bold_rows={i for i, v in enumerate(case.vehicle_list) if v.tamper_flag},
            right_columns=(2,))
        by_id = {t.vehicle_id: t for t in traces}
        for vehicle in case.vehicle_list:
            notes = tamper_notes(by_id.get(vehicle.vehicle_id))
            if vehicle.tamper_flag and not notes:
                notes = ["Flag details unavailable"]
            for note in notes:
                pdf.paragraph(f"{vehicle.vehicle_id} - {note}", muted=True, size=8)
    else:
        pdf.paragraph("No vehicles linked to this case.")

    pdf.section("Severity breakdown")
    score_rows = [(_FACTOR_LABELS.get(key, key.replace("_", " ").capitalize()), f"{value:g}")
                  for key, value in case.score_breakdown.items() if key != "total"]
    total = case.score_breakdown.get("total", case.severity)
    score_rows.append(("Total severity", f"{total:g} / 100"))
    pdf.data_table(("Factor", "Points"), score_rows, (145, 35),
                   bold_rows={len(score_rows) - 1}, right_columns=(1,))

    return bytes(pdf.output())
