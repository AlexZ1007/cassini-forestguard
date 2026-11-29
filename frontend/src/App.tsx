import { useQuery } from '@tanstack/react-query'
import { lazy, Suspense, useEffect } from 'react'
import { Link, NavLink, Route, Routes, useLocation } from 'react-router-dom'
import { api } from './api/client'
import { Wordmark } from './components/Brand'
import CaseDetail from './pages/CaseDetail'
import Dashboard from './pages/Dashboard'
import Landing from './pages/Landing'
import TruckView from './pages/TruckView'

const Replay = lazy(() => import('./pages/Replay'))
const Predictor = lazy(() => import('./pages/Predictor'))
const DemoRun = lazy(() => import('./pages/DemoRun'))
const PredictorDemoPage = lazy(() => import('./pages/PredictorDemoPage'))

function ApiBadge() {
  const health = useQuery({ queryKey: ['health'], queryFn: api.health, retry: false })
  if (health.isError)
    return (
      <span className="api-dot bad" title="The ForestGuard API is not reachable">
        API offline
      </span>
    )
  if (health.isSuccess) return <span className="api-dot ok">API v{health.data.version}</span>
  return <span className="api-dot">Connecting…</span>
}

function AppBar() {
  return (
    <header className="app-bar">
      <Link to="/" className="app-bar-brand" aria-label="ForestGuard home">
        <Wordmark />
      </Link>
      <nav aria-label="Products">
        <NavLink to="/predictor">Predictor</NavLink>
        <NavLink to="/detector" end={false}>
          Detector
        </NavLink>
      </nav>
      <ApiBadge />
    </header>
  )
}

const Fallback = ({ what }: { what: string }) => <p className="status page-pad">Loading {what}…</p>

export default function App() {
  const { pathname, search } = useLocation()
  const landing = pathname === '/'
  // Demo screens run full-bleed, without the app bar.
  const demo = pathname.startsWith('/demo') || new URLSearchParams(search).get('demo') === '1'

  useEffect(() => {
    document.documentElement.dataset.surface = landing ? 'light' : 'dark'
  }, [landing])

  useEffect(() => {
    window.scrollTo(0, 0)
  }, [pathname])

  return (
    <>
      <a className="skip-link" href="#content">
        Skip to content
      </a>
      {!landing && !demo && <AppBar />}
      <main id="content">
        <Routes>
          <Route path="/" element={<Landing />} />
          <Route path="/detector" element={<Dashboard />} />
          <Route
            path="/demo"
            element={
              <Suspense fallback={<Fallback what="demo" />}>
                <DemoRun />
              </Suspense>
            }
          />
          <Route
            path="/demo/predictor"
            element={
              <Suspense fallback={<Fallback what="demo" />}>
                <PredictorDemoPage />
              </Suspense>
            }
          />
          <Route
            path="/predictor"
            element={
              <Suspense fallback={<Fallback what="predictor" />}>
                <Predictor />
              </Suspense>
            }
          />
          <Route path="/cases/:id" element={<CaseDetail />} />
          <Route path="/vehicles/:id" element={<TruckView />} />
          <Route
            path="/replay/:caseId"
            element={
              <Suspense fallback={<Fallback what="3D replay" />}>
                <Replay />
              </Suspense>
            }
          />
          <Route
            path="*"
            element={
              <div className="page-pad not-found">
                <h1>Nothing grows here.</h1>
                <p>
                  That page does not exist. <Link to="/">Back to ForestGuard</Link>
                </p>
              </div>
            }
          />
        </Routes>
      </main>
    </>
  )
}
