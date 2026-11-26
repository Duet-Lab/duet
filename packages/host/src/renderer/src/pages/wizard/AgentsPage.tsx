/*
 * Step 5: configure all detected AI clients. Missing clients are informational.
 *
 * The page keeps no copy of the status and never detects on its own: main owns the status
 * (core/host-sync.ts) and App passes it down. The "Check" button is the only way to see
 * client edits made outside Host.
 *
 * The "Do Not Deploy Global Prompts" checkbox only saves the option (shared settings.json);
 * clients change on the next configure ("Настроить все", startup or post-deploy), because a
 * prompt change reaches every running session.
 */
import { useState } from 'react'
import { Button } from '@renderer/components/ui/button'
import {
  Bot,
  CheckCircle,
  AlertTriangle,
  XCircle,
  SkipForward,
  Settings2,
  Loader2,
  RefreshCw,
  Wrench,
  ExternalLink
} from 'lucide-react'
import type { AgentInfo, AgentIssue } from '../../../../preload/index.d'

interface WizardAgentsPageProps {
  /** Status stored by main; null until Host has determined it. */
  agents: AgentInfo[] | null
  /** The "Do Not Deploy Global Prompts" option from AppState. */
  doNotDeployGlobalPrompts: boolean
}

export function WizardAgentsPage({
  agents,
  doNotDeployGlobalPrompts
}: WizardAgentsPageProps): React.ReactElement {
  const [configuring, setConfiguring] = useState(false)
  const [checking, setChecking] = useState(false)
  const [savingOption, setSavingOption] = useState(false)
  const [optionError, setOptionError] = useState<string | null>(null)

  // The checkbox follows AppState: main pushes the saved value back after the write.
  const handleOptionChange = async (value: boolean): Promise<void> => {
    setSavingOption(true)
    setOptionError(null)
    try {
      await window.api.setDoNotDeployGlobalPrompts(value)
    } catch (e) {
      setOptionError(e instanceof Error ? e.message : String(e))
    } finally {
      setSavingOption(false)
    }
  }

  // Each action updates the status in main, which pushes the new status back through App.
  const handleConfigure = async (): Promise<void> => {
    setConfiguring(true)
    try {
      await window.api.configureAgents()
    } catch (e) {
      console.error('Configure failed:', e)
    } finally {
      setConfiguring(false)
    }
  }

  const handleCheck = async (): Promise<void> => {
    setChecking(true)
    try {
      await window.api.refreshAgents()
    } catch (e) {
      console.error('Agent check failed:', e)
    } finally {
      setChecking(false)
    }
  }

  const handleFixIssue = async (agentId: string, issue: AgentIssue): Promise<void> => {
    try {
      await window.api.fixAgentIssue(agentId, issue.reason_code)
    } catch (e) {
      console.error('Fix issue failed:', e)
    }
  }

  const hasFoundAgents = (agents ?? []).some((a) => a.status !== 'not_found')

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-semibold text-foreground flex items-center gap-2">
          <Bot size={24} />
          AI Агенты
        </h2>
        <p className="text-muted-foreground mt-1">
          Обнаружение и конфигурация Claude Code, Codex, Antigravity, Kimi Code, Claude Desktop,
          Posit Assistant
        </p>
      </div>

      <div className="bg-card rounded-xl border border-border p-6 space-y-4">
        {agents === null ? (
          <p className="text-sm text-muted-foreground">
            Status not determined yet. Click &ldquo;Check&rdquo;.
          </p>
        ) : (
          <div className="space-y-3">
            {agents.map((agent) => (
              <AgentCard key={agent.id} agent={agent} onFixIssue={handleFixIssue} />
            ))}
          </div>
        )}

        <div className="flex items-start gap-2">
          <input
            id="do-not-deploy-global-prompts"
            type="checkbox"
            checked={doNotDeployGlobalPrompts}
            onChange={(event) => void handleOptionChange(event.target.checked)}
            disabled={savingOption || configuring}
            className="mt-0.5 h-4 w-4 accent-primary"
          />
          <div className="min-w-0">
            <label
              htmlFor="do-not-deploy-global-prompts"
              className="text-sm font-medium text-foreground"
            >
              Do Not Deploy Global Prompts
            </label>
            <p className="text-xs text-muted-foreground">
              Clients get only the Duet MCP server, and the prompts Duet put into their home folders
              (such as{' '}
              <code className="text-[11px] bg-muted px-1 rounded">~/.gemini/GEMINI.md</code>) are
              removed. A workspace&apos;s own{' '}
              <code className="text-[11px] bg-muted px-1 rounded">system_prompt</code> is
              unaffected. Applied the next time Duet configures the clients: on &ldquo;Настроить
              все&rdquo;, or automatically after a backend deploy and during initial setup at
              startup.
            </p>
            {optionError && (
              <p role="alert" className="text-xs text-red-500 mt-1 break-words">
                Cannot save the option: {optionError}
              </p>
            )}
          </div>
        </div>

        {hasFoundAgents && (
          <Button className="w-full" onClick={handleConfigure} disabled={configuring}>
            {configuring ? (
              <>
                <Loader2 size={16} className="animate-spin" />
                Настраиваю...
              </>
            ) : (
              <>
                <Settings2 size={16} />
                Настроить все
              </>
            )}
          </Button>
        )}

        <Button variant="outline" className="w-full" onClick={handleCheck} disabled={checking}>
          {checking ? (
            <>
              <Loader2 size={16} className="animate-spin" />
              Checking...
            </>
          ) : (
            <>
              <RefreshCw size={16} />
              Check
            </>
          )}
        </Button>
        <p className="text-xs text-muted-foreground">
          The status updates when Duet configures the clients. If you changed or updated a
          client&apos;s settings yourself, click &ldquo;Check&rdquo;.
        </p>
      </div>

      {/* Help */}
      <div className="bg-card rounded-xl border border-border p-6">
        <h3 className="text-sm font-medium text-foreground mb-2">Что настраивается?</h3>
        {doNotDeployGlobalPrompts && (
          <p className="text-xs text-muted-foreground mb-2">
            Do Not Deploy Global Prompts is on: of the items below, only the Duet MCP server is
            configured, and no client gets a platform prompt.
          </p>
        )}
        <ul className="text-xs text-muted-foreground space-y-1">
          <li>
            <strong>Claude Code:</strong> the{' '}
            <code className="text-[11px] bg-muted px-1 rounded">duet-core</code> output style and
            the Duet MCP server. Role-specific behavior is available through skills, not built-in
            custom agents. Restart the session after configuring.
          </li>
          <li>
            <strong>Codex:</strong>{' '}
            <code className="text-[11px] bg-muted px-1 rounded">model_instructions_file</code>{' '}
            (platform session prompt) + Duet MCP server.
          </li>
          <li>
            <strong>Antigravity:</strong>{' '}
            <code className="text-[11px] bg-muted px-1 rounded">GEMINI.md</code> (platform session
            prompt) + Duet MCP server.
          </li>
          <li>
            <strong>Kimi Code:</strong>{' '}
            <code className="text-[11px] bg-muted px-1 rounded">~/.kimi-code/SYSTEM.md</code>{' '}
            (системный промпт: session prompt +{' '}
            <code className="text-[11px] bg-muted px-1 rounded">{'${base_prompt}'}</code>) + MCP
            сервер (duet) в{' '}
            <code className="text-[11px] bg-muted px-1 rounded">~/.kimi-code/mcp.json</code>.
            Кастомные агенты не разливаются.
          </li>
          <li>
            <strong>Claude Desktop:</strong> только MCP сервер (duet) в{' '}
            <code className="text-[11px] bg-muted px-1 rounded">claude_desktop_config.json</code> —
            через stdio-мост{' '}
            <code className="text-[11px] bg-muted px-1 rounded">mcp_stdio_bridge.py</code>, который
            запускается Python из venv Duet. После настройки полностью перезапустите Claude Desktop.
          </li>
          <li>
            <strong>Posit Assistant (Positron):</strong> Duet replaces the entire user-level{' '}
            <code>~/.posit/assistant/AGENTS.md</code>, including any saved notes. In{' '}
            <code>~/.posit/assistant/settings.json</code> it manages only{' '}
            <code>mcpServers.duet</code>.
          </li>
        </ul>
      </div>
    </div>
  )
}

// =============================================================================
// Constants
// =============================================================================

const AGENT_INSTALL_INFO: Record<string, { desc: string; url: string }> = {
  'claude-code': {
    desc: 'Claude Code — AI-ассистент от Anthropic для терминала и IDE.',
    url: 'https://code.claude.com'
  },
  codex: {
    desc: 'Codex — AI-агент от OpenAI для кодирования в терминале.',
    url: 'https://openai.com/codex/'
  },
  antigravity: {
    desc: 'Antigravity — AI-ассистент от Google на базе Gemini для терминала.',
    url: 'https://antigravity.google'
  },
  kimi: {
    desc: 'Kimi Code — AI-агент от Moonshot AI для терминала.',
    url: 'https://www.kimi.com/code/'
  },
  'claude-desktop': {
    desc: 'Claude Desktop — приложение Claude от Anthropic для macOS и Windows.',
    url: 'https://claude.ai/download'
  },
  'posit-assistant': {
    desc: 'Open Posit Assistant in Positron to initialize its configuration directory.',
    url: 'https://positron.posit.co/download.html'
  }
}

// =============================================================================
// Sub-components
// =============================================================================

function AgentCard({
  agent,
  onFixIssue
}: {
  agent: AgentInfo
  onFixIssue: (agentId: string, issue: AgentIssue) => void
}): React.ReactElement {
  const statusIcon = {
    not_found: <SkipForward className="w-5 h-5 text-muted-foreground flex-shrink-0" />,
    needs_setup: <AlertTriangle className="w-5 h-5 text-amber-500 flex-shrink-0" />,
    configured: <CheckCircle className="w-5 h-5 text-green-600 flex-shrink-0" />
  }

  const statusLabel = {
    not_found: agent.id === 'posit-assistant' ? 'Не найден' : 'Не установлен',
    needs_setup: 'Требует настройки',
    configured: agent.version ? `v${agent.version}` : 'Настроен'
  }

  const statusBadgeClass = {
    configured: 'bg-green-100 text-green-700',
    needs_setup: 'bg-amber-100 text-amber-700',
    not_found: 'bg-gray-100 text-gray-600'
  }

  return (
    <div className="flex items-start gap-3 p-4 rounded-lg border border-border bg-background">
      {statusIcon[agent.status]}
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2">
          <span className="font-medium text-sm text-foreground">{agent.name}</span>
          <span className={`text-xs px-2 py-0.5 rounded-full ${statusBadgeClass[agent.status]}`}>
            {statusLabel[agent.status]}
          </span>
        </div>
        <p className="text-xs text-muted-foreground mt-1">{agent.details}</p>

        {/* Checked files */}
        {agent.checkedFiles && agent.checkedFiles.length > 0 && (
          <div className="mt-2 space-y-0.5">
            {agent.checkedFiles.map((f) => (
              <div
                key={f.path}
                className="flex items-center gap-1.5 text-[11px] font-mono text-muted-foreground"
              >
                <span className={f.ok ? 'text-green-600' : 'text-red-400'}>
                  {f.ok ? '\u2713' : '\u2717'}
                </span>
                <span className="truncate">{f.path}</span>
              </div>
            ))}
          </div>
        )}

        {/* Issues with Fix buttons */}
        {agent.issues && agent.issues.length > 0 && (
          <div className="mt-2 space-y-1.5">
            {agent.issues.map((issue) => (
              <div
                key={issue.reason_code}
                className="flex items-center gap-2 p-2 rounded border border-amber-200 bg-amber-50"
              >
                <XCircle className="w-3.5 h-3.5 text-amber-500 flex-shrink-0" />
                <span className="text-xs text-foreground flex-1">{issue.description}</span>
                {issue.fixable && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="h-6 text-[11px] px-2"
                    onClick={() => onFixIssue(agent.id, issue)}
                  >
                    <Wrench size={12} />
                    Fix
                  </Button>
                )}
              </div>
            ))}
          </div>
        )}

        {/* Not found — description + install link */}
        {agent.status === 'not_found' && (
          <div className="mt-2 space-y-1">
            <p className="text-xs text-muted-foreground">{AGENT_INSTALL_INFO[agent.id]?.desc}</p>
            {AGENT_INSTALL_INFO[agent.id]?.url && (
              <a
                href={AGENT_INSTALL_INFO[agent.id].url}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1 text-xs text-blue-600 hover:underline"
              >
                <ExternalLink size={12} />
                Установить
              </a>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
