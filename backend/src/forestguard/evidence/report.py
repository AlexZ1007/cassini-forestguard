"""report.pdf, generated with fpdf2 (pure Python; core Helvetica font, Latin-1 only)."""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos
from fpdf.fonts import FontFace

from forestguard.api.schemas import CaseDetail, Journey, VehicleTrace
from forestguard.config import Settings

from . import render as _render


def _basemap_credit() -> str:
    return "" if _render.basemap_fetcher() is None else _render.basemap_attribution() + "."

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


def fmt_ts(ts: datetime | None) -> str:
    if ts is None:
        return "-"
    return ts.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


def fmt_day(ts: datetime | str | None) -> str:
    if ts is None:
        return "-"
    if isinstance(ts, str):
        return ts[:10]
    return ts.astimezone(UTC).strftime("%Y-%m-%d")


_FACTOR_TEXT = {
    "area_ha": "Size of the cleared area (larger area, more points).",
    "classification": "Permit classification: illegal scores highest, partial in between.",
    "journey_confidence": "How confident the reconstruction of the timber journey is.",
    "border_crossed": "Timber is traced to a border crossing.",
    "tamper_flag": "A vehicle shows signs of tachograph tampering (gaps, unmatched toll).",
    "unregistered_deposit": "Timber ends at a deposit not in the SUMAL registry.",
    "total": "Sum of the factors above (0-100).",
}

_HEAD = FontFace(emphasis="BOLD", color=(20, 40, 20), fill_color=(222, 233, 222))

SYNTHETIC_NOTE = "Synthetic vehicle data - for demonstration."
PSEUDO_NOTE = "SUMAL holder and vehicle plate fields are pseudonymised."
GENERATOR_VERSION = "forestguard-evidence/1"


class _Pdf(FPDF):
    def __init__(self, synthetic: bool, case_id: str) -> None:
        super().__init__(format="A4")
        self.synthetic = synthetic
        self.case_id = case_id
        self.set_auto_page_break(True, margin=22)
        self.set_margins(15, 15, 15)
        self.alias_nb_pages()

    def footer(self) -> None:
        self.set_y(-18)
        self.set_font("Helvetica", "", 7)
        self.set_text_color(110, 110, 110)
        notes = ([SYNTHETIC_NOTE] if self.synthetic else []) + [PSEUDO_NOTE]
        self.multi_cell(0, 3.5, " ".join(notes), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.cell(0, 4, f"ForestGuard - {self.case_id} - page {self.page_no()}/{{nb}}",
                  align="R")
        self.set_text_color(0, 0, 0)


def _severity_color(sev: int) -> tuple[int, int, int]:
    if sev >= 70:
        return 183, 28, 28
    if sev >= 40:
        return 230, 126, 34
    return 46, 125, 50


def summary_text(case: CaseDetail, journey: Journey | None) -> str:
    z = case.zone.properties
    parts = [
        f"A {case.area_ha:.1f} ha forest area was cleared between "
        f"{fmt_day(z.get('t_before'))} and {fmt_day(z.get('t_after'))} with "
        f"{case.coverage * 100:.0f} % permit coverage "
        f"(classified {case.classification}, detected by {case.method})."
    ]
    if case.vehicle_list:
        n = len(case.vehicle_list)
        parts.append(f"{n} vehicle{'s' if n != 1 else ''} stopped at or near the site "
                     f"({', '.join(v.vehicle_id for v in case.vehicle_list)}).")
    if journey:
        deposits = [s for s in journey.stops if s.kind == "deposit"]
        if deposits:
            names = list(dict.fromkeys(s.name or s.id for s in deposits))
            parts.append("Timber reached " + ", ".join(names) + ".")
        for h in journey.handoffs:
            parts.append(f"At deposit {h.deposit_id} it was handed from {h.from_vehicle} to "
                         f"{h.to_vehicle} (match score {h.score:.2f}).")
        for b in journey.border_events:
            parts.append(f"{b.vehicle_id} crossed the border at {b.name} on {fmt_day(b.ts)}.")
        parts.append(f"Journey reconstruction confidence is {journey.confidence * 100:.0f} %.")
    if case.tamper_flag:
        parts.append("At least one vehicle shows signs of tachograph tampering.")
    parts.append(f"Overall severity is {case.severity}/100.")
    return " ".join(parts)


def timeline(journey: Journey | None) -> list[tuple[datetime, str, str]]:
    if journey is None:
        return []
    ev: list[tuple[datetime, str, str]] = []
    for leg in journey.legs:
        ev.append((leg.dep_ts, "Leg", f"{leg.vehicle_id}: {leg.from_node} -> {leg.to_node} "
                   f"(arrives {fmt_ts(leg.arr_ts)}, confidence {leg.confidence:.2f})"))
    for s in journey.stops:
        dur = ""
        if s.departure:
            dur = f", {round((s.departure - s.arrival).total_seconds() / 60)} min"
        ev.append((s.arrival, f"Stop ({s.kind})", f"{s.vehicle_id} at {s.name or s.id}{dur}"))
    for h in journey.handoffs:
        ev.append((h.ts, "Hand-off", f"{h.from_vehicle} -> {h.to_vehicle} at {h.deposit_id} "
                   f"(score {h.score:.2f})"))
    for b in journey.border_events:
        ev.append((b.ts, "Border", f"{b.vehicle_id} crossed at {b.name}"))
    return sorted(ev, key=lambda e: (e[0], e[1]))


def tamper_notes(t: VehicleTrace | None) -> list[str]:
    if t is None:
        return []
    notes = []
    for x in t.toll_passages:
        if not x.matched:
            notes.append(f"Unmatched gantry {x.gantry_id} at {fmt_ts(x.ts)}: no tachograph "
                         "position near that gantry at that time.")
    for g in t.gaps:
        mins = round((g.end.ts - g.start.ts).total_seconds() / 60)
        notes.append(f"Tachograph gap of {mins} min ({fmt_ts(g.start.ts)} to "
                     f"{fmt_ts(g.end.ts)}).")
    return notes


def build_report(case: CaseDetail, journey: Journey | None, traces: list[VehicleTrace],
                 cfg: Settings, map_png: bytes, imagery: dict[str, bytes],
                 index: list[tuple[str, str]], run_id: str | None, now: datetime,
                 synthetic: bool) -> bytes:
    import io

    pdf = _Pdf(synthetic, case.id)
    pdf.set_title(latin1(f"ForestGuard case {case.id}"))
    pdf.set_creator(GENERATOR_VERSION)
    pdf.set_creation_date(now)
    pdf.add_page()
    full_w = pdf.w - pdf.l_margin - pdf.r_margin

    def h2(text: str) -> None:
        pdf.ln(3)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(27, 94, 32)
        pdf.cell(0, 7, latin1(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.set_text_color(0, 0, 0)
        pdf.set_font("Helvetica", "", 9)

    def para(text: str, size: int = 9) -> None:
        pdf.set_font("Helvetica", "", size)
        pdf.multi_cell(0, 4.6, latin1(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    def table(header: list[str], rows: list[list[Any]], widths: list[float]) -> None:
        if not rows:
            para("None.")
            return
        pdf.set_font("Helvetica", "", 8)
        with pdf.table(col_widths=widths, text_align="LEFT", line_height=4.5,
                       headings_style=_HEAD) as tb:
            r = tb.row()
            for h in header:
                r.cell(latin1(h))
            for row in rows:
                r = tb.row()
                for c in row:
                    r.cell(latin1(c))
        pdf.ln(1)

    # 1. header
    pdf.set_font("Helvetica", "B", 16)
    pdf.multi_cell(full_w - 32, 8, latin1(f"ForestGuard - Case {case.id}: {case.title}"),
                   new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y_after = pdf.get_y()
    r, g, b = _severity_color(case.severity)
    pdf.set_fill_color(r, g, b)
    pdf.rect(pdf.w - pdf.r_margin - 28, 15, 28, 18, style="F")
    pdf.set_xy(pdf.w - pdf.r_margin - 28, 16)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(28, 8, f"{case.severity}/100", align="C")
    pdf.set_xy(pdf.w - pdf.r_margin - 28, 25)
    pdf.set_font("Helvetica", "B", 8)
    pdf.cell(28, 5, f"Severity {case.classification.upper()}", align="C")
    pdf.set_text_color(0, 0, 0)
    pdf.set_fill_color(255, 255, 255)
    pdf.set_xy(pdf.l_margin, max(y_after, 36))
    pdf.set_font("Helvetica", "", 8)
    pdf.set_text_color(90, 90, 90)
    pdf.multi_cell(0, 4, latin1(
        f"Generated {now.astimezone(UTC).strftime('%Y-%m-%d %H:%M UTC')} - run "
        f"{run_id or 'n/a'} - classification {case.classification} - severity "
        f"{case.severity}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_text_color(0, 0, 0)

    # 2. summary
    h2("Summary")
    para(summary_text(case, journey))

    # 3. map
    h2("Map overview")
    mw = full_w
    pdf.image(io.BytesIO(map_png), w=mw)
    para("Red: loss zone. Green: permit locations with the checked radius. Lines: vehicle "
         "routes (red segments: tachograph gaps). Dots: stops. Triangle: border event. "
         + _basemap_credit(), 7)

    # 4. deforestation
    pdf.add_page()
    h2("Deforestation evidence")
    z = case.zone.properties
    delta = z.get("delta", z.get("ndvi_delta"))
    table(["Item", "Value"], [
        ["Area", f"{case.area_ha:.2f} ha"],
        ["Before / after", f"{fmt_day(z.get('t_before'))} / {fmt_day(z.get('t_after'))}"],
        ["Detection method", case.method],
        ["Delta value", "n/a" if delta is None else f"{delta}"],
        ["Confidence", f"{z['confidence']:.2f}" if "confidence" in z else "n/a"],
        ["Detected at", fmt_ts(case.detected_at)],
    ], [50, full_w - 50])
    if imagery:
        thumbs = [(n, imagery[f"imagery/{n}.png"]) for n in ("before", "after", "delta")
                  if f"imagery/{n}.png" in imagery]
        tw = full_w / 3 - 3
        x0, y0 = pdf.l_margin, pdf.get_y()
        for i, (n, data) in enumerate(thumbs):
            pdf.set_xy(x0 + i * (tw + 4), y0)
            pdf.set_font("Helvetica", "B", 8)
            pdf.cell(tw, 4, n)
            pdf.image(io.BytesIO(data), x=x0 + i * (tw + 4), y=y0 + 5, w=tw)
        pdf.set_y(y0 + 5 + tw + 3)
    else:
        para("Before/after imagery is not included in this pack (see manifest).", 8)

    # 5. permits
    h2("Permit check")
    s2 = cfg.stage2
    para(f"Permit coverage of the loss area: {case.coverage * 100:.0f} %. Permits are matched "
         f"within {s2.PERMIT_RADIUS_M:g} m, emitted up to {s2.PERMIT_LOOKBACK_DAYS} days "
         f"before the loss. Rule applied: coverage >= {s2.LEGAL_COVERAGE_MIN * 100:.0f} % is "
         "legal, above 0 % but below that is partial, 0 % is illegal. Result: "
         f"{case.classification}.")
    table(["Permit", "Emitted", "Volume (m3)", "Location (lon, lat)"],
          [[p.permit_id, fmt_day(p.emitted_at), f"{p.volume_m3:g}", f"{p.lon:.4f}, {p.lat:.4f}"]
           for p in case.permits], [45, 30, 30, full_w - 105])

    # 6. vehicles
    h2("Vehicles")
    by_id = {t.vehicle_id: t for t in traces}
    table(["Vehicle", "Plate", "Class", "Toll consistency", "Tamper"],
          [[v.vehicle_id, v.plate, v.vehicle_class, f"{v.toll_consistency * 100:.0f} %",
            "YES" if v.tamper_flag else "no"] for v in case.vehicle_list],
          [28, 35, 35, 35, full_w - 133])
    for v in case.vehicle_list:
        notes = tamper_notes(by_id.get(v.vehicle_id))
        if v.tamper_flag and not notes:
            notes = ["Flagged by the pipeline (details not available in this data source)."]
        for n in notes:
            para(f"{v.vehicle_id}: {n}", 8)

    # 7. timeline
    h2("Journey timeline")
    tl = timeline(journey)
    table(["Time (UTC)", "Event", "Details"],
          [[fmt_ts(ts), kind, text] for ts, kind, text in tl], [32, 28, full_w - 60])

    # 8. score
    h2("Score breakdown")
    w = cfg.stage5.severity_weights
    para("Severity = sum of weighted factors (weights from config: "
         f"area {w.area_ha:g}, classification {w.classification:g}, journey confidence "
         f"{w.journey_confidence:g}, border {w.border_crossed:g}, tamper {w.tamper_flag:g}, "
         f"unregistered deposit {w.unregistered_deposit:g}), scaled to 0-100.")
    table(["Factor", "Points", "Explanation"],
          [[k.replace("_", " "), f"{v:.0f}", _FACTOR_TEXT.get(k, "")]
           for k, v in case.score_breakdown.items()], [38, 18, full_w - 56])

    # 9. evidence index
    h2("Evidence index")
    para("SHA-256 of each file in the zip. report.pdf and manifest.json are listed in "
         "manifest.json (a file cannot contain its own hash).", 8)
    pdf.set_font("Courier", "", 6.5)
    for name, digest in index:
        pdf.multi_cell(0, 3.4, latin1(f"{digest}  {name}"), new_x=XPos.LMARGIN,
                       new_y=YPos.NEXT)

    return bytes(pdf.output())
