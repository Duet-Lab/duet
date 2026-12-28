/*
 * Шаг 1: Duet: пути — DuetData, DuetConfig, имя машины, корневые воркспейсы.
 *
 * Четыре секции на одной странице: folder picker для DuetData, folder picker для DuetConfig,
 * text input для имени машины, список корневых воркспейсов (add/remove/reorder/set-meta).
 *
 * Status:
 * - 'ok' когда три базовых пути настроены и schema-migration не нашёл ошибок (warning'ов нет).
 * - 'warning' если есть per-workspace migration warning (воркспейс с future-version manifest и т.п.).
 * - 'error' если schema-migration нашёл critical (settings/machine future-version) — backend
 *   тогда не запускается.
 *
 * Корневой воркспейс — top-level папка из `root_workspace_folders` settings.json. Один из них
 * может быть помечен `meta: true` (например `!БАЗА`), это показывается короной в списке.
 */
import { useState, useEffect } from 'react'
import { Button } from '@renderer/components/ui/button'
import {
  FolderOpen,
  CheckCircle,
  AlertTriangle,
  MapPin,
  Plus,
  Trash2,
  GripVertical,
  Crown
} from 'lucide-react'
import type {
  AppState,
  RootWorkspaceEntry,
  MigrationCriticalError,
  MigrationResult
} from '../../../../preload/index.d'
import type { PageStatus } from '../../../../core/wizard-status'

function criticalBannerTitle(err: MigrationCriticalError): string {
  if (err.reason_code === 'future_version') return 'Конфиг Duet создан в более новой версии'
  if (err.file === 'pointer') return 'Pointer-файл Duet повреждён'
  if (err.file === 'settings') return 'Файл settings.json повреждён'
  return 'Файл machine config повреждён'
}

function criticalBannerHint(err: MigrationCriticalError): string {
  if (err.reason_code === 'future_version') {
    return 'Backend не запускается. Обновите Duet до версии, поддерживающей этот формат.'
  }
  if (err.file === 'pointer') {
    return 'Backend не запускается. Восстановите ~/.org.ve68.duet из backup или удалите файл — Host начнёт onboarding с нуля.'
  }
  return 'Backend не запускается, пока файл не будет восстановлен или удалён вручную.'
}

interface DuetPathsPageProps {
  appState: AppState
  onStatusChange: (status: PageStatus) => void
}

export function DuetPathsPage({
  appState,
  onStatusChange
}: DuetPathsPageProps): React.ReactElement {
  const dataPath = appState.duetDataPath
  const configPath = appState.duetConfigPath
  const [machine, setMachine] = useState(appState.machine ?? '')
  const [machineError, setMachineError] = useState(false)
  const [userName, setUserName] = useState(appState.userName)
  const [userNameError, setUserNameError] = useState<string | null>(null)
  const [savingUserName, setSavingUserName] = useState(false)

  // A user name saved elsewhere replaces the field's value, adjusted during render
  // (https://react.dev/learn/you-might-not-need-an-effect#adjusting-some-state-when-a-prop-changes).
  const [shownUserName, setShownUserName] = useState(appState.userName)
  if (appState.userName !== shownUserName) {
    setShownUserName(appState.userName)
    setUserName(appState.userName)
  }
  const [rootWorkspaces, setRootWorkspaces] = useState<RootWorkspaceEntry[]>([])
  const [folderError, setFolderError] = useState<string | null>(null)
  const [migrationStatus, setMigrationStatus] = useState<MigrationResult | null>(null)

  /**
   * Нормализация для dedup в UI. Должна совпадать с core/root-workspaces.ts:normalizePath.
   * Дублируется здесь только потому что renderer не импортит core напрямую.
   */
  const normalizePathForCompare = (p: string): string => p.replace(/[\\/]+$/, '').normalize('NFC')

  // Load root workspaces and migration status on mount
  useEffect(() => {
    if (!window.api) return
    Promise.all([window.api.getRootWorkspaceFolders(), window.api.getMigrationStatus()])
      .then(([folders, mig]) => {
        setRootWorkspaces(folders)
        setMigrationStatus(mig)
      })
      .catch(console.error)
  }, [])

  // Derive status whenever inputs change (paths from props, migration from local state).
  // Critical migration → 'error'. Per-workspace errors also → 'error' (data corruption).
  useEffect(() => {
    if (migrationStatus?.critical) {
      onStatusChange('error')
      return
    }
    if (!appState.duetDataPath || !appState.duetConfigPath || !appState.machine) {
      onStatusChange(null)
      return
    }
    onStatusChange((migrationStatus?.workspaceErrors?.length ?? 0) > 0 ? 'error' : 'ok')
  }, [
    appState.duetDataPath,
    appState.duetConfigPath,
    appState.machine,
    migrationStatus,
    onStatusChange
  ])

  // Корневые воркспейсы
  // Принцип: persist первым, UI обновляем только после успешной записи.
  // Иначе на ошибке записи UI и диск разойдутся.
  const handleAddFolder = async (): Promise<void> => {
    setFolderError(null)
    const selected = await window.api.selectFolder()
    if (!selected) return
    const selectedNorm = normalizePathForCompare(selected)
    if (rootWorkspaces.some((f) => normalizePathForCompare(f.resolved) === selectedNorm)) return
    try {
      // Host creates the workspace files (INDEX.md + context.json) in a folder without a
      // manifest, creates @alias in {machine}.json, appends to settings.json, and runs
      // schema-migration over the new folder. A failed write throws: the root is not added.
      // settings.json is shared across machines — must contain @aliases, not absolute paths.
      const updated = await window.api.addRootWorkspaceFolder(selected)
      setRootWorkspaces(updated)
      const mig = await window.api.getMigrationStatus()
      setMigrationStatus(mig)
    } catch (e) {
      setFolderError(`Не удалось добавить папку: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const handleRemoveFolder = async (index: number): Promise<void> => {
    setFolderError(null)
    const updated = rootWorkspaces.filter((_, i) => i !== index)
    try {
      await window.api.saveRootWorkspaceFolders(updated.map((f) => f.raw))
      // Re-fetch — Host enforces meta-invariant on save (new pos 0 may have become meta).
      const refreshed = await window.api.getRootWorkspaceFolders()
      setRootWorkspaces(refreshed)
    } catch (e) {
      setFolderError(`Не удалось удалить папку: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  // Drag-and-drop reordering
  const [dragIndex, setDragIndex] = useState<number | null>(null)
  const [dragOverIndex, setDragOverIndex] = useState<number | null>(null)

  const handleDragStart = (e: React.DragEvent, index: number): void => {
    e.dataTransfer.effectAllowed = 'move'
    setDragIndex(index)
  }

  const handleDragOver = (e: React.DragEvent, index: number): void => {
    e.preventDefault()
    if (dragOverIndex !== index) setDragOverIndex(index)
  }

  const handleDrop = async (targetIndex: number): Promise<void> => {
    setFolderError(null)
    if (dragIndex === null || dragIndex === targetIndex) {
      setDragIndex(null)
      setDragOverIndex(null)
      return
    }
    const updated = [...rootWorkspaces]
    const [moved] = updated.splice(dragIndex, 1)
    updated.splice(targetIndex, 0, moved)
    setDragIndex(null)
    setDragOverIndex(null)
    try {
      await window.api.saveRootWorkspaceFolders(updated.map((f) => f.raw))
      // Re-fetch — Host enforces meta-invariant on save (drag-to-position-0 swaps meta).
      const refreshed = await window.api.getRootWorkspaceFolders()
      setRootWorkspaces(refreshed)
    } catch (e) {
      setFolderError(`Не удалось переупорядочить: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const handleDragEnd = (): void => {
    setDragIndex(null)
    setDragOverIndex(null)
  }

  // DuetData
  const handleSelectData = async (): Promise<void> => {
    const selected = await window.api.selectFolder(dataPath ?? undefined)
    if (!selected) return
    await window.api.savePointer({ duetDataPath: selected })
    const mig = await window.api.getMigrationStatus()
    setMigrationStatus(mig)
  }

  const handleOpenData = (): void => {
    if (dataPath) window.api.openPath(dataPath)
  }

  // DuetConfig
  const handleSelectConfig = async (): Promise<void> => {
    const selected = await window.api.selectFolder(configPath ?? undefined)
    if (!selected) return
    await window.api.savePointer({ duetConfigPath: selected })
    const mig = await window.api.getMigrationStatus()
    setMigrationStatus(mig)
  }

  const handleOpenConfig = (): void => {
    if (configPath) window.api.openPath(configPath)
  }

  // Machine
  const handleMachineSave = async (): Promise<void> => {
    const trimmed = machine.trim()
    if (!trimmed) {
      setMachineError(true)
      return
    }
    if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]*$/.test(trimmed) || trimmed.length > 64) {
      setMachineError(true)
      return
    }
    setMachineError(false)
    await window.api.savePointer({ machine: trimmed })
    const mig = await window.api.getMigrationStatus()
    setMigrationStatus(mig)
  }

  // Blur fires on every focus change, so an unchanged valid name is not rewritten.
  // A stored value that breaks the rule is shown as Human with an error, and saving
  // that Human is exactly the repair, so the shortcut applies only without an error.
  const handleUserNameSave = async (): Promise<void> => {
    if (savingUserName) return
    if (userName === appState.userName && !appState.userNameError) return
    setSavingUserName(true)
    setUserNameError(null)
    try {
      const saved = await window.api.setUserName(userName)
      setUserName(saved.userName)
    } catch (error) {
      setUserNameError(error instanceof Error ? error.message : String(error))
    } finally {
      setSavingUserName(false)
    }
  }

  const handleMachineKeyDown = (e: React.KeyboardEvent): void => {
    if (e.key === 'Enter') {
      void handleMachineSave()
    }
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-2xl font-semibold text-foreground flex items-center gap-2">
          <MapPin size={24} />
          Duet: пути
        </h2>
        <p className="text-muted-foreground mt-1">
          Локальные данные, облачная конфигурация и имя машины
        </p>
      </div>

      {/* Migration critical error — blocks backend. Title and recovery hint branch on
          reason_code so user gets the right action: "update Duet" for future-version vs
          "repair file" for invalid_json/read_failed (review issue 7). */}
      {migrationStatus?.critical && (
        <div className="rounded-xl border border-red-500/50 bg-red-500/5 p-4 flex items-start gap-3">
          <AlertTriangle className="w-5 h-5 text-red-500 flex-shrink-0 mt-0.5" />
          <div className="flex-1 min-w-0">
            <div className="font-medium text-red-600">
              {criticalBannerTitle(migrationStatus.critical)}
            </div>
            <p className="text-sm text-red-600/80 mt-1 break-words">
              {migrationStatus.critical.description}
            </p>
            <p className="text-xs text-muted-foreground mt-2 break-all">
              {migrationStatus.critical.path}
            </p>
            <p className="text-xs text-muted-foreground mt-2">
              {criticalBannerHint(migrationStatus.critical)}
            </p>
          </div>
        </div>
      )}

      <div className="bg-card rounded-xl border border-border p-6 space-y-4">
        {/* DuetData */}
        <div className="flex items-start gap-3 p-4 rounded-lg border border-border bg-background">
          <div className="flex-shrink-0 mt-0.5">
            {dataPath ? (
              <CheckCircle className="w-5 h-5 text-green-600" />
            ) : (
              <AlertTriangle className="w-5 h-5 text-amber-500" />
            )}
          </div>
          <div className="flex-1 min-w-0">
            <div className="font-medium text-foreground">DuetData</div>
            {!dataPath && (
              <p className="text-xs text-muted-foreground mt-1">
                Локальный кэш: клоны репозиториев, база данных, бэкенд, логи
              </p>
            )}
            {dataPath && <p className="text-sm text-green-600 mt-1 break-all">{dataPath}</p>}
            <div className="flex gap-2 mt-3">
              <Button
                variant={dataPath ? 'outline' : 'default'}
                size="sm"
                onClick={handleSelectData}
              >
                <FolderOpen size={16} />
                {dataPath ? 'Изменить' : 'Выбрать'}
              </Button>
              {dataPath && (
                <Button variant="outline" size="sm" onClick={handleOpenData}>
                  Открыть
                </Button>
              )}
            </div>
          </div>
        </div>

        {/* DuetConfig */}
        <div className="flex items-start gap-3 p-4 rounded-lg border border-border bg-background">
          <div className="flex-shrink-0 mt-0.5">
            {configPath ? (
              <CheckCircle className="w-5 h-5 text-green-600" />
            ) : (
              <AlertTriangle className="w-5 h-5 text-amber-500" />
            )}
          </div>
          <div className="flex-1 min-w-0">
            <div className="font-medium text-foreground">DuetConfig</div>
            {!configPath && (
              <p className="text-xs text-muted-foreground mt-1">
                Конфигурация в облаке (settings, aliases)
              </p>
            )}
            {configPath && <p className="text-sm text-green-600 mt-1 break-all">{configPath}</p>}
            <div className="flex gap-2 mt-3">
              <Button
                variant={configPath ? 'outline' : 'default'}
                size="sm"
                onClick={handleSelectConfig}
              >
                <FolderOpen size={16} />
                {configPath ? 'Изменить' : 'Выбрать'}
              </Button>
              {configPath && (
                <Button variant="outline" size="sm" onClick={handleOpenConfig}>
                  Открыть
                </Button>
              )}
            </div>
          </div>
        </div>

        {/* Machine name */}
        <div className="flex items-start gap-3 p-4 rounded-lg border border-border bg-background">
          <div className="flex-shrink-0 mt-0.5">
            {appState.machine ? (
              <CheckCircle className="w-5 h-5 text-green-600" />
            ) : (
              <AlertTriangle className="w-5 h-5 text-amber-500" />
            )}
          </div>
          <div className="flex-1 min-w-0">
            <div className="font-medium text-foreground">Машина</div>
            <p className="text-xs text-muted-foreground mt-1 mb-2">
              Уникальный идентификатор (например mac_work, win_home). Определяет какой файл
              конфигурации использовать.
            </p>
            <div className="flex gap-2">
              <input
                type="text"
                value={machine}
                onChange={(e) => {
                  setMachine(e.target.value)
                  if (machineError) setMachineError(false)
                }}
                onBlur={handleMachineSave}
                onKeyDown={handleMachineKeyDown}
                placeholder="mac_work"
                className={`flex-1 px-3 py-1.5 text-sm rounded-md border bg-background text-foreground
                  ${machineError ? 'border-red-500' : 'border-border'}
                  focus:outline-none focus:ring-2 focus:ring-ring`}
              />
            </div>
            {machineError && (
              <p className="text-xs text-red-500 mt-1">
                Латиница, цифры, дефисы, подчёркивания, точки. Начинается с буквы или цифры.
              </p>
            )}
          </div>
        </div>

        {/* User name — saved like the machine name: on Enter and on blur. */}
        <div className="flex items-start gap-3 p-4 rounded-lg border border-border bg-background">
          <div className="flex-shrink-0 mt-0.5">
            <CheckCircle className="w-5 h-5 text-green-600" />
          </div>
          <div className="flex-1 min-w-0">
            <label htmlFor="duet-user-name" className="font-medium text-foreground">
              Пользователь
            </label>
            <p className="text-xs text-muted-foreground mt-1 mb-2">
              Имя, которым вы подписаны в роллах и которое сессии получают из{' '}
              <code className="text-[11px] bg-muted px-1 rounded">orientation</code>. Общее для всех
              машин; по умолчанию Human.
            </p>
            <div className="flex gap-2">
              <input
                id="duet-user-name"
                type="text"
                value={userName}
                onChange={(event) => {
                  setUserName(event.target.value)
                  if (userNameError) setUserNameError(null)
                }}
                onBlur={() => void handleUserNameSave()}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') void handleUserNameSave()
                }}
                disabled={
                  !configPath || !appState.machine || savingUserName || !!migrationStatus?.critical
                }
                aria-invalid={userNameError !== null || appState.userNameError !== null}
                placeholder="Human"
                className={`flex-1 px-3 py-1.5 text-sm rounded-md border bg-background text-foreground
                  ${userNameError || appState.userNameError ? 'border-red-500' : 'border-border'}
                  focus:outline-none focus:ring-2 focus:ring-ring`}
              />
            </div>
            {userNameError && (
              <p role="alert" className="text-xs text-red-500 mt-1 break-words">
                Не удалось сохранить имя: {userNameError}
              </p>
            )}
            {!userNameError && appState.userNameError && (
              <p role="alert" className="text-xs text-red-500 mt-1 break-words">
                Имя в settings.json недопустимо: {appState.userNameError} Введите имя и сохраните.
              </p>
            )}
          </div>
        </div>

        <div className="text-xs text-muted-foreground space-y-1">
          <p>
            <strong>DuetData</strong> — быстрый локальный диск (SSD), не в облачном хранилище.
          </p>
          <p>
            <strong>DuetConfig</strong> — папка в облачном хранилище (Google Drive, iCloud).
            Синхронизируется между машинами.
          </p>
          <p>
            <strong>Машина</strong> — каждая машина имеет свой файл{' '}
            <code className="text-[11px] bg-muted px-1 rounded">{'{machine}.json'}</code> в
            DuetConfig.
          </p>
        </div>
      </div>

      {/* Root Workspaces */}
      <div className="bg-card rounded-xl border border-border p-6 space-y-4">
        <h3 className="text-lg font-medium text-foreground flex items-center gap-2">
          <FolderOpen size={20} />
          Корневые проекты
        </h3>
        <p className="text-xs text-muted-foreground">
          Top-level папки в облачном хранилище — каждая со своим{' '}
          <code className="text-[11px] bg-muted px-1 rounded">context.json</code>. В папке без него
          Host создаст проект:{' '}
          <code className="text-[11px] bg-muted px-1 rounded">context.json</code> и имя папки во{' '}
          <code className="text-[11px] bg-muted px-1 rounded">INDEX.md</code>. Первый в списке —
          мета-проект (системный, например{' '}
          <code className="text-[11px] bg-muted px-1 rounded">Nexus</code>), он отмечен короной;
          чтобы сменить его, перетащите другую папку наверх.
        </p>

        {rootWorkspaces.length === 0 && (
          <p className="text-sm text-muted-foreground">
            Ни одного проекта не добавлено. Добавьте корневые папки проектов из облачного хранилища.
          </p>
        )}

        <div className="space-y-2">
          {rootWorkspaces.map((entry, i) => (
            <div
              key={entry.raw}
              draggable
              onDragStart={(e) => handleDragStart(e, i)}
              onDragOver={(e) => handleDragOver(e, i)}
              onDrop={(e) => {
                e.preventDefault()
                void handleDrop(i)
              }}
              onDragEnd={handleDragEnd}
              className={`flex items-center gap-2 p-3 rounded-lg border bg-background transition-colors
                ${dragOverIndex === i && dragIndex !== i ? 'border-blue-400 bg-blue-500/10' : 'border-border'}
                ${dragIndex === i ? 'opacity-50' : ''}`}
            >
              <GripVertical
                size={16}
                className="text-muted-foreground/50 flex-shrink-0 cursor-grab active:cursor-grabbing"
              />
              {/* Корона — read-only индикатор позиции 0. Меняется только перетаскиванием
                  папки на первую позицию (Host атомарно обновит meta-флаг на диске). */}
              <div
                className="h-6 w-6 flex-shrink-0 flex items-center justify-center"
                title={i === 0 ? 'Мета-проект (первая позиция)' : undefined}
              >
                {i === 0 && <Crown size={14} className="text-amber-500" />}
              </div>
              <div className="flex-1 min-w-0">
                <div className="text-sm font-medium text-foreground">
                  {entry.resolved.split(/[\\/]/).pop()}
                  {i === 0 && (
                    <span className="ml-2 text-[11px] text-amber-600 font-normal">мета-проект</span>
                  )}
                </div>
                <div className="text-xs text-muted-foreground truncate" title={entry.resolved}>
                  {entry.resolved}
                </div>
              </div>
              <Button
                variant="ghost"
                size="icon"
                className="h-8 w-8 flex-shrink-0"
                onClick={() => handleRemoveFolder(i)}
              >
                <Trash2 size={14} className="text-muted-foreground" />
              </Button>
            </div>
          ))}
        </div>

        <Button variant="outline" size="sm" onClick={handleAddFolder}>
          <Plus size={16} />
          Добавить проект
        </Button>

        {folderError && <p className="text-xs text-red-500 break-words">{folderError}</p>}

        {/* Per-project migration errors — все красные (поломка данных) */}
        {migrationStatus && migrationStatus.workspaceErrors.length > 0 && (
          <div className="space-y-1 pt-2 border-t border-border">
            <p className="text-xs font-medium text-red-600">
              Ошибки по проектам ({migrationStatus.workspaceErrors.length})
            </p>
            <ul className="space-y-1">
              {migrationStatus.workspaceErrors.map((err) => (
                <li
                  key={`${err.path}|${err.description}`}
                  className="text-xs text-muted-foreground"
                >
                  <span className="text-red-600">⚠</span> {err.description}
                  <div className="text-[10px] break-all">{err.path}</div>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </div>
  )
}
