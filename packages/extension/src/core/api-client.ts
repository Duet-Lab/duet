/**
 * HTTP client for Duet Python backend.
 *
 * All methods throw on network/HTTP errors.
 * Caller is responsible for error handling.
 */

export interface HealthResponse {
    status: 'ok';
    version: string;
    uptime_seconds: number;
}

export interface StopResponse {
    status: 'stopping';
}

export interface TimestampResponse {
    timestamp: string;
}

export interface DuetDataPathResponse {
    path: string;
}

/**
 * One workspace of the registry (`GET /workspaces`): a folder with a manifest.
 * `name`, `icon` and `ticket_code` come from the frontmatter of its `INDEX.md`.
 */
export interface WorkspaceEntity {
    id: string;
    type: 'workspace';
    name: string;
    icon: string | null;
    path: string;
    absolute_path: string | null;
    parent_id: string | null;
    meta: boolean;
    description?: string | null;
    git_repos: Record<string, string> | null;
    reference_repos?: Record<string, string> | null;
    /**
     * `ticket-code` of its `INDEX.md` as written: its own code (`"DUE"`),
     * `"inherit"` — the tickets of the nearest ancestor with a code of its own
     * (`core/workspaces.ts:ticketsWorkspaceOf`) — or null: no tickets.
     */
    // eslint-disable-next-line @typescript-eslint/naming-convention
    ticket_code: string | null;
}

export interface WorkspacesResponse {
    workspaces: WorkspaceEntity[];
}

export interface DeployInstructionsResponse {
    mode?: 'legacy' | 'agent';
    notes?: string[];
    status: 'ok' | 'unknown';
    reason?: string;
    deployed?: Record<string, string[]>;
    warnings?: string[];
    /** Symlinks in the workspace folder that the deploy refused to follow. */
    errors?: string[];
}

export interface ScanResponse {
    status: 'completed' | 'skipped';
    reason?: string;
    entities_count?: number;
    duration_ms?: number;
}

/** Answer of `POST /tickets/{action}`: see `core/intents/ticketService.ts`. */
export interface TicketActionResponse {
    text: string;
    // eslint-disable-next-line @typescript-eslint/naming-convention
    is_error: boolean;
    tickets: { number: string; name: string; shelf: string; folder: string }[];
}

export interface ApiError {
    error: string;
    code: string;
}

export class DuetApiClient {
    constructor(private readonly baseUrl: string) {}

    async health(timeoutMs: number = 2000): Promise<HealthResponse> {
        return this.get('/health', timeoutMs);
    }

    /**
     * Safely parse error response. Handles non-JSON responses (HTML, plain text).
     */
    private async parseErrorResponse(response: Response): Promise<string> {
        const text = await response.text();

        // Try to parse as JSON
        try {
            const json = JSON.parse(text) as ApiError;
            if (json.error) {
                return `${json.error} (${json.code || 'UNKNOWN'})`;
            }
        } catch {
            // Not JSON, use text
        }

        // Fallback: use raw text (truncated) + status
        const truncated = text.length > 200 ? text.substring(0, 200) + '...' : text;
        return `${response.status} ${response.statusText}: ${truncated}`;
    }

    async stop(): Promise<StopResponse> {
        return this.post('/stop');
    }

    async timestamp(): Promise<TimestampResponse> {
        return this.get('/timestamp');
    }

    async duetDataPath(): Promise<DuetDataPathResponse> {
        return this.get('/duet-data-path');
    }

    async workspaces(): Promise<WorkspacesResponse> {
        return this.get('/workspaces');
    }

    async scan(): Promise<ScanResponse> {
        return this.post('/scan', 30000); // scan can take time
    }

    /**
     * Deploy the instruction components (skills / system_prompt / mcp_servers) of the workspace
     * of the first path into its Drive folder; the other paths take no part.
     * Idempotent — safe to call on every open of a window.
     */
    async deployInstructions(workspacePaths: string[]): Promise<DeployInstructionsResponse> {
        return this.postJson('/deploy-instructions', { workspace_paths: workspacePaths });
    }

    /**
     * Run a ticket action on the server: `new_ticket`, `move_ticket`,
     * `edit_ticket` or `tickets`, with that action's arguments. A refused
     * action is not an HTTP error: it comes back with `is_error: true`.
     */
    async ticketAction(action: string, args: Record<string, unknown>): Promise<TicketActionResponse> {
        // Ticket folders lie on a cloud drive; the server itself gives up on a stalled one
        return this.postJson(`/tickets/${action}`, args, 60000);
    }

    private async get<T>(path: string, timeoutMs: number = 10000): Promise<T> {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

        try {
            const response = await fetch(`${this.baseUrl}${path}`, {
                method: 'GET',
                signal: controller.signal,
            });

            if (!response.ok) {
                const errorMsg = await this.parseErrorResponse(response);
                throw new Error(`API error: ${errorMsg}`);
            }

            return await response.json() as T;
        } finally {
            clearTimeout(timeoutId);
        }
    }

    private async post<T>(path: string, timeoutMs: number = 10000): Promise<T> {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

        try {
            const response = await fetch(`${this.baseUrl}${path}`, {
                method: 'POST',
                signal: controller.signal,
            });

            if (!response.ok) {
                const errorMsg = await this.parseErrorResponse(response);
                throw new Error(`API error: ${errorMsg}`);
            }

            return await response.json() as T;
        } finally {
            clearTimeout(timeoutId);
        }
    }

    private async postJson<T>(path: string, body: unknown, timeoutMs: number = 10000): Promise<T> {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

        try {
            const response = await fetch(`${this.baseUrl}${path}`, {
                method: 'POST',
                // eslint-disable-next-line @typescript-eslint/naming-convention
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
                signal: controller.signal,
            });

            if (!response.ok) {
                const errorMsg = await this.parseErrorResponse(response);
                throw new Error(`API error: ${errorMsg}`);
            }

            return await response.json() as T;
        } finally {
            clearTimeout(timeoutId);
        }
    }
}
