/*
 * ЧТО: Типы, пересекающие границу IPC (main ↔ renderer).
 * ЗАЧЕМ: Single source of truth. Оба tsconfig (node + web) включают shared/.
 * КТО ИСПОЛЬЗУЕТ: core/, main/, platform/, preload/, renderer/.
 *
 * ПРАВИЛО: Только типы и константы. НЕТ runtime кода.
 */

// =============================================================================
// APP STATE (IPC: app:get-state, app-state-changed)
// =============================================================================

/** Severity level for aggregation across UI layers (page → tab → tray). */
export type Severity = 'error' | 'warning'

/** Unit of problem on a page — rendered via StatusTable, aggregated to PageStatus. */
export interface StatusItem {
  severity: Severity
  message: string
  fixable?: boolean
}

export type AppStatus = 'no_config' | 'path_lost' | 'ready'
export type DeployChannel = 'dev' | 'prod'

/** DEV backend sources: the main clone and the worktrees of ticket branches beside it. */
export interface BackendSources {
  /** `devBackendPath` of this machine, or null. */
  current: string | null
  /** `main` first, then branches; fewer than two means there is nothing to choose. */
  sources: { label: string; path: string }[]
}

export interface AppState {
  status: AppStatus
  duetDataPath: string | null
  duetConfigPath: string | null
  machine: string | null
  /** Shown name: the stored `user_name`, or `Human` when absent or invalid. */
  userName: string
  /** Rule violation of the stored `user_name`, when present but invalid; null otherwise. */
  userNameError: string | null
  /** The "Do Not Deploy Global Prompts" option (`settings.json`); true when absent. */
  doNotDeployGlobalPrompts: boolean
  pathExists: boolean
  deployChannel: DeployChannel
  /** Python interpreter path from machine.json (null if not configured). */
  pythonPath: string | null
  /** Whether devBackendPath is set in machine.json (controls DEV/PROD toggle visibility). */
  hasDevBackendPath: boolean
}

// =============================================================================
// DEPLOY (IPC: deploy:get-status, deploy:start, deploy:status-changed)
// =============================================================================

export type DeployStatus =
  | { state: 'idle' }
  | { state: 'checking' }
  | { state: 'up_to_date'; version: string; warningReason?: string }
  | { state: 'deploying'; message: string }
  | { state: 'deployed'; version: string; warningReason?: string }
  | { state: 'error'; error: string }

// =============================================================================
// PYTHON (IPC: python:detect, python:validate, python:save)
// =============================================================================

export type PythonStatus =
  | { state: 'unknown' }
  | { state: 'detecting' }
  | { state: 'found'; path: string; version: string }
  | { state: 'not_found'; hint: string }
  | { state: 'invalid'; path: string; error: string }

// =============================================================================
// BACKEND (IPC: backend:get-status, backend:start, backend:stop, backend:status-changed)
// =============================================================================

export type BackendStatus =
  | { state: 'stopped' }
  | { state: 'starting'; message: string }
  | { state: 'running'; version: string; uptime: number }
  | { state: 'stopping' }
  | { state: 'error'; error: string }

// =============================================================================
// APPS (generalized process management)
// =============================================================================

export type ProcessType = 'http' | 'worker' | 'cron'
export type ProcessState = 'stopped' | 'starting' | 'running' | 'stopping' | 'error'

export interface ProcessStatus {
  state: ProcessState
  message?: string
  version?: string
  uptime?: number
  error?: string
}

export interface ProcessInfo {
  id: string
  name: string
  type: ProcessType
  port?: number
}

export interface AppInfo {
  id: string
  name: string
  description: string
  builtin: boolean
  processes: ProcessInfo[]
}

// =============================================================================
// AI AGENTS (IPC: agents:detect, agents:configure, agents:fix-issue)
// =============================================================================

export type AgentStatus = 'not_found' | 'needs_setup' | 'configured'

export interface AgentCheckedFile {
  path: string
  ok: boolean
}

/** Actionable issue on an AI agent (e.g. additionalDirectories in Claude Code settings). */
export interface AgentIssue {
  reason_code: string
  description: string
  /** Whether the issue can be auto-fixed via agents:fix-issue IPC. */
  fixable: boolean
}

export interface AgentInfo {
  id: string
  name: string
  status: AgentStatus
  details: string
  version?: string
  checkedFiles?: AgentCheckedFile[]
  issues?: AgentIssue[]
}

// =============================================================================
// INSTRUCTIONS (IPC: instructions:merge, instructions:get-errors)
// =============================================================================

export interface InstructionsError {
  path: string
  reason_code: string
  description: string
}

/**
 * Result shape returned by Backend POST /merge-duet-instructions.
 *
 * Backend writes one platform session prompt, without role-specific outputs.
 */
export interface InstructionsMergeResult {
  status: 'ok' | 'error'
  output_style: string | null
  errors: InstructionsError[]
}

// =============================================================================
// ROOT WORKSPACES (IPC: root-workspaces:get, root-workspaces:save, root-workspaces:scan)
// =============================================================================

/** Entry returned by root-workspaces:get — raw alias for storage, resolved path for display. */
export interface RootWorkspaceEntry {
  /** Raw value from settings.json — @alias, @alias/subpath, or absolute path. Use for save/remove. */
  raw: string
  /** Resolved absolute path (alias looked up in machine config). Use for display. */
  resolved: string
  /** Whether this is the meta workspace: `meta: true` in its context.json manifest (e.g. !БАЗА). */
  isMeta: boolean
  /**
   * True iff `raw` references an `@alias` that doesn't exist in this machine's config — folder
   * cannot be located until the alias is registered. Migration walk skips these (raises a
   * warning); UI shows a "missing alias" affordance.
   */
  unresolved?: boolean
}

export interface ScanError {
  path: string
  reason_code: string
  description: string
  manifest_path?: string
}

export interface ScanResult {
  status: string
  entities_count: number
  duration_ms?: number
  errors: ScanError[]
}

// =============================================================================
// WORKSPACES (registry from DuetData/data/workspaces.json, same payload as GET /workspaces)
// =============================================================================

export interface WorkspaceEntity {
  id: string
  /** Always `"workspace"`. */
  type: string
  /** From the `name` field of the workspace's INDEX.md frontmatter. */
  name: string
  /** From the `icon` field of the INDEX.md frontmatter. */
  icon: string | null
  path: string
  absolute_path: string | null
  parent_id: string | null
  /** True for the meta workspace (e.g. !БАЗА). */
  meta?: boolean
  description?: string | null
  git_repos?: Record<string, string> | null
  reference_repos?: Record<string, string> | null
  /** `ticket-code` as written in INDEX.md frontmatter (`"DUE"`, `"inherit"`), or null. */
  ticket_code?: string | null
}

export interface WorkspacesCache {
  workspaces: WorkspaceEntity[]
}

// =============================================================================
// SCHEMA MIGRATIONS (IPC: migrations:get-status)
// =============================================================================

/** Critical migration error — blocks backend spawn. */
export interface MigrationCriticalError {
  file: 'pointer' | 'settings' | 'machine'
  path: string
  reason_code: 'future_version' | 'invalid_json' | 'read_failed'
  description: string
}

/** Per-workspace migration error — all surface as red on DuetPathsPage; backend skips affected workspaces but otherwise starts. */
export interface MigrationWorkspaceError {
  path: string
  root_workspace_path: string
  reason_code: 'future_version' | 'invalid_json' | 'migration_failed' | 'unresolved_alias'
  description: string
}

export interface MigrationResult {
  critical: MigrationCriticalError | null
  workspaceErrors: MigrationWorkspaceError[]
  migratedCount: number
}
