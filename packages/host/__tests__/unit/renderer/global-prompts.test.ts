import { describe, it, expect } from 'vitest'
import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { WizardAgentsPage } from '../../../src/renderer/src/pages/wizard/AgentsPage'
import type { AgentInfo } from '../../../src/shared/types'

const found: AgentInfo[] = [
  { id: 'claude-code', name: 'Claude Code', status: 'configured', details: '' }
]

const render = (doNotDeployGlobalPrompts: boolean): string =>
  renderToStaticMarkup(createElement(WizardAgentsPage, { agents: found, doNotDeployGlobalPrompts }))

// Render the real page without mounting Electron or touching live config.
describe('Do Not Deploy Global Prompts on the AI agents page', () => {
  it('shows a labelled checkbox before the "Настроить все" button', () => {
    const html = render(true)
    const checkbox = html.match(/<input[^>]*id="do-not-deploy-global-prompts"[^>]*>/)?.[0]
    expect(checkbox).toContain('type="checkbox"')
    expect(checkbox).toContain('checked=""')
    expect(html).toContain('for="do-not-deploy-global-prompts"')
    expect(html.indexOf('Do Not Deploy Global Prompts')).toBeLessThan(html.indexOf('Настроить все'))
  })

  it('reflects the option and says only MCP is configured while it is on', () => {
    expect(render(false)).not.toMatch(/id="do-not-deploy-global-prompts"[^>]*checked=""/)
    expect(render(false)).not.toContain('only the Duet MCP server is')
    expect(render(true)).toContain('only the Duet MCP server is')
  })
})
