import { useQuery } from '@tanstack/react-query'
import { lazy, Suspense } from 'react'
import { Link, Route, Routes } from 'react-router-dom'
import { api } from './api/client'
import CaseDetail from './pages/CaseDetail'
import Dashboard from './pages/Dashboard'
import TruckView from './pages/TruckView'

const Replay = lazy(() => import('./pages/Replay'))

function ApiBadge() {
  const health = useQuery({ queryKey: ['health'], queryFn: api.health, retry: false })
  if (health.isError) return <span className="badge bad">API unreachable</span>
  if (health.isSuccess) return <span className="badge ok">API v{health.data.version}</span>
  return <span className="badge">API…</span>
}

export default function App() {
  return (
    <>
      <header className="topbar">
        <Link to="/" className="brand">
          ForestGuard
        </Link>
        <ApiBadge />
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/cases/:id" element={<CaseDetail />} />
          <Route path="/vehicles/:id" element={<TruckView />} />
          <Route
            path="/replay/:caseId"
            element={
              <Suspense fallback={<p className="status">Loading 3D replay…</p>}>
                <Replay />
              </Suspense>
            }
          />
          <Route path="*" element={<p className="status">Page not found.</p>} />
        </Routes>
      </main>
    </>
  )
}
