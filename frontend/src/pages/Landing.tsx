import { useGSAP } from '@gsap/react'
import gsap from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'
import { SplitText } from 'gsap/SplitText'
import { type GeoJSONSource } from 'maplibre-gl'
import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useDashboard, useLossLayer } from '../api/hooks'
import { IsoTruck, Sparkle, Wordmark } from '../components/Brand'
import DetectorMap from '../detector/DetectorMap'
import { useDetectorData } from '../detector/useDetectorData'
import { fc } from '../map/layers'
import { useMap } from '../map/useMap'
import PredictorMap from '../predictor/PredictorMap'
import { DEFAULT_CENTER, usePredictor } from '../predictor/usePredictor'
import './landing.css'

gsap.registerPlugin(useGSAP, ScrollTrigger, SplitText)

const SPECIMEN_CENTER: [number, number] = [24.3, 47.6505]

function Arrow() {
  return (
    <svg viewBox="0 0 16 16" aria-hidden="true">
      <path d="M3 8h10M9 4l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  )
}

/** Live satellite "specimen" of a Maramureș forest with ForestGuard's loss zones marked up. */
function Specimen() {
  const container = useRef<HTMLDivElement>(null)
  const map = useMap(container, {
    tone: 'light',
    center: SPECIMEN_CENTER,
    zoom: 13.4,
    embedded: true,
    navigation: false,
    extra: { bearing: -18 },
  })
  const loss = useLossLayer()
  useEffect(() => {
    if (!map) return
    for (const id of ['roads-minor', 'roads-major', 'places', 'water'])
      if (map.getLayer(id)) map.setLayoutProperty(id, 'visibility', 'none')
    if (!map.getSource('spec-loss')) {
      map.addSource('spec-loss', { type: 'geojson', data: fc([]) })
      map.addLayer({
        id: 'spec-glow',
        type: 'line',
        source: 'spec-loss',
        paint: { 'line-color': '#ff9f1c', 'line-width': 10, 'line-blur': 8, 'line-opacity': 0.55 },
      })
      map.addLayer({
        id: 'spec-line',
        type: 'line',
        source: 'spec-loss',
        paint: { 'line-color': '#ffb347', 'line-width': 2.5 },
      })
    }
    ;(map.getSource('spec-loss') as GeoJSONSource).setData((loss.data ?? fc([])) as never)
    if (!window.matchMedia('(prefers-reduced-motion: reduce)').matches)
      map.easeTo({ zoom: 14.6, bearing: 12, duration: 9000, easing: (t) => 1 - (1 - t) ** 3 })
  }, [map, loss.data])
  return <div ref={container} className="specimen-map" aria-label="Satellite view of a forest in Maramureș" role="img" />
}

function HeroCard() {
  const d = useDashboard()
  const k = d.data?.kpis
  return (
    <aside className="hero-card">
      <div className="hero-card-art">
        <IsoTruck />
      </div>
      <div className="hero-card-text">
        {k ? (
          <>
            <h2>{k.illegal_ha.toFixed(1)} ha cut without a permit</h2>
            <p>
              {k.open_cases} open cases in the latest scan
              {k.border_crossings ? `, ${k.border_crossings} truck crossed the border` : ''}.
            </p>
          </>
        ) : (
          <>
            <h2>Detector standing by</h2>
            <p>{d.isError ? 'Start the API to see the latest detection run.' : 'Reading the latest detection run…'}</p>
          </>
        )}
        <Link to="/detector" className="btn btn-ink btn-sm">
          Review the cases <Arrow />
        </Link>
      </div>
    </aside>
  )
}

/** Mounts its children only once the section is near the viewport (maps are heavy). */
function WhenVisible({ children, className }: { children: React.ReactNode; className: string }) {
  const ref = useRef<HTMLDivElement>(null)
  const [show, setShow] = useState(false)
  useEffect(() => {
    const el = ref.current
    if (!el) return
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setShow(true)
          io.disconnect()
        }
      },
      { rootMargin: '300px 0px' },
    )
    io.observe(el)
    return () => io.disconnect()
  }, [])
  return (
    <div ref={ref} className={className}>
      {show && children}
    </div>
  )
}

function PredictorDemo() {
  const state = usePredictor({ center: DEFAULT_CENTER, radiusKm: 3 })
  const { run } = state
  useEffect(() => {
    run(DEFAULT_CENTER, 3)
  }, [run])
  const best = state.analysis?.ranked[0]
  return (
    <>
      <PredictorMap state={state} embedded className="media-map" initialZoom={11.4} />
      <div className="media-caption">
        {state.status.kind === 'running'
          ? `${state.status.step}…`
          : best
            ? `Best zone here: score ${best.score}, ${Math.round(best.forest * 100)}% forest, ${best.slopeDeg.toFixed(0)}° slope. Click the map to try another spot.`
            : 'Click the map to analyse another spot.'}
      </div>
    </>
  )
}

function DetectorDemo() {
  const { dashboard, loss, routes } = useDetectorData()
  const [selected, setSelected] = useState<string | null>(null)
  return (
    <>
      <DetectorMap
        cases={dashboard.data?.cases ?? []}
        loss={loss.data}
        routes={routes}
        selected={selected}
        onSelect={(id) => setSelected((s) => (s === id ? null : id))}
        embedded
        className="media-map"
      />
      <div className="media-caption">
        {dashboard.isError
          ? 'Start the API to load the detection cases.'
          : 'Live cases from the latest run. Gold lines are truck routes on the real road network.'}
      </div>
    </>
  )
}

export default function Landing() {
  const root = useRef<HTMLDivElement>(null)
  const k = useDashboard().data?.kpis

  useGSAP(
    () => {
      const mm = gsap.matchMedia()
      mm.add('(prefers-reduced-motion: no-preference)', () => {
        const blur = root.current?.querySelector('#grain-blur')
        const turb = root.current?.querySelector('#grain-turb')

        // --- intro
        const tl = gsap.timeline({ defaults: { ease: 'expo.out' } })
        tl.from('.land-nav', { y: -28, autoAlpha: 0, duration: 1 })
        SplitText.create('.hm-forest', {
          type: 'chars',
          mask: 'chars',
          autoSplit: true,
          onSplit: (self) =>
            tl.from(self.chars, { yPercent: 115, duration: 1.2, stagger: 0.05 }, 0.15),
        })
        // Grain blur scales with the wordmark so the stipple reads the same at every width.
        const guard = root.current?.querySelector<HTMLElement>('.hm-guard')
        const fs = guard ? parseFloat(getComputedStyle(guard).fontSize) : 190
        const rest = Math.max(1.4, fs * 0.021)
        if (blur) tl.fromTo(blur, { attr: { stdDeviation: rest * 10 } }, { attr: { stdDeviation: rest }, duration: 2.6, ease: 'power3.out' }, 0.35)
        tl.from('.hm-guard', { autoAlpha: 0, duration: 1.2, ease: 'power2.out' }, 0.35)
          .from('.hero-specimen', { y: 90, scale: 0.9, autoAlpha: 0, duration: 1.6 }, 0.5)
          .from('.spark', { scale: 0, rotate: -120, duration: 1, stagger: 0.08, ease: 'back.out(2)' }, 0.8)
          .from('.hero-copy p', { y: 18, autoAlpha: 0, duration: 1, stagger: 0.12 }, 0.9)
          .from('.hero-card', { x: 40, autoAlpha: 0, duration: 1.2 }, 1.1)

        // --- ambient loops
        gsap.to('.hero-specimen-inner', { y: -14, duration: 3.6, ease: 'sine.inOut', yoyo: true, repeat: -1 })
        gsap.utils.toArray<Element>('.spark').forEach((s, i) => {
          gsap.to(s, { scale: 0.55, opacity: 0.5, duration: 1.6 + i * 0.3, ease: 'sine.inOut', yoyo: true, repeat: -1, delay: 1.8 + i * 0.4 })
        })
        if (turb) gsap.to(turb, { attr: { seed: 40 }, duration: 4, ease: 'steps(40)', repeat: -1 })

        // --- hero exit on scroll
        const hero = gsap.timeline({ scrollTrigger: { trigger: '.hero', start: 'top top', end: 'bottom top', scrub: 0.6 } })
        hero.to('.hm-forest', { yPercent: -30 }, 0).to('.hero-specimen', { yPercent: -22 }, 0)
        if (blur) hero.to(blur, { attr: { stdDeviation: rest * 6 } }, 0)
        hero.to('.hm-guard', { xPercent: 4 }, 0)

        // --- sections
        gsap.utils.toArray<HTMLElement>('.reveal-title').forEach((el) => {
          SplitText.create(el, {
            type: 'lines',
            mask: 'lines',
            autoSplit: true,
            onSplit: (self) =>
              gsap.from(self.lines, {
                yPercent: 120,
                duration: 1.1,
                stagger: 0.1,
                ease: 'expo.out',
                scrollTrigger: { trigger: el, start: 'top 82%' },
              }),
          })
        })
        gsap.utils.toArray<HTMLElement>('.reveal').forEach((el) => {
          gsap.from(el, { y: 28, autoAlpha: 0, duration: 1, ease: 'power3.out', scrollTrigger: { trigger: el, start: 'top 86%' } })
        })
        gsap.utils.toArray<HTMLElement>('.media').forEach((el) => {
          gsap.fromTo(
            el,
            { clipPath: 'inset(10% 8% 10% 8% round 40px)' },
            {
              clipPath: 'inset(0% 0% 0% 0% round 28px)',
              ease: 'none',
              scrollTrigger: { trigger: el, start: 'top 95%', end: 'top 35%', scrub: 0.5 },
            },
          )
        })
        gsap.from('.step', {
          y: 50,
          autoAlpha: 0,
          duration: 1.1,
          stagger: 0.15,
          ease: 'expo.out',
          scrollTrigger: { trigger: '.steps', start: 'top 80%' },
        })
      })
      return () => mm.revert()
    },
    { scope: root, dependencies: [] },
  )

  return (
    <div className="landing" ref={root}>
      <svg className="defs" aria-hidden="true" focusable="false">
        <filter id="grain" x="-15%" y="-35%" width="130%" height="170%" colorInterpolationFilters="sRGB">
          <feGaussianBlur id="grain-blur" in="SourceAlpha" stdDeviation="4" result="blur" />
          <feTurbulence id="grain-turb" type="fractalNoise" baseFrequency="0.9" numOctaves="2" seed="3" result="noise" />
          <feColorMatrix in="noise" type="matrix" values="0 0 0 0 0  0 0 0 0 0  0 0 0 0 0  1 0 0 0 0" result="n" />
          <feComposite in="blur" in2="n" operator="arithmetic" k1="0" k2="2" k3="-1" k4="0.15" result="d" />
          <feComponentTransfer in="d" result="t">
            <feFuncA type="discrete" tableValues="0 1" />
          </feComponentTransfer>
          <feFlood floodColor="#121513" />
          <feComposite in2="t" operator="in" />
        </filter>
      </svg>
      <div className="rhythm" aria-hidden="true">
        {Array.from({ length: 6 }, (_, i) => (
          <span key={i} />
        ))}
      </div>

      <header className="land-nav">
        <Link to="/" className="land-brand" aria-label="ForestGuard home">
          <Wordmark />
        </Link>
        <nav aria-label="Sections">
          <a href="#predictor">Predictor</a>
          <a href="#detector">Detector</a>
          <a href="#how">How it works</a>
        </nav>
        <div className="land-cta">
          <Link to="/predictor" className="btn btn-mint">
            Find profitable zones
          </Link>
          <Link to="/detector" className="btn btn-ink">
            Open the detector
          </Link>
        </div>
      </header>

      <section className="hero" aria-labelledby="hero-title">
        <h1 id="hero-title" className="hero-mark">
          <span className="hm-forest">Forest</span>
          <span className="hm-guard" aria-hidden="true">
            Guard
          </span>
          <span className="visually-hidden">Guard: harvest where it pays, catch timber that leaves illegally</span>
        </h1>
        <Sparkle className="spark s1" />
        <Sparkle className="spark s2" />
        <Sparkle className="spark s3" />
        <Sparkle className="spark s4" />

        <div className="hero-copy">
          <p className="lead">See where a forest can be harvested profitably, and catch the timber that leaves it illegally.</p>
          <p>Satellite change, terrain and the OpenStreetMap road network, read together for Romania&rsquo;s Carpathians.</p>
        </div>

        <div className="hero-specimen">
          <div className="hero-specimen-inner">
            <div className="specimen-frame">
              <Specimen />
            </div>
          </div>
        </div>

        <HeroCard />
      </section>

      <section id="predictor" className="product" aria-labelledby="p1-title">
        <div className="product-text">
          <h2 id="p1-title" className="product-title reveal-title">
            Where the forest pays.
          </h2>
          <p className="product-lede reveal">
            Drop a point anywhere in the Carpathians. ForestGuard grids the forest around it into 500&nbsp;m cells and ranks
            them by what a harvest would net: canopy density, slope, distance to the nearest road and haul to the sawmill.
            Protected land is taken out before anything is scored.
          </p>
          <div className="facts reveal">
            <div className="fact">
              <b>500</b>
              <span>metre cells</span>
            </div>
            <div className="fact">
              <b>5</b>
              <span>cost drivers per cell</span>
            </div>
            <div className="fact">
              <b>0</b>
              <span>protected cells ranked</span>
            </div>
          </div>
          <Link to="/demo/predictor" className="btn btn-ink reveal">
            Open the predictor <Arrow />
          </Link>
        </div>
        <WhenVisible className="media">
          <PredictorDemo />
        </WhenVisible>
      </section>

      <section id="detector" className="product product-dark" aria-labelledby="p2-title">
        <div className="product-text">
          <h2 id="p2-title" className="product-title reveal-title">
            Follow the timber.
          </h2>
          <p className="product-lede reveal">
            Every cut that appears in Sentinel imagery is checked against harvesting permits. When there is none, ForestGuard
            rebuilds where the wood went: truck by truck, deposit by deposit, along the roads it actually drove, all the way to
            the border.
          </p>
          <div className="facts reveal">
            <div className="fact">
              <b>
                {k ? k.illegal_ha.toFixed(1) : '–'}
              </b>
              <span>hectares without a permit</span>
            </div>
            <div className="fact">
              <b>{k?.vehicles_involved ?? '–'}</b>
              <span>trucks traced</span>
            </div>
            <div className="fact">
              <b>{k?.border_crossings ?? '–'}</b>
              <span>border crossings</span>
            </div>
          </div>
          <Link to="/detector" className="btn btn-mint reveal">
            Open the detector <Arrow />
          </Link>
        </div>
        <WhenVisible className="media">
          <DetectorDemo />
        </WhenVisible>
      </section>

      <section id="how" className="how" aria-labelledby="how-title">
        <h2 id="how-title" className="product-title reveal-title">
          From pixel to case file.
        </h2>
        <ol className="steps">
          <li className="step">
            <span className="step-n">i.</span>
            <h3>Spot the change</h3>
            <p>Sentinel-1 and Sentinel-2 imagery is compared between two dates. Each lost hectare is classified legal, partial or illegal against the permit register.</p>
          </li>
          <li className="step">
            <span className="step-n">ii.</span>
            <h3>Trace the truck</h3>
            <p>Truck traces, stops and toll passages are matched to the cut, hand-offs at deposits are linked, and every leg is re-drawn on the real roads.</p>
          </li>
          <li className="step">
            <span className="step-n">iii.</span>
            <h3>Hand over the file</h3>
            <p>Each case exports as an evidence pack with maps, journey and a hashed manifest, ready for the forestry guard.</p>
          </li>
        </ol>
      </section>

      <footer className="land-foot">
        <p className="foot-title reveal-title">Start with one forest.</p>
        <div className="land-cta reveal">
          <Link to="/demo/predictor" className="btn btn-mint">
            Find profitable zones
          </Link>
          <Link to="/detector" className="btn btn-ink">
            Open the detector
          </Link>
        </div>
        <p className="foot-note">
          Imagery © Esri · Roads and places © OpenStreetMap contributors · Terrain: Mapzen / AWS Open Data
        </p>
      </footer>
    </div>
  )
}
