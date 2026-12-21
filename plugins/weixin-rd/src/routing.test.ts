import { assert, test } from 'orca/testing'
import {
  formatAgentsListReply,
  maskUserId,
  parseAgentRouting,
  resolveBotName,
  resolveDefaultBotName,
  resolveEntryBotName
} from './routing'

const BOTS = [
  { id: '1', name: 'WeChat-Bot', agent: 'claude' },
  { id: '2', name: 'Codex', agent: 'codex' },
  { id: '3', name: 'Grok', agent: 'grok' },
  { id: '4', name: 'Antigravity', agent: 'gemini' }
]

test('parseAgentRouting handles /agents, /bots, /use, /agent, and @bot routing', () => {
  assert.deepEqual(parseAgentRouting('/agents', BOTS, 'WeChat-Bot'), { kind: 'list_agents' })
  assert.deepEqual(parseAgentRouting('/bots', BOTS, 'WeChat-Bot'), { kind: 'list_agents' })
  assert.deepEqual(parseAgentRouting('/use codex', BOTS, 'WeChat-Bot'), {
    kind: 'switch_agent',
    rawTarget: 'codex'
  })
  assert.deepEqual(parseAgentRouting('/agent grok', BOTS, 'WeChat-Bot'), {
    kind: 'switch_agent',
    rawTarget: 'grok'
  })

  // One-shot @mention routing (including aliases and Chinese colon)
  assert.deepEqual(parseAgentRouting('@codex 检查一下这个 PR', BOTS, 'WeChat-Bot'), {
    kind: 'route',
    botName: 'Codex',
    explicit: true,
    cleanText: '检查一下这个 PR'
  })
  assert.deepEqual(parseAgentRouting('@ag：总结今日进度', BOTS, 'WeChat-Bot'), {
    kind: 'route',
    botName: 'Antigravity',
    explicit: true,
    cleanText: '总结今日进度'
  })

  // Unknown @mention falls back to default bot without stripping the message
  assert.deepEqual(parseAgentRouting('@unknown 帮我查一下', BOTS, 'WeChat-Bot'), {
    kind: 'route',
    botName: 'WeChat-Bot',
    explicit: false,
    cleanText: '@unknown 帮我查一下'
  })

  // Plain message goes to default bot
  assert.deepEqual(parseAgentRouting('今天天气怎么样', BOTS, 'Grok'), {
    kind: 'route',
    botName: 'Grok',
    explicit: false,
    cleanText: '今天天气怎么样'
  })
})

test('resolveBotName, resolveEntryBotName, resolveDefaultBotName, and maskUserId', () => {
  assert.equal(resolveBotName('gpt', BOTS), 'Codex')
  assert.equal(resolveBotName('gemini', BOTS), 'Antigravity')
  assert.equal(resolveBotName('clawbot', BOTS), 'WeChat-Bot')
  assert.equal(resolveBotName('nonexistent', BOTS), null)

  assert.equal(resolveEntryBotName(BOTS), 'WeChat-Bot')
  assert.equal(resolveEntryBotName(BOTS, 'Codex'), 'Codex')
  assert.equal(resolveDefaultBotName(BOTS, 'grok', 'WeChat-Bot'), 'Grok')

  assert.equal(maskUserId('wxid_abcdef12345@im.wechat'), 'wxid***345@im.wechat')
  assert.equal(maskUserId('ab12'), 'ab***')
  assert.equal(maskUserId(''), null)
})

test('formatAgentsListReply describes both unified and direct routing modes', () => {
  const unified = formatAgentsListReply({
    routingMode: 'unified',
    entryBot: 'WeChat-Bot',
    defaultBot: 'Codex',
    bots: BOTS
  })
  assert.ok(unified.includes('统一入口模式'))
  assert.ok(unified.includes('Codex (codex) [当前默认]'))

  const direct = formatAgentsListReply({
    routingMode: 'direct',
    entryBot: 'WeChat-Bot',
    defaultBot: 'Grok',
    bots: BOTS
  })
  assert.ok(direct.includes('直达各 Bot 子会话模式'))
  assert.ok(direct.includes('Grok (grok) [当前默认]'))
})
