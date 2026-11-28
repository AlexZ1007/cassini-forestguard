// Procedural low-poly meshes for deck.gl's SimpleMeshLayer. Built once in code, so there is
// no glTF to download or parse. Units are metres; +y is forward, +z is up. No normals are
// supplied, so deck.gl uses flat shading, which suits the low-poly look.

type Rgb = [number, number, number]

export interface MeshData {
  attributes: {
    POSITION: { value: Float32Array; size: 3 }
    COLOR_0: { value: Float32Array; size: 3 }
  }
}

class Builder {
  pos: number[] = []
  col: number[] = []

  tri(a: number[], b: number[], c: number[], color: Rgb) {
    this.pos.push(...a, ...b, ...c)
    const [r, g, bl] = color.map((v) => v / 255)
    for (let i = 0; i < 3; i++) this.col.push(r, g, bl)
  }

  quad(a: number[], b: number[], c: number[], d: number[], color: Rgb) {
    this.tri(a, b, c, color)
    this.tri(a, c, d, color)
  }

  box(x0: number, x1: number, y0: number, y1: number, z0: number, z1: number, color: Rgb) {
    const p = (x: number, y: number, z: number) => [x, y, z]
    const shade = (k: number): Rgb => color.map((v) => Math.round(v * k)) as Rgb
    this.quad(p(x0, y0, z1), p(x1, y0, z1), p(x1, y1, z1), p(x0, y1, z1), color) // top
    this.quad(p(x0, y0, z0), p(x0, y1, z0), p(x1, y1, z0), p(x1, y0, z0), shade(0.5)) // bottom
    this.quad(p(x0, y1, z0), p(x0, y1, z1), p(x1, y1, z1), p(x1, y1, z0), shade(0.9)) // front
    this.quad(p(x0, y0, z0), p(x1, y0, z0), p(x1, y0, z1), p(x0, y0, z1), shade(0.75)) // back
    this.quad(p(x0, y0, z0), p(x0, y0, z1), p(x0, y1, z1), p(x0, y1, z0), shade(0.8)) // left
    this.quad(p(x1, y0, z0), p(x1, y1, z0), p(x1, y1, z1), p(x1, y0, z1), shade(0.8)) // right
  }

  /** Hexagonal prism (log / wheel). axis 'x' or 'y'; c1/c2 = centre on the other two axes. */
  prism(axis: 'x' | 'y', a0: number, a1: number, c1: number, z: number, r: number, side: Rgb,
    cap: Rgb, n = 6) {
    const ring = (a: number) =>
      Array.from({ length: n }, (_, i) => {
        const t = (i / n) * Math.PI * 2
        const u = c1 + Math.cos(t) * r
        const w = z + Math.sin(t) * r
        return axis === 'y' ? [u, a, w] : [a, u, w]
      })
    const r0 = ring(a0)
    const r1 = ring(a1)
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n
      this.quad(r0[i], r0[j], r1[j], r1[i], side)
    }
    const m0 = axis === 'y' ? [c1, a0, z] : [a0, c1, z]
    const m1 = axis === 'y' ? [c1, a1, z] : [a1, c1, z]
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n
      this.tri(m0, r0[j], r0[i], cap)
      this.tri(m1, r1[i], r1[j], cap)
    }
  }

  /** Hexagonal cone, apex up. */
  cone(z0: number, z1: number, r: number, color: Rgb, n = 6) {
    const shade = (k: number): Rgb => color.map((v) => Math.round(v * k)) as Rgb
    for (let i = 0; i < n; i++) {
      const t0 = (i / n) * Math.PI * 2
      const t1 = ((i + 1) / n) * Math.PI * 2
      const a = [Math.cos(t0) * r, Math.sin(t0) * r, z0]
      const b = [Math.cos(t1) * r, Math.sin(t1) * r, z0]
      this.tri(a, b, [0, 0, z1], shade(0.75 + 0.25 * Math.cos(t0 - 0.8)))
      this.tri(b, a, [0, 0, z0], shade(0.45))
    }
  }

  build(): MeshData {
    return {
      attributes: {
        POSITION: { value: new Float32Array(this.pos), size: 3 },
        COLOR_0: { value: new Float32Array(this.col), size: 3 },
      },
    }
  }
}

const LOG: Rgb = [139, 94, 52]
const LOG_END: Rgb = [214, 178, 120]
const STEEL: Rgb = [70, 74, 78]
const TYRE: Rgb = [28, 28, 30]
const GLASS: Rgb = [40, 60, 80]

/** A ~12 m log truck with a cab in `cab` colour and a stacked load of logs. ~400 triangles. */
export function logTruckMesh(cab: Rgb): MeshData {
  const b = new Builder()
  b.box(-1.2, 1.2, -6.2, 5.6, 0.9, 1.3, STEEL) // chassis
  b.box(-1.25, 1.25, 3.3, 5.7, 1.3, 3.7, cab) // cab
  b.box(-1.1, 1.1, 5.68, 5.78, 2.5, 3.45, GLASS) // windscreen
  b.box(-1.26, 1.26, 3.6, 4.6, 2.5, 3.3, GLASS) // side windows
  b.box(-1.0, 1.0, 3.0, 3.3, 1.3, 4.0, STEEL) // headboard
  for (const y of [-5.6, -3.2, -0.8, 1.6]) {
    b.box(-1.3, -1.12, y, y + 0.22, 1.3, 3.6, STEEL)
    b.box(1.12, 1.3, y, y + 0.22, 1.3, 3.6, STEEL)
  }
  for (const [x, z] of [[-0.8, 1.75], [0, 1.75], [0.8, 1.75], [-0.4, 2.45], [0.4, 2.45], [0, 3.1]])
    b.prism('y', -6.4, 2.9, x, z, 0.42, LOG, LOG_END)
  for (const y of [4.4, -2.6, -4.0, -5.3])
    for (const x of [-1.05, 1.05]) b.prism('x', x - 0.25, x + 0.25, y, 0.55, 0.55, TYRE, STEEL)
  return b.build()
}

/** A ~20 m conifer: trunk + two cones. Foliage is white so the instance colour tints it. */
export function treeMesh(): MeshData {
  const b = new Builder()
  b.box(-0.4, 0.4, -0.4, 0.4, 0, 4, [120, 90, 60])
  b.cone(3, 14, 3.6, [255, 255, 255])
  b.cone(9, 21, 2.6, [255, 255, 255])
  return b.build()
}
