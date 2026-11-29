# Demo polish plan (2026-11-29)

Two independent work streams; each owns its own files so they can run in parallel.

## A. Detector demo — `/demo` (`frontend/src/pages/DemoRun.tsx`)

Owned files: `frontend/src/pages/DemoRun.tsx`, `frontend/src/pages/demo.css`,
`backend/src/forestguard/api/routes/evidence.py`, `frontend/src/api/client.ts` (one helper only).

1. **Yellow → verdict colouring.**
   - Phase 1 (sweep): every revealed area/dot is drawn **yellow** (`unchecked` state), not its class colour.
   - Phase 2 (APV / permit-register lookup): areas flip to green / amber / red **one at a time**,
     staggered (e.g. ordered by distance from a moving "lookup" cursor or randomised with jitter,
     ~25–60 ms apart, total ~4–5 s). Counts in the caption tick up as each verdict lands.
   - Implementation: add a `checked` numeric/boolean property to each feature (or a `feature-state`)
     and make the colour expression `case(checked, CLASS_COLOR, '#f5c542')`. Update via `setData`
     in batches (throttle to ~1 per animation frame).
2. **Less linear.**
   - Ease the sweep (ease-in-out instead of linear), vary pauses, add small camera moves
     (slow drift / slight zoom or bearing change during long holds, a zoom into a cluster during the
     permit check), overlap captions with motion instead of "wait → caption → wait".
   - Avoid uniform cadence: different durations per step, short beats + longer holds.
3. **New last step: top 3 cases + PDF report.**
   - New step "Preparing the evidence" after the border step.
   - A right-hand panel slides in; the top 3 cases (by severity, from `dashboard.cases`) appear
     **one at a time** (staggered ~600 ms) as cards: id, area, severity, verdict.
   - The script "clicks" one (the investigated case): card highlights, then a PDF viewer
     (`<iframe>` / `<object>`) opens showing that case's report.
   - **Pre-cache everything**: at demo start, fetch the 3 PDFs as blobs → `URL.createObjectURL`,
     so the viewer opens instantly. Revoke URLs on unmount.
   - Backend: add `GET /cases/{case_id}/report.pdf` (inline `application/pdf`) in
     `routes/evidence.py`, reusing the existing `evidence/report.py` generator.

## B. Predictor demo — `/demo/predictor`

Owned files: `frontend/src/pages/Landing.tsx`, `frontend/src/predictor/PredictorDemo.tsx`,
`frontend/src/pages/Predictor.tsx`, `frontend/src/predictor/PredictorMap.tsx`,
`frontend/src/predictor/usePredictor.ts` (if needed), new `frontend/src/predictor/predictor-demo.css`.
Do **not** edit `demo.css` (stream A owns it).

1. Landing: the "Open the predictor" button at the bottom of the predictor section (and the
   footer "Find profitable zones" CTA) go to `/demo/predictor`.
2. After the search, scanned cells appear **sequentially** (wave outward from the centre / in
   rows with jitter), not all at once — a reveal counter in the map layer filter or a
   per-cell `revealAt` property driven by a tween.
3. Remove the searched-locality marker that uses the sawmill pin (`sawmillMarker(place.label)`)
   in demo mode (and the haul sawmill pin in demo mode).
4. Dock (right side): in demo mode the ranked results list appears **last** — only after the
   map reveal and cost step — items stagger in one by one, each showing a visible **score**
   (0–100; derived from profit normalised across ranked cells when modelled, else heuristic score).
5. Less linear: vary pauses, gentle camera moves (zoom into best zone, slight bearing/pitch drift),
   overlap captions with motion.

## Verification
- `npm --prefix frontend run build` (tsc) passes.
- Run `/demo` and `/demo/predictor` in the browser end to end; no console errors; PDF shows instantly.
