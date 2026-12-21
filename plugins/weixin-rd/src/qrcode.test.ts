import { assert, test } from 'orca/testing'
import { encodeQrMatrix, renderQrPng, renderQrSvg, renderQrUnicode } from './qrcode'

test('encodeQrMatrix creates valid QR matrices for short and long WeChat URLs', () => {
  const shortMatrix = encodeQrMatrix('https://liteapp.weixin.qq.com/q/7PyW2x')
  assert.equal(shortMatrix.length, 29) // Version 3
  assert.equal(shortMatrix[0].length, 29)
  // Top-left finder pattern center (3x3 solid dark block at 2..4)
  assert.equal(shortMatrix[0][0], true)
  assert.equal(shortMatrix[1][1], false)
  assert.equal(shortMatrix[3][3], true)

  const longUrl = 'https://liteapp.weixin.qq.com/q/ver10?' + 'a=1&'.repeat(35)
  const longMatrix = encodeQrMatrix(longUrl)
  assert.ok(longMatrix.length >= 45) // Version >= 7 (includes version info bits)
  assert.equal(longMatrix.length, longMatrix[0].length)
})

test('renderQrPng, renderQrSvg, and renderQrUnicode emit valid local outputs', () => {
  const matrix = encodeQrMatrix('https://github.com/Lukechu88/orca-weixin')
  const png = renderQrPng(matrix, { moduleSize: 6, margin: 4 })
  // PNG signature bytes: 89 50 4E 47 0D 0A 1A 0A
  assert.deepEqual(Array.from(png.subarray(0, 8)), [137, 80, 78, 71, 13, 10, 26, 10])
  assert.ok(png.includes(Buffer.from('IHDR')))
  assert.ok(png.includes(Buffer.from('IDAT')))
  assert.ok(png.includes(Buffer.from('IEND')))

  const svg = renderQrSvg(matrix)
  assert.ok(svg.startsWith('<svg '))
  assert.ok(svg.includes('fill="#000000"'))
  assert.ok(svg.endsWith('</svg>'))

  const uni = renderQrUnicode(matrix)
  assert.ok(uni.includes('█') || uni.includes('▀') || uni.includes('▄'))
  assert.ok(uni.split('\n').length > 10)
})
