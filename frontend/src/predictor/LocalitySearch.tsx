import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { loadLocalities, searchLocalities, type Locality } from './localities'

/** Locality search box over the bundled list: ARIA combobox with arrow/enter/escape keys. */
export default function LocalitySearch({ onSelect, disabled = false }: { onSelect: (hit: Locality) => void; disabled?: boolean }) {
  const id = useId()
  const listId = `${id}-list`
  const [query, setQuery] = useState('')
  const [hits, setHits] = useState<Locality[]>([])
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  const [error, setError] = useState<string | null>(null)
  const [searched, setSearched] = useState(false)
  // Only the answer to the latest keystroke is applied.
  const latest = useRef(0)

  useEffect(() => {
    if (open && active >= 0) document.getElementById(`${id}-opt-${active}`)?.scrollIntoView({ block: 'nearest' })
  }, [id, open, active])

  const onChange = (value: string) => {
    setQuery(value)
    const call = ++latest.current
    if (value.trim().length < 2) {
      setHits([])
      setOpen(false)
      setError(null)
      setSearched(false)
      return
    }
    searchLocalities(value)
      .then((r) => {
        if (call !== latest.current) return
        setHits(r)
        setError(null)
        setSearched(true)
        setActive(-1)
        setOpen(true)
      })
      .catch((e: unknown) => {
        if (call !== latest.current) return
        setHits([])
        setOpen(false)
        setError(e instanceof Error ? `Search failed: ${e.message}` : 'Search failed')
      })
  }

  const choose = (hit: Locality) => {
    latest.current++
    setQuery(hit.label)
    setOpen(false)
    setActive(-1)
    onSelect(hit)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      if (!hits.length) return
      e.preventDefault()
      if (!open) {
        setOpen(true)
        return
      }
      const step = e.key === 'ArrowDown' ? 1 : -1
      setActive((a) => (a < 0 ? (step > 0 ? 0 : hits.length - 1) : (a + step + hits.length) % hits.length))
    } else if (e.key === 'Enter') {
      if (open && hits[active]) {
        e.preventDefault()
        choose(hits[active])
      }
    } else if (e.key === 'Escape') {
      if (open) {
        e.preventDefault()
        setOpen(false)
        setActive(-1)
      }
    }
  }

  const expanded = open && hits.length > 0
  return (
    <div className="comune-search">
      <label htmlFor={id}>Find a locality</label>
      <div className="comune-box">
        <input
          id={id}
          type="text"
          role="combobox"
          autoComplete="off"
          spellCheck={false}
          placeholder="e.g. Moisei, or Borșa Cluj"
          value={query}
          disabled={disabled}
          aria-expanded={expanded}
          aria-controls={listId}
          aria-autocomplete="list"
          aria-activedescendant={expanded && active >= 0 ? `${id}-opt-${active}` : undefined}
          aria-invalid={error ? true : undefined}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={onKeyDown}
          onBlur={() => setOpen(false)}
          onFocus={() => {
            void loadLocalities().catch(() => {})
            if (hits.length > 0) setOpen(true)
          }}
        />
        <ul id={listId} role="listbox" aria-label="Locality results" className="comune-list" hidden={!expanded}>
          {hits.map((h, i) => (
            <li
              key={`${h.label}-${h.lon}-${h.lat}`}
              id={`${id}-opt-${i}`}
              role="option"
              aria-selected={i === active}
              className={i === active ? 'active' : undefined}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => choose(h)}
              onMouseEnter={() => setActive(i)}
            >
              {h.label}
              {h.commune && h.commune !== h.name && <small> · {h.commune}</small>}
            </li>
          ))}
        </ul>
      </div>
      <p className="comune-msg" role="status">
        {error ? <span className="comune-error">{error}</span> : searched && hits.length === 0 ? 'No locality found.' : ''}
      </p>
    </div>
  )
}
