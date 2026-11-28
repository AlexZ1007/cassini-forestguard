// Replay time lives outside React so the 3D map can advance it every frame without
// re-rendering the page. The side panel subscribes at a throttled rate instead.
import { useEffect, useState } from 'react'

export interface Clock {
  get(): number
  set(t: number): void
  subscribe(fn: () => void): () => void
  readonly duration: number
}

export function createClock(duration: number): Clock {
  let t = 0
  const subs = new Set<() => void>()
  return {
    duration,
    get: () => t,
    set(v) {
      const next = Math.max(0, Math.min(duration, v))
      if (next === t) return
      t = next
      subs.forEach((fn) => fn())
    },
    subscribe(fn) {
      subs.add(fn)
      return () => subs.delete(fn)
    },
  }
}

/** Clock value for UI, updated at most every `ms` (always on the trailing edge). */
export function useClockValue(clock: Clock, ms = 100): number {
  const [value, setValue] = useState(clock.get())
  useEffect(() => {
    let timer = 0
    let last = 0
    const unsub = clock.subscribe(() => {
      const now = performance.now()
      window.clearTimeout(timer)
      if (now - last >= ms) {
        last = now
        setValue(clock.get())
      } else {
        timer = window.setTimeout(() => {
          last = performance.now()
          setValue(clock.get())
        }, ms)
      }
    })
    return () => {
      unsub()
      window.clearTimeout(timer)
    }
  }, [clock, ms])
  return value
}
