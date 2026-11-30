import { describe, it, expect } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { WizardAgentsPage } from '../../../src/renderer/src/pages/wizard/AgentsPage'
import type { AgentInfo } from '../../../src/shared/types'

const found: AgentInfo[] = [
  { id: 'claude-code', name: 'Claude Code', status: 'configured', details: '' }
]

const render = (agents: AgentInfo[] | null): string =>
  renderToStaticMarkup(createElement(WizardAgentsPage, { agents }))

// Render the real page without mounting Electron or touching live config.
describe('AI agents page', () => {
  it('offers setup and a check, and no settings of its own', () => {
    const html = render(found)
    expect(html).toContain('Настроить все')
    expect(html).toContain('Check')
    expect(html).not.toContain('<input')
  })

  it('offers only a check until Host has determined the status', () => {
    const html = render(null)
    expect(html).toContain('Status not determined yet')
    expect(html).not.toContain('Настроить все')
  })

  it('describes only the MCP connection of each supported client', () => {
    const help = render(found).split('Что настраивается?')[1]
    const items = help.match(/<li>.*?<\/li>/gs) ?? []
    expect(items.map((item) => item.match(/<strong>(.*?):<\/strong>/)?.[1])).toEqual([
      'Claude Code',
      'Codex',
      'Antigravity',
      'Claude Desktop',
      'Posit Assistant (Positron)'
    ])
    for (const item of items) expect(item).toContain('MCP')
    expect(help).not.toMatch(/prompt|style|instructions/i)
  })
})
