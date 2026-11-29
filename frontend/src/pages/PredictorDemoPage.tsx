// /demo/predictor: the predictor page driven by a narrated script (search Predeal, rank zones).
import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import Predictor from './Predictor'
import './demo.css'

export default function PredictorDemoPage() {
  const [run, setRun] = useState(0)
  const navigate = useNavigate()
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && navigate('/predictor')
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [navigate])
  return <Predictor key={run} demo={{ onRestart: () => setRun((r) => r + 1) }} />
}
