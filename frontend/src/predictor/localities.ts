// Offline search over every Romanian locality (villages, towns, cities, neighbourhoods).
// The list is built by scripts/build_localities.py from GeoNames (CC BY 4.0).

export interface Locality {
  name: string
  county: string | null
  /** Comună / town the locality belongs to; empty when unknown. */
  commune: string
  label: string // "Name, County"
  lon: number
  lat: number
  population: number
}

interface Entry {
  hit: Locality
  name: string // folded
  words: string[] // folded name, commune and county words
}

interface File {
  counties: string[]
  places: [string, number, string, number, number, number][]
}

/** Lower case without diacritics or punctuation, so "viseu de sus" finds "Vișeu de Sus". */
const fold = (s: string) =>
  s
    .normalize('NFD')
    .replace(/\p{Diacritic}/gu, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, ' ')
    .trim()

let index: Promise<Entry[]> | null = null

export function loadLocalities(): Promise<Entry[]> {
  index ??= fetch(`${import.meta.env.BASE_URL}localities.json`)
    .then(async (res) => {
      if (!res.ok) throw new Error(`locality list not loaded (HTTP ${res.status})`)
      const data = (await res.json()) as File
      return data.places.map(([name, c, commune, lon, lat, population]): Entry => {
        const county = data.counties[c] ?? null
        return {
          hit: { name, county, commune, label: county ? `${name}, ${county}` : name, lon, lat, population },
          name: fold(name),
          words: fold(`${name} ${commune} ${county ?? ''}`).split(' '),
        }
      })
    })
    .catch((e: unknown) => {
      index = null // allow a retry on the next keystroke
      throw e
    })
  return index
}

/** 0 exact name, 1 name prefix, 2 word in name, 3 name + comună / county words, 4 inside the name. */
function rank(e: Entry, q: string, tokens: string[]): number | null {
  if (e.name === q) return 0
  if (e.name.startsWith(q)) return 1
  if (` ${e.name}`.includes(` ${q}`)) return 2
  if (tokens.every((t) => e.words.some((w) => w.startsWith(t)))) return 3
  if (e.name.includes(q)) return 4
  return null
}

/** Best matches first; within a rank, larger places first (the file is sorted by population). */
export async function searchLocalities(query: string, limit = 50): Promise<Locality[]> {
  const entries = await loadLocalities()
  const q = fold(query)
  if (q.length < 2) return []
  const tokens = q.split(' ')
  const buckets: Locality[][] = [[], [], [], [], []]
  for (const e of entries) {
    const r = rank(e, q, tokens)
    if (r != null) buckets[r].push(e.hit)
  }
  return buckets.flat().slice(0, limit)
}
