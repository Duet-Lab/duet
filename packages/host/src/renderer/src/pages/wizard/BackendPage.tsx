/*
 * Шаг 2: Backend — деплой через `duet backend deploy` + переключатель DEV/PROD.
 * Перенос логики компонентов секции из InstallPage.
 */
import { useState, useEffect, useRef } from 'react'
import { Button } from '@renderer/components/ui/button'
import { Package, Download, Loader2, Code, CheckCircle, AlertTriangle } from 'lucide-react'
import type {
  AppState,
  BackendSources,
  DeployStatus,
  DeployChannel
} from '../../../../preload/index.d'
import type { PageStatus } from '../../../../core/wizard-status'
import { isListed, showSourceChoice } from '../../../../shared/backend-source-choice'

interface BackendPageProps {
  appState: AppState
  onStatusChange: (status: PageStatus) => void
}

export function BackendPage({ appState, onStatusChange }: BackendPageProps): React.ReactElement {
  const [deployStatus, setDeployStatus] = useState<DeployStatus>({ state: 'idle' })
  // Each line keeps the number it arrived with: the key of its row.
  const [logs, setLogs] = useState<{ id: number; text: string }[]>([])
  const nextLogIdRef = useRef(0)
  const logRef = useRef<HTMLDivElement>(null)

  const isReady = appState.status === 'ready'

  useEffect(() => {
    if (!window.api) return
    window.api.getDeployStatus().then(setDeployStatus).catch(console.error)

    const unsubStatus = window.api.onDeployStatusChanged((status) => {
      setDeployStatus(status)
      const deployed = status.state === 'deployed'
      const hasWarning = deployed && 'warningReason' in status && !!status.warningReason
      onStatusChange(deployed ? (hasWarning ? 'warning' : 'ok') : null)
    })
    const unsubLog = window.api.onDeployLog((message) => {
      // The number is taken here: an updater must be pure (Strict Mode may call it twice).
      const id = nextLogIdRef.current++
      setLogs((prev) => [...prev, { id, text: message }])
    })
    return () => {
      unsubStatus()
      unsubLog()
    }
  }, []) // eslint-disable-line @eslint-react/exhaustive-deps

  // Re-fetch deploy status when channel changes (warningReason depends on channel)
  useEffect(() => {
    if (!window.api) return
    window.api.getDeployStatus().then(setDeployStatus).catch(console.error)
  }, [appState.deployChannel])

  // Set initial status and update on deploy status change
  useEffect(() => {
    const deployed = deployStatus.state === 'deployed'
    if (deployed) {
      const hasWarning = 'warningReason' in deployStatus && !!deployStatus.warningReason
      onStatusChange(hasWarning ? 'warning' : 'ok')
    }
  }, [deployStatus]) // eslint-disable-line @eslint-react/exhaustive-deps

  // Auto-scroll log
  useEffect(() => {
    if (logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight
    }
  }, [logs])

  const [backendSources, setBackendSources] = useState<BackendSources | null>(null)

  // DEV source choice: re-read when the channel changes, the list depends on DuetData/repos
  const devChannel = appState.deployChannel === 'dev'
  useEffect(() => {
    if (!devChannel) return
    window.api
      .getBackendSources()
      .then(setBackendSources)
      .catch((e) => console.error('Failed to list backend sources:', e))
  }, [devChannel])

  const handleSourceChange = async (path: string): Promise<void> => {
    try {
      await window.api.setDevBackendPath(path)
      setBackendSources(await window.api.getBackendSources())
    } catch (e) {
      console.error('Failed to set backend source:', e)
    }
  }

  const handleChannelChange = async (channel: DeployChannel): Promise<void> => {
    try {
      await window.api.setDeployChannel(channel)
    } catch (e) {
      console.error('Failed to set deploy channel:', e)
    }
  }

  const handleDeploy = async (): Promise<void> => {
    setLogs([])
    try {
      await window.api.startDeploy()
    } catch (e) {
      console.error('Deploy failed:', e)
    }
  }

  const isDeploying = deployStatus.state === 'deploying'
  const isDeployed = deployStatus.state === 'deployed'
  const isDev = appState.deployChannel === 'dev'

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-semibold text-foreground flex items-center gap-2">
          <Package size={24} />
          Backend
        </h2>
        <p className="text-muted-foreground mt-1">Деплой Python HTTP API + MCP в DuetData</p>
      </div>

      {!isReady && (
        <div className="bg-card rounded-xl border border-border p-6">
          <p className="text-sm text-muted-foreground">Сначала настройте DuetData (шаг 1).</p>
        </div>
      )}

      {isReady && (
        <div className="bg-card rounded-xl border border-border p-6 space-y-4">
          {/* Header with channel toggle */}
          <div className="flex items-center justify-between">
            <h3 className="text-lg font-medium text-foreground">Компоненты</h3>
            {appState.hasDevBackendPath && (
              <ChannelToggle channel={appState.deployChannel} onChange={handleChannelChange} />
            )}
          </div>

          {/* DEV banner */}
          {isDev && (
            <div className="flex items-start gap-3 p-3 rounded-lg border border-amber-500/50 bg-amber-500/10">
              <Code className="w-5 h-5 text-amber-500 flex-shrink-0 mt-0.5" />
              <div className="text-xs text-muted-foreground">
                <span className="font-medium text-amber-500">DEV</span> — источник из репозитория
                {backendSources && showSourceChoice(backendSources) && (
                  <div className="mt-2 flex items-center gap-2">
                    <span>Ветка:</span>
                    <select
                      className="rounded border border-border bg-background px-2 py-1 text-xs text-foreground"
                      value={backendSources.current ?? ''}
                      onChange={(e) => void handleSourceChange(e.target.value)}
                    >
                      {backendSources.current && !isListed(backendSources) && (
                        <option value={backendSources.current} disabled>
                          выбранная ветка удалена
                        </option>
                      )}
                      {backendSources.sources.map((s) => (
                        <option key={s.path} value={s.path}>
                          {s.label}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
              </div>
            </div>
          )}

          {/* Status */}
          <div className="flex items-center gap-3 p-3 rounded-lg border border-border bg-background">
            {isDeployed ? (
              <CheckCircle className="w-5 h-5 text-green-600 flex-shrink-0" />
            ) : (
              <AlertTriangle className="w-5 h-5 text-amber-500 flex-shrink-0" />
            )}
            <div>
              <div className="font-medium text-sm text-foreground">Backend</div>
              <div className="text-xs text-muted-foreground">Python HTTP API + MCP</div>
            </div>
          </div>

          {/* Installed version */}
          {deployStatus.state === 'deployed' && (
            <p className="text-sm text-muted-foreground">Версия: {deployStatus.version}</p>
          )}

          {/* Deploy warning */}
          {'warningReason' in deployStatus && deployStatus.warningReason && (
            <div className="flex items-start gap-3 p-3 rounded-lg border border-amber-200 bg-amber-50">
              <AlertTriangle className="w-5 h-5 text-amber-500 flex-shrink-0 mt-0.5" />
              <p className="text-sm text-foreground">{deployStatus.warningReason}</p>
            </div>
          )}

          {/* Deploy button */}
          <Button className="w-full" disabled={isDeploying} onClick={handleDeploy}>
            {isDeploying ? (
              <>
                <Loader2 size={16} className="animate-spin" />
                Устанавливаю...
              </>
            ) : isDeployed ? (
              <>
                <Download size={16} />
                Переустановить
              </>
            ) : (
              <>
                <Download size={16} />
                Установить
              </>
            )}
          </Button>

          {deployStatus.state === 'error' && (
            <p className="text-sm text-red-500">{deployStatus.error}</p>
          )}
        </div>
      )}

      {/* Log */}
      {logs.length > 0 && (
        <div className="bg-card rounded-xl border border-border p-6">
          <h3 className="text-lg font-medium text-foreground mb-3">Лог</h3>
          <div
            ref={logRef}
            className="bg-background rounded-lg border border-border p-3 max-h-48 overflow-y-auto font-mono text-xs text-muted-foreground space-y-0.5"
          >
            {logs.map((line) => (
              <div key={line.id}>{line.text}</div>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

// =============================================================================
// Sub-components
// =============================================================================

function ChannelToggle({
  channel,
  onChange
}: {
  channel: DeployChannel
  onChange: (channel: DeployChannel) => void
}): React.ReactElement {
  const isDev = channel === 'dev'
  return (
    <button
      type="button"
      onClick={() => onChange(isDev ? 'prod' : 'dev')}
      className={`px-3 py-1 text-xs font-medium rounded-full border transition-colors
        ${
          isDev
            ? 'border-amber-500/50 bg-amber-500/10 text-amber-500 hover:bg-amber-500/20'
            : 'border-border bg-background text-muted-foreground hover:bg-muted'
        }`}
    >
      {isDev ? 'DEV' : 'PROD'}
    </button>
  )
}
