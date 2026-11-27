import { Link, useParams } from 'react-router-dom'

export default function Replay() {
  const { caseId = '' } = useParams()
  return (
    <section>
      <p>
        <Link to="/">&larr; Dashboard</Link>
      </p>
      <h1>3D replay: {caseId}</h1>
      <p>
        Placeholder. The step machine (map, scan, classify, pick, journey) will be built here
        with MapLibre terrain and deck.gl (F2).
      </p>
      <p>
        <Link to={`/cases/${caseId}`}>Open case detail</Link>
      </p>
    </section>
  )
}
