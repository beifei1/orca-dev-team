/**
 * Zero-dependency pure-TypeScript ISO/IEC 18004 QR Code encoder (Byte mode, ECC Level M, Versions 1..15)
 * with PNG, SVG, and Unicode half-block renderers.
 * Keeps QR rendering 100% local with zero external image requests and zero npm runtime dependencies.
 */
import zlib from 'node:zlib'

interface VersionSpec {
  version: number
  totalData: number
  ecPerBlock: number
  g1Blocks: number
  g1Data: number
  g2Blocks: number
  g2Data: number
  alignments: readonly number[]
}

// ISO/IEC 18004 Table 9 (ECC Level M) & Annex E alignment pattern centers
const VERSION_SPECS: readonly VersionSpec[] = [
  { version: 1, totalData: 16, ecPerBlock: 10, g1Blocks: 1, g1Data: 16, g2Blocks: 0, g2Data: 0, alignments: [] },
  { version: 2, totalData: 28, ecPerBlock: 16, g1Blocks: 1, g1Data: 28, g2Blocks: 0, g2Data: 0, alignments: [6, 18] },
  { version: 3, totalData: 44, ecPerBlock: 26, g1Blocks: 1, g1Data: 44, g2Blocks: 0, g2Data: 0, alignments: [6, 22] },
  { version: 4, totalData: 64, ecPerBlock: 18, g1Blocks: 2, g1Data: 32, g2Blocks: 0, g2Data: 0, alignments: [6, 26] },
  { version: 5, totalData: 86, ecPerBlock: 24, g1Blocks: 2, g1Data: 43, g2Blocks: 0, g2Data: 0, alignments: [6, 30] },
  { version: 6, totalData: 108, ecPerBlock: 16, g1Blocks: 4, g1Data: 27, g2Blocks: 0, g2Data: 0, alignments: [6, 34] },
  { version: 7, totalData: 124, ecPerBlock: 18, g1Blocks: 4, g1Data: 31, g2Blocks: 0, g2Data: 0, alignments: [6, 22, 38] },
  { version: 8, totalData: 154, ecPerBlock: 22, g1Blocks: 2, g1Data: 38, g2Blocks: 2, g2Data: 39, alignments: [6, 24, 42] },
  { version: 9, totalData: 182, ecPerBlock: 22, g1Blocks: 3, g1Data: 36, g2Blocks: 2, g2Data: 37, alignments: [6, 26, 46] },
  { version: 10, totalData: 216, ecPerBlock: 26, g1Blocks: 4, g1Data: 43, g2Blocks: 1, g2Data: 44, alignments: [6, 28, 50] },
  { version: 11, totalData: 254, ecPerBlock: 30, g1Blocks: 1, g1Data: 50, g2Blocks: 4, g2Data: 51, alignments: [6, 30, 54] },
  { version: 12, totalData: 290, ecPerBlock: 22, g1Blocks: 6, g1Data: 36, g2Blocks: 2, g2Data: 37, alignments: [6, 32, 58] },
  { version: 13, totalData: 334, ecPerBlock: 22, g1Blocks: 8, g1Data: 37, g2Blocks: 1, g2Data: 38, alignments: [6, 34, 62] },
  { version: 14, totalData: 365, ecPerBlock: 24, g1Blocks: 4, g1Data: 40, g2Blocks: 5, g2Data: 41, alignments: [6, 26, 46, 66] },
  { version: 15, totalData: 415, ecPerBlock: 24, g1Blocks: 5, g1Data: 41, g2Blocks: 5, g2Data: 42, alignments: [6, 26, 48, 70] }
]

// GF(256) log/exp tables with primitive polynomial 0x11d
const GF_EXP = new Uint8Array(512)
const GF_LOG = new Uint8Array(256)
{
  let x = 1
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x
    GF_LOG[x] = i
    x <<= 1
    if (x & 0x100) x ^= 0x11d
  }
  for (let i = 255; i < 512; i++) {
    GF_EXP[i] = GF_EXP[i - 255]
  }
}

function gfMul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0
  return GF_EXP[GF_LOG[a] + GF_LOG[b]]
}

function rsGeneratorPoly(degree: number): Uint8Array {
  let poly = new Uint8Array([1])
  for (let i = 0; i < degree; i++) {
    const next = new Uint8Array(poly.length + 1)
    const root = GF_EXP[i]
    for (let j = 0; j < poly.length; j++) {
      next[j] ^= poly[j]
      next[j + 1] ^= gfMul(poly[j], root)
    }
    poly = next
  }
  return poly
}

function rsEncode(data: Uint8Array, ecCount: number): Uint8Array {
  const gen = rsGeneratorPoly(ecCount)
  const rem = new Uint8Array(ecCount)
  for (let i = 0; i < data.length; i++) {
    const factor = data[i] ^ rem[0]
    for (let j = 0; j < ecCount - 1; j++) {
      rem[j] = rem[j + 1] ^ gfMul(gen[j + 1], factor)
    }
    rem[ecCount - 1] = gfMul(gen[ecCount], factor)
  }
  return rem
}

function pickVersion(byteLength: number): VersionSpec {
  for (const spec of VERSION_SPECS) {
    const countBits = spec.version <= 9 ? 8 : 16
    const totalBitsNeeded = 4 + countBits + byteLength * 8
    if (totalBitsNeeded <= spec.totalData * 8) {
      return spec
    }
  }
  throw new Error(`QR payload too long (${byteLength} bytes; max supported is 412 bytes)`)
}

function encodeDataCodewords(bytes: Uint8Array, spec: VersionSpec): Uint8Array {
  const bits: number[] = []
  const pushBits = (value: number, len: number) => {
    for (let i = len - 1; i >= 0; i--) {
      bits.push((value >>> i) & 1)
    }
  }

  // Byte mode indicator: 0100
  pushBits(0b0100, 4)
  pushBits(bytes.length, spec.version <= 9 ? 8 : 16)
  for (const b of bytes) {
    pushBits(b, 8)
  }

  const capacityBits = spec.totalData * 8
  const terminatorLen = Math.min(4, capacityBits - bits.length)
  for (let i = 0; i < terminatorLen; i++) bits.push(0)
  while (bits.length % 8 !== 0) bits.push(0)

  const out = new Uint8Array(spec.totalData)
  let outIdx = 0
  for (let i = 0; i < bits.length; i += 8) {
    let val = 0
    for (let b = 0; b < 8; b++) val = (val << 1) | bits[i + b]
    out[outIdx++] = val
  }
  const padBytes = [0xec, 0x11]
  let padIdx = 0
  while (outIdx < spec.totalData) {
    out[outIdx++] = padBytes[padIdx++ & 1]
  }
  return out
}

function interleaveCodewords(data: Uint8Array, spec: VersionSpec): Uint8Array {
  const dataBlocks: Uint8Array[] = []
  const ecBlocks: Uint8Array[] = []
  let offset = 0

  for (let i = 0; i < spec.g1Blocks; i++) {
    const blk = data.subarray(offset, offset + spec.g1Data)
    dataBlocks.push(blk)
    ecBlocks.push(rsEncode(blk, spec.ecPerBlock))
    offset += spec.g1Data
  }
  for (let i = 0; i < spec.g2Blocks; i++) {
    const blk = data.subarray(offset, offset + spec.g2Data)
    dataBlocks.push(blk)
    ecBlocks.push(rsEncode(blk, spec.ecPerBlock))
    offset += spec.g2Data
  }

  const maxDataLen = Math.max(spec.g1Data, spec.g2Data)
  const totalBlocks = spec.g1Blocks + spec.g2Blocks
  const result = new Uint8Array(spec.totalData + totalBlocks * spec.ecPerBlock)
  let pos = 0

  for (let i = 0; i < maxDataLen; i++) {
    for (const blk of dataBlocks) {
      if (i < blk.length) result[pos++] = blk[i]
    }
  }
  for (let i = 0; i < spec.ecPerBlock; i++) {
    for (const blk of ecBlocks) {
      result[pos++] = blk[i]
    }
  }
  return result
}

function formatBits(maskPattern: number): number {
  // ECC Level M = 00
  const data = (0b00 << 3) | (maskPattern & 0b111)
  let rem = data << 10
  for (let i = 14; i >= 10; i--) {
    if ((rem >>> i) & 1) {
      rem ^= 0x537 << (i - 10)
    }
  }
  return ((data << 10) | rem) ^ 0x5412
}

function versionBits(version: number): number {
  let rem = version << 12
  for (let i = 17; i >= 12; i--) {
    if ((rem >>> i) & 1) {
      rem ^= 0x1f25 << (i - 12)
    }
  }
  return (version << 12) | rem
}

function maskCondition(mask: number, r: number, c: number): boolean {
  switch (mask) {
    case 0:
      return (r + c) % 2 === 0
    case 1:
      return r % 2 === 0
    case 2:
      return c % 3 === 0
    case 3:
      return (r + c) % 3 === 0
    case 4:
      return (Math.floor(r / 2) + Math.floor(c / 3)) % 2 === 0
    case 5:
      return ((r * c) % 2) + ((r * c) % 3) === 0
    case 6:
      return (((r * c) % 2) + ((r * c) % 3)) % 2 === 0
    case 7:
      return (((r + c) % 2) + ((r * c) % 3)) % 2 === 0
    default:
      return false
  }
}

function computePenalty(modules: boolean[][]): number {
  const n = modules.length
  let penalty = 0

  // Rule 1: 5+ same-color modules in a row or column
  for (let r = 0; r < n; r++) {
    let runColor = modules[r][0]
    let runLen = 1
    for (let c = 1; c < n; c++) {
      if (modules[r][c] === runColor) {
        runLen++
      } else {
        if (runLen >= 5) penalty += 3 + (runLen - 5)
        runColor = modules[r][c]
        runLen = 1
      }
    }
    if (runLen >= 5) penalty += 3 + (runLen - 5)
  }
  for (let c = 0; c < n; c++) {
    let runColor = modules[0][c]
    let runLen = 1
    for (let r = 1; r < n; r++) {
      if (modules[r][c] === runColor) {
        runLen++
      } else {
        if (runLen >= 5) penalty += 3 + (runLen - 5)
        runColor = modules[r][c]
        runLen = 1
      }
    }
    if (runLen >= 5) penalty += 3 + (runLen - 5)
  }

  // Rule 2: 2x2 blocks of same color
  for (let r = 0; r < n - 1; r++) {
    for (let c = 0; c < n - 1; c++) {
      const v = modules[r][c]
      if (v === modules[r][c + 1] && v === modules[r + 1][c] && v === modules[r + 1][c + 1]) {
        penalty += 3
      }
    }
  }

  // Rule 3: Finder-like 1:1:3:1:1 patterns
  const matchFinder = (arr: boolean[], start: number): boolean => {
    // 10111010000 or 00001011101
    const p1 = [true, false, true, true, true, false, true, false, false, false, false]
    const p2 = [false, false, false, false, true, false, true, true, true, false, true]
    let m1 = true
    let m2 = true
    for (let i = 0; i < 11; i++) {
      if (arr[start + i] !== p1[i]) m1 = false
      if (arr[start + i] !== p2[i]) m2 = false
    }
    return m1 || m2
  }
  for (let r = 0; r < n; r++) {
    for (let c = 0; c <= n - 11; c++) {
      if (matchFinder(modules[r], c)) penalty += 40
    }
  }
  for (let c = 0; c < n; c++) {
    const col = modules.map((row) => row[c])
    for (let r = 0; r <= n - 11; r++) {
      if (matchFinder(col, r)) penalty += 40
    }
  }

  // Rule 4: Dark/light balance
  let dark = 0
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (modules[r][c]) dark++
    }
  }
  const pct = (dark * 100) / (n * n)
  const k = Math.floor(Math.abs(pct - 50) / 5)
  penalty += k * 10

  return penalty
}

function buildMatrixWithMask(
  spec: VersionSpec,
  codewords: Uint8Array,
  maskPattern: number
): boolean[][] {
  const n = 17 + 4 * spec.version
  const modules: boolean[][] = Array.from({ length: n }, () => Array<boolean>(n).fill(false))
  const isFunction: boolean[][] = Array.from({ length: n }, () => Array<boolean>(n).fill(false))

  const setFn = (r: number, c: number, dark: boolean) => {
    if (r < 0 || r >= n || c < 0 || c >= n) return
    modules[r][c] = dark
    isFunction[r][c] = true
  }

  // Finder patterns + separators
  const drawFinder = (top: number, left: number) => {
    for (let dr = -1; dr <= 7; dr++) {
      for (let dc = -1; dc <= 7; dc++) {
        const r = top + dr
        const c = left + dc
        if (r < 0 || r >= n || c < 0 || c >= n) continue
        const inOuter = dr >= 0 && dr <= 6 && dc >= 0 && dc <= 6
        const onBorder = dr === 0 || dr === 6 || dc === 0 || dc === 6
        const inCenter = dr >= 2 && dr <= 4 && dc >= 2 && dc <= 4
        setFn(r, c, inOuter && (onBorder || inCenter))
      }
    }
  }
  drawFinder(0, 0)
  drawFinder(0, n - 7)
  drawFinder(n - 7, 0)

  // Alignment patterns
  const centers = spec.alignments
  for (let i = 0; i < centers.length; i++) {
    for (let j = 0; j < centers.length; j++) {
      // Skip corners overlapping finder patterns
      if (
        (i === 0 && j === 0) ||
        (i === 0 && j === centers.length - 1) ||
        (i === centers.length - 1 && j === 0)
      ) {
        continue
      }
      const cr = centers[i]
      const cc = centers[j]
      for (let dr = -2; dr <= 2; dr++) {
        for (let dc = -2; dc <= 2; dc++) {
          const dist = Math.max(Math.abs(dr), Math.abs(dc))
          setFn(cr + dr, cc + dc, dist !== 1)
        }
      }
    }
  }

  // Timing patterns
  for (let i = 8; i < n - 8; i++) {
    if (!isFunction[6][i]) setFn(6, i, i % 2 === 0)
    if (!isFunction[i][6]) setFn(i, 6, i % 2 === 0)
  }

  // Dark module
  setFn(n - 8, 8, true)

  // Format information
  const fmt = formatBits(maskPattern)
  for (let i = 0; i <= 5; i++) setFn(8, i, ((fmt >>> (14 - i)) & 1) === 1)
  setFn(8, 7, ((fmt >>> 8) & 1) === 1)
  setFn(8, 8, ((fmt >>> 7) & 1) === 1)
  setFn(7, 8, ((fmt >>> 6) & 1) === 1)
  for (let i = 9; i < 15; i++) setFn(14 - i, 8, ((fmt >>> (14 - i)) & 1) === 1)

  for (let i = 0; i < 8; i++) setFn(8, n - 1 - i, ((fmt >>> i) & 1) === 1)
  for (let i = 8; i < 15; i++) setFn(n - 15 + i, 8, ((fmt >>> i) & 1) === 1)

  // Version information (versions >= 7)
  if (spec.version >= 7) {
    const vbits = versionBits(spec.version)
    for (let i = 0; i < 18; i++) {
      const bit = ((vbits >>> i) & 1) === 1
      const a = Math.floor(i / 3)
      const b = n - 11 + (i % 3)
      setFn(a, b, bit)
      setFn(b, a, bit)
    }
  }

  // Place data bits in zigzag column pairs (right to left, skipping col 6)
  let bitIndex = 0
  const totalBits = codewords.length * 8
  let upward = true
  for (let right = n - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5
    for (let step = 0; step < n; step++) {
      const r = upward ? n - 1 - step : step
      for (let dc = 0; dc < 2; dc++) {
        const c = right - dc
        if (isFunction[r][c]) continue
        let dark = false
        if (bitIndex < totalBits) {
          dark = ((codewords[bitIndex >>> 3] >>> (7 - (bitIndex & 7))) & 1) === 1
        }
        bitIndex++
        modules[r][c] = maskCondition(maskPattern, r, c) ? !dark : dark
      }
    }
    upward = !upward
  }

  return modules
}

export function encodeQrMatrix(text: string): boolean[][] {
  const bytes = Buffer.from(text, 'utf-8')
  const spec = pickVersion(bytes.length)
  const data = encodeDataCodewords(bytes, spec)
  const codewords = interleaveCodewords(data, spec)

  let bestMatrix: boolean[][] | null = null
  let bestPenalty = Number.POSITIVE_INFINITY
  for (let mask = 0; mask < 8; mask++) {
    const candidate = buildMatrixWithMask(spec, codewords, mask)
    const p = computePenalty(candidate)
    if (p < bestPenalty) {
      bestPenalty = p
      bestMatrix = candidate
    }
  }
  return bestMatrix!
}

// ---------------------------------------------------------------------------
// PNG Encoder (pure Node zlib + CRC32, crisp black-on-white grayscale PNG)
// ---------------------------------------------------------------------------

const CRC_TABLE = new Uint32Array(256)
for (let n = 0; n < 256; n++) {
  let c = n
  for (let k = 0; k < 8; k++) {
    c = (c & 1) !== 0 ? 0xedb88320 ^ (c >>> 1) : c >>> 1
  }
  CRC_TABLE[n] = c >>> 0
}

function crc32(buf: Buffer): number {
  let c = 0xffffffff
  for (let i = 0; i < buf.length; i++) {
    c = CRC_TABLE[(c ^ buf[i]) & 0xff] ^ (c >>> 8)
  }
  return (c ^ 0xffffffff) >>> 0
}

function pngChunk(type: string, data: Buffer): Buffer {
  const typeBuf = Buffer.from(type, 'ascii')
  const lenBuf = Buffer.alloc(4)
  lenBuf.writeUInt32BE(data.length, 0)
  const crcBuf = Buffer.alloc(4)
  crcBuf.writeUInt32BE(crc32(Buffer.concat([typeBuf, data])), 0)
  return Buffer.concat([lenBuf, typeBuf, data, crcBuf])
}

export function renderQrPng(
  matrix: boolean[][],
  opts: { moduleSize?: number; margin?: number } = {}
): Buffer {
  const moduleSize = Math.max(2, opts.moduleSize ?? 8)
  const margin = Math.max(2, opts.margin ?? 4)
  const n = matrix.length
  const totalModules = n + margin * 2
  const width = totalModules * moduleSize
  const height = width

  // 8-bit grayscale (color type 0): 1 filter byte + width pixel bytes per scanline
  const raw = Buffer.alloc((width + 1) * height, 255)
  for (let y = 0; y < height; y++) {
    const rowStart = y * (width + 1)
    raw[rowStart] = 0 // filter type 0 (None)
    const mr = Math.floor(y / moduleSize) - margin
    if (mr < 0 || mr >= n) continue
    const row = matrix[mr]
    for (let mc = 0; mc < n; mc++) {
      if (!row[mc]) continue
      const xStart = (mc + margin) * moduleSize
      raw.fill(0, rowStart + 1 + xStart, rowStart + 1 + xStart + moduleSize)
    }
  }

  const ihdr = Buffer.alloc(13)
  ihdr.writeUInt32BE(width, 0)
  ihdr.writeUInt32BE(height, 4)
  ihdr[8] = 8 // bit depth
  ihdr[9] = 0 // color type: grayscale
  ihdr[10] = 0 // compression
  ihdr[11] = 0 // filter
  ihdr[12] = 0 // interlace

  const idat = zlib.deflateSync(raw, { level: 6 })
  const sig = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10])
  return Buffer.concat([
    sig,
    pngChunk('IHDR', ihdr),
    pngChunk('IDAT', idat),
    pngChunk('IEND', Buffer.alloc(0))
  ])
}

export function renderQrSvg(
  matrix: boolean[][],
  opts: { moduleSize?: number; margin?: number } = {}
): string {
  const moduleSize = opts.moduleSize ?? 6
  const margin = opts.margin ?? 4
  const n = matrix.length
  const total = (n + margin * 2) * moduleSize
  const parts: string[] = []
  for (let r = 0; r < n; r++) {
    for (let c = 0; c < n; c++) {
      if (matrix[r][c]) {
        const x = (c + margin) * moduleSize
        const y = (r + margin) * moduleSize
        parts.push(`M${x} ${y}h${moduleSize}v${moduleSize}h-${moduleSize}z`)
      }
    }
  }
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${total} ${total}" width="${total}" height="${total}" shape-rendering="crispEdges"><rect width="${total}" height="${total}" fill="#ffffff"/><path d="${parts.join('')}" fill="#000000"/></svg>`
}

/**
 * Renders a compact UTF-8 half-block QR string (`█`, `▀`, `▄`, ` `) using 2 module rows per text line.
 */
export function renderQrUnicode(matrix: boolean[][], opts: { margin?: number } = {}): string {
  const margin = opts.margin ?? 2
  const n = matrix.length
  const total = n + margin * 2
  const isDark = (r: number, c: number): boolean => {
    const mr = r - margin
    const mc = c - margin
    if (mr < 0 || mr >= n || mc < 0 || mc >= n) return false
    return matrix[mr][mc]
  }
  const lines: string[] = []
  for (let r = 0; r < total; r += 2) {
    let line = ''
    for (let c = 0; c < total; c++) {
      const top = isDark(r, c)
      const bot = r + 1 < total ? isDark(r + 1, c) : false
      // Invert polarity for light-on-dark terminals/panels? Use white quiet zone via block contrast:
      // Standard light-background representation: dark module = full block, light = space.
      if (top && bot) line += '█'
      else if (top && !bot) line += '▀'
      else if (!top && bot) line += '▄'
      else line += ' '
    }
    lines.push(line)
  }
  return lines.join('\n')
}
