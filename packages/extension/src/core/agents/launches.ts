import * as path from 'path';
import { FileSystem } from '../fs';

/**
 * Launch requests of agent chats (DUE069): an agent tile of the chat chooser puts a
 * request into the launches folder of the window's workspace, then opens a new
 * Claude chat tab; the Duet wrapper that the Claude extension runs for that tab
 * takes the request and adds `--agent <name>` to the launch. The plain chat of the
 * card («Обычный чат без агента») publishes a request with no `agent:` line the same
 * way: its tab's wrapper takes it, launches `claude` unchanged and answers
 * `result: no-agent`, so the plain tab never takes the request of a tile pressed
 * right after it.
 *
 * Every state is a file name, and every change of state is a rename made by one
 * owner:
 *
 * | File | State | Made by |
 * |---|---|---|
 * | `.<id>.tmp` | being written | the button |
 * | `<id>.txt` | pending | the button, by a hard link to the temporary file |
 * | `_<id>.txt` | taken | a wrapper, by renaming the pending file |
 * | `_expired_<id>.txt` | expired | the button, by renaming the pending file |
 *
 * Contract shared with `packages/backend/claude_wrapper.py`; see the extension
 * spec, «Agent chats (DUE069)».
 */

/** The number of this format: the request, its transitions and the `result:` lines. The wrapper checks it. */
export const LAUNCH_PROTOCOL = 1;

/** How long a request stays valid after the click; also how long the button waits. */
export const LAUNCH_TTL_SECONDS = 15;

/** How long the button waits for the `result:` line once a wrapper has taken the request at the deadline. */
export const RESULT_GRACE_MS = 2000;

/** How often the button looks for the taken request while it waits. */
export const POLL_MS = 100;

/** Files of requests whose deadline is older than this, in any state, are removed at every press of the button. */
export const CLEANUP_AGE_DAYS = 30;

/** The log the wrapper keeps in the launches folder. */
export const WRAPPER_LOG = 'wrapper.log';

const ID_RE = /^(\d{14})_([0-9a-f]{8})$/;
const FOLDER_MODE = 0o700;
const FILE_MODE = 0o600;

/** `DuetData/workspaces/<workspace name>/chatLaunches/`. */
export function launchesFolder(duetDataPath: string, workspaceName: string): string {
    return path.join(duetDataPath, 'workspaces', workspaceName, 'chatLaunches');
}

/**
 * Why a workspace name cannot name its launches folder, or null when it can.
 * The name is one segment of a path: a separator or a dot folder would put the
 * requests where the wrapper does not look.
 */
export function launchFolderNameProblem(name: string): string | null {
    if (name === '' || name === '.' || name === '..') {
        return 'the name is empty or a dot folder';
    }
    if (/[\\/]/.test(name)) {
        return 'the name contains a path separator';
    }
    if (name.startsWith('.')) {
        return 'the name starts with a dot';
    }
    if (/\p{Cc}/u.test(name)) {
        return 'the name contains a control character';
    }
    return null;
}

/**
 * Why an agent name cannot go into a request, or null when it can: one line,
 * no control characters, and no whitespace at its ends — the button and the
 * wrapper trim the value of a request line (JavaScript's `trim()` set), so such
 * a name would reach `--agent` without it.
 */
export function agentNameProblem(name: string): string | null {
    if (name.trim() === '') {
        return 'the name is empty';
    }
    if (/[\r\n]/.test(name)) {
        return 'the name is not one line';
    }
    if (/\p{Cc}/u.test(name)) {
        return 'the name contains a control character';
    }
    if (name.trim() !== name) {
        return 'the name starts or ends with whitespace, which the request line drops';
    }
    return null;
}

const pad = (value: number, width = 2): string => String(value).padStart(width, '0');

/** UTC `YYYYMMDDHHmmss` of a moment, the seconds truncated. */
export function formatDeadline(utcMs: number): string {
    const d = new Date(utcMs);
    return `${pad(d.getUTCFullYear(), 4)}${pad(d.getUTCMonth() + 1)}${pad(d.getUTCDate())}`
        + `${pad(d.getUTCHours())}${pad(d.getUTCMinutes())}${pad(d.getUTCSeconds())}`;
}

/** The id of a request made at `clickUtcMs`: `<deadline>_<rand>`, the deadline being the click plus the TTL. */
export function requestId(clickUtcMs: number, rand: string): string {
    if (!/^[0-9a-f]{8}$/.test(rand)) {
        throw new Error(`The random part of a request id must be 8 lowercase hex characters: ${rand}`);
    }
    return `${formatDeadline(clickUtcMs + LAUNCH_TTL_SECONDS * 1000)}_${rand}`;
}

/** The deadline of a request id as UTC milliseconds, or null when the text is not an id. */
export function deadlineOf(id: string): number | null {
    const match = ID_RE.exec(id);
    if (!match) {
        return null;
    }
    const d = match[1];
    const ms = Date.UTC(+d.slice(0, 4), +d.slice(4, 6) - 1, +d.slice(6, 8), +d.slice(8, 10), +d.slice(10, 12), +d.slice(12, 14));
    // Date.UTC rolls 20261340… over into the next year; such a text is not a deadline
    return formatDeadline(ms) === d ? ms : null;
}

/** A pending request is valid while the current UTC time, truncated to whole seconds, is not past its deadline. */
export function isExpired(id: string, nowUtcMs: number): boolean {
    const deadline = deadlineOf(id);
    return deadline === null || Math.floor(nowUtcMs / 1000) * 1000 > deadline;
}

export const tempName = (id: string): string => `.${id}.tmp`;
export const pendingName = (id: string): string => `${id}.txt`;
export const takenName = (id: string): string => `_${id}.txt`;
export const expiredName = (id: string): string => `_expired_${id}.txt`;

export type LaunchFileKind = 'temp' | 'pending' | 'taken' | 'expired';

/** The state and id a file name of the launches folder stands for; null for anything else, the log among them. */
export function classifyLaunchFile(name: string): { kind: LaunchFileKind; id: string } | null {
    const patterns: Array<[LaunchFileKind, RegExp]> = [
        ['expired', /^_expired_(.+)\.txt$/],
        ['taken', /^_(.+)\.txt$/],
        ['temp', /^\.(.+)\.tmp$/],
        ['pending', /^(.+)\.txt$/]
    ];
    for (const [kind, re] of patterns) {
        const match = re.exec(name);
        if (match && deadlineOf(match[1]) !== null) {
            return { kind, id: match[1] };
        }
    }
    return null;
}

/** What a request says; `agent` is null for the plain chat. */
export interface LaunchRequest {
    agent: string | null;
    createdUtcMs: number;
    workspace: string;
}

/** The text of a request. The plain chat's has no `agent:` line at all. */
export function requestText(request: LaunchRequest): string {
    return [
        `protocol: ${LAUNCH_PROTOCOL}`,
        ...(request.agent === null ? [] : [`agent: ${request.agent}`]),
        `created: ${new Date(request.createdUtcMs).toISOString()}`,
        `workspace: ${request.workspace}`
    ].map(line => `${line}\n`).join('');
}

/**
 * The `key: value` lines of a request file. A line splits at its first `:`;
 * the key and the value are trimmed. The first line of a key wins; a line
 * without `:` is skipped.
 */
export function parseRequestLines(text: string): Map<string, string> {
    const fields = new Map<string, string>();
    for (const line of text.split(/\r?\n/)) {
        const at = line.indexOf(':');
        if (at < 0) {
            continue;
        }
        const key = line.slice(0, at).trim();
        if (key !== '' && !fields.has(key)) {
            fields.set(key, line.slice(at + 1).trim());
        }
    }
    return fields;
}

/** The two answers of a wrapper that served a request: with the agent, or a plain chat's request launched unchanged. */
export type WrapperSuccess = 'agent-added' | 'no-agent';

export type WrapperResult = { kind: WrapperSuccess } | { kind: 'error'; reason: string };

/**
 * The `result:` line a wrapper appended to a taken request, or null while there
 * is none. `result: agent-added` (a request with an agent) and
 * `result: no-agent` (a request of the plain chat) are the successes;
 * `result: error …` carries its reason; any other value is a result the button
 * does not know, shown as the reason. A wrapper may be in the middle of
 * writing the last line, so a line without its LF counts only when it already
 * reads as `agent-added`, `no-agent` or an error.
 */
export function readResult(text: string): WrapperResult | null {
    const lines = text.split('\n');
    const last = lines.length - 1;
    for (let i = 0; i < lines.length; i++) {
        const match = /^result:(.*)$/.exec(lines[i].replace(/\r$/, ''));
        if (!match) {
            continue;
        }
        const value = match[1].trim();
        if (value === 'agent-added' || value === 'no-agent') {
            return { kind: value };
        }
        const error = /^error(?:\s+(.*))?$/.exec(value);
        if (error) {
            return { kind: 'error', reason: (error[1] ?? '').trim() };
        }
        if (i < last) {
            return { kind: 'error', reason: value };
        }
    }
    return null;
}

/**
 * Files of requests whose deadline lies more than 30 days before `nowUtcMs`, in
 * every state: `.<id>.tmp`, `<id>.txt`, `_<id>.txt`, `_expired_<id>.txt`. Such a
 * request is long past its deadline, so no wrapper can take it and no button
 * waits on it. Anything else — `wrapper.log` and its rotated copies among
 * them — is never stale.
 */
export function staleLaunchFiles(names: readonly string[], nowUtcMs: number): string[] {
    const limit = nowUtcMs - CLEANUP_AGE_DAYS * 24 * 3600 * 1000;
    return names.filter(name => {
        const file = classifyLaunchFile(name);
        return file !== null && deadlineOf(file.id)! < limit;
    });
}

const codeOf = (error: unknown): string | undefined => (error as NodeJS.ErrnoException | null)?.code;

/** Create the launches folder when it is missing and make it the owner's alone. */
export async function ensureLaunchesFolder(fs: FileSystem, folder: string): Promise<void> {
    await fs.mkdir(folder, { recursive: true });
    await fs.chmod(folder, FOLDER_MODE);
}

/** Remove the stale files of requests (`staleLaunchFiles`); a file that cannot be removed stays. Returns the removed names. */
export async function removeStaleLaunches(fs: FileSystem, folder: string, nowUtcMs: number): Promise<string[]> {
    let names: string[];
    try {
        names = (await fs.readdir(folder, { withFileTypes: true })).filter(entry => !entry.isDirectory()).map(entry => entry.name);
    } catch {
        return [];
    }
    const removed: string[] = [];
    for (const name of staleLaunchFiles(names, nowUtcMs)) {
        try {
            await fs.unlink(path.join(folder, name));
            removed.push(name);
        } catch {
            // Another window removed it first, or it cannot be removed: the next press tries again
        }
    }
    return removed;
}

/**
 * Publish a request without overwriting anything: write `.<id>.tmp`, give it
 * the mode 600, hard-link it as `<id>.txt`, remove the temporary name. The
 * request is never seen half written, and a link never replaces a file, so no
 * window can rewrite another window's request.
 */
export async function publishRequest(
    fs: FileSystem,
    folder: string,
    id: string,
    request: LaunchRequest
): Promise<string> {
    const temp = path.join(folder, tempName(id));
    const pending = path.join(folder, pendingName(id));
    await fs.writeFile(temp, requestText(request), 'utf8');
    try {
        await fs.chmod(temp, FILE_MODE);
        await fs.link(temp, pending);
    } finally {
        try {
            await fs.unlink(temp);
        } catch {
            // A temporary file left behind is never read: only `<id>.txt` is a request
        }
    }
    return pending;
}

/**
 * Mark a pending request as expired: rename `<id>.txt` to `_expired_<id>.txt`.
 * True when the rename succeeded — then no wrapper can take the request any
 * more; false when the pending file is gone, because a wrapper took it.
 */
export async function expireRequest(fs: FileSystem, folder: string, id: string): Promise<{ expired: true } | { expired: false; error: unknown }> {
    try {
        await fs.rename(path.join(folder, pendingName(id)), path.join(folder, expiredName(id)));
        return { expired: true };
    } catch (error) {
        return { expired: false, error };
    }
}

/** The result in `_<id>.txt`, `null` while it has none, `'absent'` when no wrapper has taken the request. */
async function takenResult(fs: FileSystem, folder: string, id: string): Promise<WrapperResult | null | 'absent'> {
    try {
        return readResult(await fs.readFile(path.join(folder, takenName(id)), 'utf8'));
    } catch (error) {
        if (codeOf(error) === 'ENOENT') {
            return 'absent';
        }
        return null; // unreadable for now: look again
    }
}

/** The clocks of a press: the wall clock names the deadline for the wrapper, the monotonic clock bounds the wait. */
export interface LaunchClock {
    /** UTC milliseconds of the system clock. */
    utcNow(): number;
    /** Milliseconds of a clock that never goes back and does not follow changes of the system time. */
    monotonicNow(): number;
    sleep(ms: number): Promise<void>;
}

/** What came of a press of the button. */
export type LaunchOutcome =
    | { kind: 'confirmed' }
    | { kind: 'not-launched'; reason: LaunchFailure }
    | { kind: 'unconfirmed' };

/** Why a chat was not launched with its agent. */
export type LaunchFailure =
    | { kind: 'wrapper-error'; reason: string }
    | { kind: 'timeout' }
    | { kind: 'open-failed'; message: string }
    | { kind: 'request-lost'; message: string };

export interface LaunchInput {
    folder: string;
    id: string;
    /** The answer that confirms this request: `agent-added` for a tile, `no-agent` for the plain chat; the other one is a wrapper error. */
    expect: WrapperSuccess;
    /** `monotonicNow()` at the click: the wait ends `LAUNCH_TTL_SECONDS` after it, whatever the open command took. */
    clickMonotonicMs: number;
}

/**
 * Open the chat and wait for the wrapper's word. The request is already
 * published. Ends with one of three outcomes:
 *
 * - confirmed — `_<id>.txt` says the expected result (`result: agent-added` for
 *   a tile, `result: no-agent` for the plain chat); the other success is an
 *   answer to a request this button did not make, so it counts as a wrapper error;
 * - not launched — it says `result: error …`, or the deadline passed (or the
 *   open command failed) and the button expired the pending request;
 * - unconfirmed — the request was taken, but no `result:` line came even
 *   `RESULT_GRACE_MS` after the deadline.
 */
export async function awaitLaunch(
    fs: FileSystem,
    clock: LaunchClock,
    input: LaunchInput,
    openChat: () => Promise<void>
): Promise<LaunchOutcome> {
    const { folder, id } = input;
    const deadline = input.clickMonotonicMs + LAUNCH_TTL_SECONDS * 1000;
    const fromResult = (result: WrapperResult): LaunchOutcome =>
        result.kind === input.expect ? { kind: 'confirmed' }
            : { kind: 'not-launched', reason: { kind: 'wrapper-error', reason: result.kind === 'error' ? result.reason : result.kind } };

    // The open command is not awaited on its own: the deadline bounds it too, and a hanging command must not hold the button
    let openFailure: string | null = null;
    startOpen(openChat).then(undefined, (error: unknown) => {
        openFailure = error instanceof Error ? error.message : String(error);
    });

    for (;;) {
        const result = await takenResult(fs, folder, id);
        if (result !== null && result !== 'absent') {
            return fromResult(result);
        }
        if (openFailure !== null) {
            break;
        }
        const left = deadline - clock.monotonicNow();
        if (left <= 0) {
            break;
        }
        await clock.sleep(Math.min(POLL_MS, left));
    }

    // The deadline, or a failed open: the request is settled now, not left to the wrapper's clock
    const settled = await takenResult(fs, folder, id);
    if (settled !== null && settled !== 'absent') {
        return fromResult(settled);
    }
    const expire = await expireRequest(fs, folder, id);
    if (expire.expired) {
        const failure: string | null = openFailure;
        return {
            kind: 'not-launched',
            reason: failure !== null ? { kind: 'open-failed', message: failure } : { kind: 'timeout' }
        };
    }
    if (await takenResult(fs, folder, id) === 'absent') {
        // Neither pending nor taken: the request is gone, or the rename failed for another reason
        const message = expire.error instanceof Error ? expire.error.message : String(expire.error);
        return { kind: 'not-launched', reason: { kind: 'request-lost', message } };
    }
    // A wrapper took it: it owns the request now, and the button only waits for its word a little longer
    const graceEnd = clock.monotonicNow() + RESULT_GRACE_MS;
    for (;;) {
        const result = await takenResult(fs, folder, id);
        if (result !== null && result !== 'absent') {
            return fromResult(result);
        }
        const left = graceEnd - clock.monotonicNow();
        if (left <= 0) {
            return { kind: 'unconfirmed' };
        }
        await clock.sleep(Math.min(POLL_MS, left));
    }
}

/**
 * The command that opens a new Claude chat tab, and its arguments: no session,
 * prompt, column, group or full editor, and `programmatic: 'pin-to-panel'`.
 * Without `programmatic` the Claude extension also writes
 * `claudeCode.preferredLocation = "panel"` into the user settings at every
 * call; with it the tab opens in the editor area all the same, and no setting
 * is written.
 */
export const OPEN_CHAT_COMMAND = 'claude-vscode.editor.open';
export const OPEN_CHAT_ARGS: readonly unknown[] = [undefined, undefined, undefined, undefined, undefined, { programmatic: 'pin-to-panel' }];

/** `openChat()` as a promise: a command that throws at once rejects instead. */
export function startOpen(openChat: () => Promise<void>): Promise<void> {
    try {
        return Promise.resolve(openChat());
    } catch (error) {
        return Promise.reject(error);
    }
}

export interface PressInput {
    folder: string;
    /** The agent of the tile; null for the plain chat, whose request has no `agent:` line. */
    agent: string | null;
    workspace: string;
    /** `utcNow()` at the click: the deadline in the id and `created:` come from it. */
    clickUtcMs: number;
    /** `monotonicNow()` at the click. */
    clickMonotonicMs: number;
}

/**
 * One press of an agent tile, or of the plain chat, after its checks: make the
 * folder, remove stale files, publish the request, open the chat and wait for
 * the outcome. A failure to publish rejects, and then no chat is opened.
 */
export async function pressNewChat(
    fs: FileSystem,
    clock: LaunchClock,
    randomHex: () => string,
    input: PressInput,
    openChat: () => Promise<void>
): Promise<{ id: string; outcome: LaunchOutcome }> {
    await ensureLaunchesFolder(fs, input.folder);
    await removeStaleLaunches(fs, input.folder, input.clickUtcMs);
    const id = requestId(input.clickUtcMs, randomHex());
    await publishRequest(fs, input.folder, id, { agent: input.agent, createdUtcMs: input.clickUtcMs, workspace: input.workspace });
    const expect: WrapperSuccess = input.agent === null ? 'no-agent' : 'agent-added';
    const outcome = await awaitLaunch(fs, clock, { folder: input.folder, id, expect, clickMonotonicMs: input.clickMonotonicMs }, openChat);
    return { id, outcome };
}
