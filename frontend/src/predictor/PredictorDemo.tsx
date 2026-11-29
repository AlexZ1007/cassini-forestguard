// Guided predictor demo: types "Predeal" into the locality search, picks Predeal (Brașov),
// then narrates the result (forest cells, best zones, alternatives). Predeal is
// pre-computed (see cache.ts), so the analysis appears instantly and needs no public services.
import type { Map as MlMap } from 'maplibre-gl'
import { useEffect, useRef, useState, type RefObject } from 'react'
import { Link } from 'react-router-dom'
import { Wordmark } from '../components/Brand'
import { prefetchPrecached } from './cache'
import { loadLocalities } from './localities'
import type { PredictorState } from './usePredictor'

export const DEMO_PLACE = { query: 'Predeal', county: 'Brașov', center: [25.56667, 45.5] as [number, number] }

const STEPS = [
  'Searching a locality',
  'Mapping the forest',
  'The most profitable zone',
  'Comparing the alternatives',
] as const

interface Caption {
  step: number
  detail: string
}

const NBSP = ' '
const group = (n: number) => Math.round(Math.abs(n)).toString().replace(/\B(?=(\d{3})+(?!\d))/g, NBSP)
const signed = (n: number) => `${n < -0.5 ? '−' : ''}${group(n)}`

const aborted = () => new DOMException('Demo stopped', 'AbortError')
const reduceMotion = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches

function wait(ms: number, signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    if (signal.aborted) return reject(aborted())
    const id = window.setTimeout(resolve, ms)
    signal.addEventListener('abort', () => (window.clearTimeout(id), reject(aborted())), { once: true })
  })
}

/** Polls `test` every 80 ms until it returns a value, or fails after `timeoutMs`. */
async function until<T>(test: () => T | null | undefined | false, signal: AbortSignal, timeoutMs: number, what: string) {
  const t0 = performance.now()
  for (;;) {
    const v = test()
    if (v) return v
    if (performance.now() - t0 > timeoutMs) throw new Error(`The demo timed out waiting for ${what}.`)
    await wait(80, signal)
  }
}

/** Sets a React-controlled input's value the way typing does. */
function typeValue(input: HTMLInputElement, value: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, value)
  input.dispatchEvent(new Event('input', { bubbles: true }))
}

const press = (input: HTMLInputElement, key: string) =>
  input.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))

type CamOpts = Parameters<MlMap['easeTo']>[0] & { fly?: boolean }

/** Gentle camera move; instant under prefers-reduced-motion, a no-op before the map exists. */
function cam(map: MlMap | null, { fly, ...o }: CamOpts) {
  if (!map) return
  if (reduceMotion()) map.jumpTo(o as Parameters<MlMap['jumpTo']>[0])
  else if (fly) map.flyTo({ ...o, curve: 1.2 })
  else map.easeTo(o)
}

async function runDemo(
  root: HTMLElement,
  stateRef: RefObject<PredictorState>,
  mapRef: RefObject<MlMap | null>,
  onRevealResults: () => void,
  onShowRanks: () => void,
  caption: (c: Caption) => void,
  signal: AbortSignal,
) {
  const s = () => stateRef.current!
  const typeDelay = reduceMotion() ? 0 : 140

  // 1. Type the name and pick the right Predeal from the list.
  caption({ step: 0, detail: 'Sentinel-2 land cover: green is forest, crops and grassland. Any of the 18 000 localities in Romania can be searched. Here: Predeal, a mountain town in Brașov county.' })
  const input = await until(() => root.querySelector<HTMLInputElement>('.comune-search input'), signal, 5000, 'the search box')
  await until(() => mapRef.current, signal, 20_000, 'the map') // the map fades in once its tiles are drawn
  await wait(1400, signal)
  input.focus()
  for (let i = 1; i <= DEMO_PLACE.query.length; i++) {
    typeValue(input, DEMO_PLACE.query.slice(0, i))
    await wait(typeDelay, signal)
  }
  const options = () => [...root.querySelectorAll<HTMLLIElement>('.comune-list [role="option"]')]
  const target = await until(
    () => options().find((o) => o.textContent?.startsWith(`${DEMO_PLACE.query}, ${DEMO_PLACE.county}`)),
    signal,
    6000,
    'the search results',
  )
  caption({ step: 0, detail: `${options().length} matches. Picking Predeal, ${DEMO_PLACE.county}.` })
  await wait(900, signal)
  for (let i = 0; i < options().length && target.getAttribute('aria-selected') !== 'true'; i++) {
    press(input, 'ArrowDown')
    await wait(380, signal)
  }
  await wait(600, signal)
  press(input, 'Enter')
  input.blur()

  // 2. Forest cells inside the radius. They appear as a wave from the centre (PredictorMap) while the camera drifts.
  const a = await until(() => s().status.kind === 'done' && s().analysis, signal, 90_000, 'the analysis')
  if (s().status.kind === 'error') throw new Error('The analysis failed.')
  s().select(null) // nothing highlighted until the narration gets to it
  const forest = a.cells.filter((c) => c.status === 'scored').length
  caption({
    step: 1,
    detail:
      `${a.cells.length} cells of 500 m within ${a.radiusKm} km of Predeal, read from Sentinel-2 land cover, elevation and ` +
      `OpenStreetMap. ${forest} are forest` +
      (a.protectedCount ? `; ${a.protectedCount} cells lie in protected areas and are never ranked.` : '.'),
  })
  await wait(1300, signal) // let the framing move settle
  const map = mapRef.current
  const home = map && { center: map.getCenter(), zoom: map.getZoom() }
  cam(map, { bearing: -9, pitch: 24, zoom: (home?.zoom ?? 11) + 0.25, duration: 8500, easing: (t) => t * (2 - t) })
  await wait(4200, signal)

  // 3. Best zone: the 1–5 ranking appears on the map, then fly in to zone 1.
  const sc = a.scan
  const [best, ...rest] = a.ranked
  if (!best) {
    caption({ step: 2, detail: 'No forested, unprotected cell was found here.' })
    return
  }
  const m = best.model
  const head = m?.profit_ron_m3
    ? `Zone 1 earns about ${signed(m.profit_ron_m3.p50)} RON/m³, ${signed(m.profit_total_ron ?? 0)} RON in total`
    : `Zone 1 scores ${best.score} of 100`
  const site = `${Math.round(best.forest * 100)}% forest, ${best.slopeDeg.toFixed(0)}° slope`
  onShowRanks()
  caption({ step: 2, detail: `The five most profitable zones are numbered on the map. ${head}: ${site}.` })
  await wait(1600, signal)
  cam(map, { center: best.center, zoom: 13.1, bearing: 14, pitch: 42, duration: 2800, fly: true })
  await wait(900, signal)
  s().select(best.id)
  await wait(5200, signal)

  // 4. The ranked list finally opens in the dock; step through the runners-up, then come back to the best one.
  onRevealResults()
  caption({ step: 3, detail: 'The ranked zones, each with a score from 0 to 100 (best zone = 100).' })
  await wait(1800 + 260 * Math.min(5, a.ranked.length), signal)
  const pauses = [3600, 2900]
  for (const [i, c] of rest.slice(0, 2).entries()) {
    s().select(c.id)
    cam(map, { center: c.center, zoom: 12.6, bearing: i ? -12 : 10, pitch: 34, duration: 1800 })
    const p = c.model?.profit_ron_m3
    caption({
      step: 3,
      detail: `Zone ${i + 2}: ${p ? `${signed(p.p50)} RON/m³ (P10–P90 ${signed(p.p10)} to ${signed(p.p90)})` : `score ${c.score}`} · ` +
        `${Math.round(c.forest * 100)}% forest, ${c.slopeDeg.toFixed(0)}° slope.`,
    })
    await wait(pauses[i], signal)
  }
  s().select(best.id)
  if (home) cam(map, { center: home.center, zoom: home.zoom, bearing: 0, pitch: 0, duration: 3200 })
  caption({
    step: 3,
    detail: sc
      ? 'Each zone shows its profit range and what drives its cost. Costs come from a model trained on synthetic data.'
      : 'Each zone shows the drivers behind its score.',
  })
}

/** Demo chrome (top bar, caption) and the script that drives the predictor page. */
export default function PredictorDemo({
  state,
  rootRef,
  mapRef,
  onRevealResults,
  onShowRanks,
  onRestart,
}: {
  state: PredictorState
  rootRef: RefObject<HTMLElement | null>
  mapRef: RefObject<MlMap | null>
  onRevealResults: () => void
  onShowRanks: () => void
  onRestart: () => void
}) {
  const stateRef = useRef(state)
  const revealRef = useRef(onRevealResults)
  const ranksRef = useRef(onShowRanks)
  useEffect(() => {
    stateRef.current = state
    revealRef.current = onRevealResults
    ranksRef.current = onShowRanks
  })
  const [caption, setCaption] = useState<Caption>({ step: 0, detail: 'Getting ready…' })
  const [error, setError] = useState<string | null>(null)
  const [finished, setFinished] = useState(false)

  useEffect(() => {
    prefetchPrecached(DEMO_PLACE.center, 4)
    void loadLocalities().catch(() => {})
    const root = rootRef.current
    if (!root) return
    const ctrl = new AbortController()
    runDemo(root, stateRef, mapRef, () => revealRef.current(), () => ranksRef.current(), setCaption, ctrl.signal)
      .then(() => setFinished(true))
      .catch((e: unknown) => {
        if (e instanceof DOMException && e.name === 'AbortError') return
        setError(e instanceof Error ? e.message : 'The demo stopped.')
      })
    return () => ctrl.abort()
  }, [rootRef, mapRef])

  return (
    <>
      <header className="demo-top">
        <Link to="/" className="demo-brand" aria-label="ForestGuard home">
          <Wordmark />
        </Link>
        <div className="demo-actions pred-demo-actions">
          <button type="button" className="btn btn-ghost btn-sm" onClick={onRestart}>
            Restart
          </button>
          <Link to="/predictor" className="btn btn-ghost btn-sm">
            Exit
          </Link>
        </div>
      </header>

      <div className="demo-caption pred-demo-caption panel" aria-live="polite">
        <ol className="demo-progress" aria-label={`Step ${caption.step + 1} of ${STEPS.length}`}>
          {STEPS.map((s, i) => (
            <li key={s} className={i < caption.step || finished ? 'done' : i === caption.step ? 'active' : ''} />
          ))}
        </ol>
        <span className="demo-kicker">
          Step {caption.step + 1} of {STEPS.length}
        </span>
        <h2 key={caption.step}>{STEPS[caption.step]}</h2>
        <p>{error ?? caption.detail}</p>
        {(error || finished) && (
          <div className="demo-end">
            <button type="button" className="btn btn-mint btn-sm" onClick={onRestart}>
              Run again
            </button>
            <Link to="/predictor" className="btn btn-ghost btn-sm">
              Open the predictor
            </Link>
          </div>
        )}
      </div>
    </>
  )
}
