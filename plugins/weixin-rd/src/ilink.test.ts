import crypto from 'node:crypto'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { assert, test } from 'orca/testing'
import {
  MessageItemType,
  STALE_TOKEN_ERRCODE,
  decryptAesEcb,
  detectUploadMediaType,
  downloadInboundMedia,
  encryptAesEcb,
  extractMessageContent,
  getUpdates,
  parseAesKey,
  parseWeixinApiJson,
  pollQRStatus,
  sendMediaFile,
  splitLongText,
  UploadMediaType,
  type FetchLike
} from './ilink'

test('parseWeixinApiJson preserves 64-bit unsigned IDs without precision loss', () => {
  const raw = `{
    "ret": 0,
    "message_id": 18446744073709551615,
    "msgs": [
      {
        "message_id": 9007199254740993123,
        "seq": 42,
        "item_list": [
          {
            "type": 1,
            "msg_id": 12345678901234567890,
            "svr_id": 9876543210987654321,
            "text_item": { "text": "value with \\"message_id\\": 999 inside string" }
          }
        ]
      }
    ]
  }`

  const parsed = parseWeixinApiJson<{
    ret: number
    message_id: string
    msgs: Array<{
      message_id: string
      seq: number
      item_list: Array<{ msg_id: string; svr_id: string; text_item: { text: string } }>
    }>
  }>(raw)

  assert.equal(parsed.ret, 0)
  assert.equal(parsed.message_id, '18446744073709551615')
  assert.equal(parsed.msgs[0].message_id, '9007199254740993123')
  assert.equal(parsed.msgs[0].seq, 42)
  assert.equal(parsed.msgs[0].item_list[0].msg_id, '12345678901234567890')
  assert.equal(parsed.msgs[0].item_list[0].svr_id, '9876543210987654321')
  assert.equal(
    parsed.msgs[0].item_list[0].text_item.text,
    'value with "message_id": 999 inside string'
  )
})

test('splitLongText chunks long replies cleanly along paragraph/line boundaries', () => {
  const short = 'hello wechat'
  assert.deepEqual(splitLongText(short, 100), ['hello wechat'])

  const para1 = 'A'.repeat(60)
  const para2 = 'B'.repeat(60)
  const chunks = splitLongText(`${para1}\n\n${para2}`, 80)
  assert.equal(chunks.length, 2)
  assert.equal(chunks[0], para1)
  assert.equal(chunks[1], para2)
})

test('extractMessageContent extracts text, voice STT, ref_msg quote, and media items', () => {
  const extracted = extractMessageContent({
    item_list: [
      {
        type: MessageItemType.TEXT,
        text_item: { text: '看下这个截图' },
        ref_msg: {
          title: '历史消息',
          message_item: { text_item: { text: '之前的报错日志' } }
        }
      },
      {
        type: MessageItemType.VOICE,
        voice_item: { text: '请帮我总结一下' }
      },
      {
        type: MessageItemType.IMAGE,
        image_item: { media: { encrypt_query_param: 'enc123' } }
      }
    ]
  })

  assert.equal(extracted.text, '看下这个截图\n[语音转文字] 请帮我总结一下')
  assert.equal(extracted.quoteSummary, '历史消息 | 之前的报错日志')
  assert.equal(extracted.mediaItems.length, 1)
  assert.equal(extracted.mediaItems[0].type, MessageItemType.IMAGE)
})

test('AES-128-ECB encryption, key parsing, media upload & inbound download roundtrip', async () => {
  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'orca-weixin-ilink-'))
  try {
    const key = crypto.randomBytes(16)
    const rawKeyB64 = key.toString('base64')
    const hexKeyB64 = Buffer.from(key.toString('hex'), 'utf-8').toString('base64')
    assert.deepEqual(parseAesKey(rawKeyB64), key)
    assert.deepEqual(parseAesKey(hexKeyB64), key)

    const samplePng = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 1, 2, 3, 4])
    const encrypted = encryptAesEcb(samplePng, key)
    assert.deepEqual(decryptAesEcb(encrypted, key), samplePng)

    assert.equal(detectUploadMediaType('photo.png'), UploadMediaType.IMAGE)
    assert.equal(detectUploadMediaType('clip.mp4'), UploadMediaType.VIDEO)
    assert.equal(detectUploadMediaType('report.pdf'), UploadMediaType.FILE)

    // Mock CDN upload + sendmessage flow
    const srcImgPath = path.join(tmpDir, 'test.png')
    fs.writeFileSync(srcImgPath, samplePng)
    let uploadedCiphertext: Buffer | null = null
    let uploadedAesKeyHex = ''

    const mockFetch: FetchLike = async (input, init) => {
      const url = String(input)
      if (url.includes('ilink/bot/getuploadurl')) {
        const body = JSON.parse(String(init?.body ?? '{}')) as { aeskey: string }
        uploadedAesKeyHex = body.aeskey
        return new Response(
          JSON.stringify({ upload_full_url: 'https://mock-cdn.local/upload/1' }),
          { status: 200 }
        )
      }
      if (url === 'https://mock-cdn.local/upload/1') {
        uploadedCiphertext = Buffer.from(init?.body as Uint8Array)
        return new Response('', {
          status: 200,
          headers: { 'x-encrypted-param': 'dl_param_abc' }
        })
      }
      if (url.includes('ilink/bot/sendmessage')) {
        return new Response('{"ret":0,"message_id":9007199254740993999}', { status: 200 })
      }
      if (url.includes('download?encrypted_query_param=dl_param_abc')) {
        return new Response(uploadedCiphertext ? new Uint8Array(uploadedCiphertext) : new Uint8Array(), {
          status: 200
        })
      }
      return new Response('not found', { status: 404 })
    }

    const sendRes = await sendMediaFile({
      token: 'tok-1',
      to: 'wx_user_1',
      filePath: srcImgPath,
      fetchFn: mockFetch
    })
    assert.equal(sendRes.serverMessageId, '9007199254740993999')
    assert.ok(uploadedCiphertext)

    // Download & decrypt inbound image using the uploaded ciphertext + key
    const inboundDir = path.join(tmpDir, 'inbound')
    const downloaded = await downloadInboundMedia(
      {
        type: MessageItemType.IMAGE,
        image_item: {
          media: {
            encrypt_query_param: 'dl_param_abc',
            aes_key: Buffer.from(uploadedAesKeyHex, 'utf-8').toString('base64')
          }
        }
      },
      inboundDir,
      'https://mock-cdn.local',
      mockFetch
    )
    assert.ok(downloaded)
    assert.equal(downloaded.kind, 'image')
    assert.ok(downloaded.path.endsWith('.png'))
    assert.deepEqual(fs.readFileSync(downloaded.path), samplePng)
  } finally {
    fs.rmSync(tmpDir, { recursive: true, force: true })
  }
})

test('pollQRStatus & getUpdates handle redirect, verify_code, and -14 stale token', async () => {
  const seenUrls: string[] = []
  const mockFetch: FetchLike = async (input) => {
    const url = String(input)
    seenUrls.push(url)
    if (url.includes('verify_code=8842')) {
      return new Response(
        JSON.stringify({
          status: 'confirmed',
          ilink_bot_id: 'bot_42',
          bot_token: 'secret_tok',
          ilink_user_id: 'wx_owner@im.wechat'
        }),
        { status: 200 }
      )
    }
    if (url.includes('get_qrcode_status')) {
      return new Response(
        JSON.stringify({ status: 'scaned_but_redirect', redirect_host: 'idc2.weixin.qq.com' }),
        { status: 200 }
      )
    }
    if (url.includes('ilink/bot/getupdates')) {
      return new Response(
        JSON.stringify({ ret: STALE_TOKEN_ERRCODE, errcode: STALE_TOKEN_ERRCODE, errmsg: 'expired' }),
        { status: 200 }
      )
    }
    return new Response('{}', { status: 200 })
  }

  const redir = await pollQRStatus({ qrcode: 'qr-1', fetchFn: mockFetch })
  assert.equal(redir.status, 'scaned_but_redirect')
  assert.equal(redir.redirect_host, 'idc2.weixin.qq.com')

  const confirmed = await pollQRStatus({
    baseUrl: `https://${redir.redirect_host}`,
    qrcode: 'qr-1',
    verifyCode: '8842',
    fetchFn: mockFetch
  })
  assert.equal(confirmed.status, 'confirmed')
  assert.equal(confirmed.ilink_bot_id, 'bot_42')
  assert.ok(seenUrls[1].startsWith('https://idc2.weixin.qq.com/'))

  const updates = await getUpdates({ token: 'old-tok', fetchFn: mockFetch })
  assert.equal(updates.errcode, STALE_TOKEN_ERRCODE)
})
