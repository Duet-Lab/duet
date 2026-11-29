/**
 * The channel between the title bar page of a window and the Duet extension of
 * the same window: a local WebSocket the extension opens, found by the page
 * through a handshake file in the window's workspace storage.
 *
 * No Node or VS Code imports: the page bundle includes this file.
 *
 * Frozen part. `hello` and `upgrade` are the contract between any version of
 * the page and any version of the extension: an old page must be able to ask
 * a new extension for its version, and to be told which one to load. Never
 * change their shape; everything else may change with the bundle.
 */

import { VSCODE_FILE_ORIGIN, joinPath, vscodeFileUrl } from './fileUrl';

/** Identifier of the Duet extension: the name of its folders in the storages. */
export const EXTENSION_ID = 'duet-org.duet';

/** File the extension writes in its workspace storage: `{port, token}`. */
export const HANDSHAKE_FILE = 'titlebar.json';

/** The page tries to connect this often… */
export const RETRY_INTERVAL_MS = 500;
/** …for this long from the first failure… */
export const RETRY_WINDOW_MS = 30_000;
/**
 * …and then this rarely, for as long as the window lives: an extension host
 * of a busy window may start later than half a minute, and it may be
 * restarted at any time. One read of a missing local file costs nothing.
 */
export const SLOW_RETRY_INTERVAL_MS = 5_000;

/** How long the page waits for its places in the title bar before it leaves the bar alone. */
export const ANCHOR_TIMEOUT_MS = 20_000;

/** A message larger than this is not a message of the page. */
export const MAX_MESSAGE_BYTES = 64 * 1024;

/** One tab: one row of «Активная Работа». */
export interface TitleBarTab {
    /** Key of the row: a ticket number or `@<workspace>`. */
    key: string;
    /** Emoji, number and name, as the row reads: `🤖 1: New Claude Chat`. */
    label: string;
    /** Saturated colour of the window; the incognito grey for a window without one. */
    color: string;
    /** True for the tab of the window that shows it. */
    active: boolean;
}

/**
 * The small line of the active tab: the ticket number of a ticket window,
 * `biz` for a workspace window (key `@<workspace>`).
 */
export function tabTag(key: string): string {
    return key.startsWith('@') ? 'biz' : key;
}

export type LayoutAction = 'left' | 'right' | 'bottom' | 'customize';

/** The stock commands the four layout buttons run; nothing else can be run through the channel. */
export const LAYOUT_COMMANDS: Readonly<Record<LayoutAction, string>> = {
    left: 'workbench.action.toggleSidebarVisibility',
    right: 'workbench.action.toggleAuxiliaryBar',
    bottom: 'workbench.action.togglePanel',
    customize: 'workbench.action.customizeLayout'
};

export type PageMessage =
    /** Frozen. `page` is the file name of the page version: `page-<hash>.js`. */
    | { type: 'hello'; page: string }
    | { type: 'switch'; key: string }
    | { type: 'reorder'; id: number; keys: string[] }
    | { type: 'layout'; action: LayoutAction }
    | { type: 'status'; ok: boolean; missing: string[] };

export type ExtensionMessage =
    /** Frozen. `page` is the file name of the page version to load. */
    | { type: 'upgrade'; page: string }
    | { type: 'tabs'; tabs: TitleBarTab[] }
    | { type: 'reordered'; id: number; ok: boolean; tabs: TitleBarTab[] };

/** File name of a page version: `page-` and a lower-case hex hash. Anything else is never imported. */
export const PAGE_NAME = /^page-[0-9a-f]{8,64}\.js$/;

export function isPageName(value: unknown): value is string {
    return typeof value === 'string' && PAGE_NAME.test(value);
}

/** A message of the page, or null for anything the extension must not act on. */
export function parsePageMessage(raw: string): PageMessage | null {
    const data = parseObject(raw);
    if (!data) {
        return null;
    }
    switch (data.type) {
        case 'hello':
            return isPageName(data.page) ? { type: 'hello', page: data.page } : null;
        case 'switch':
            return isKey(data.key) ? { type: 'switch', key: data.key } : null;
        case 'reorder':
            return isRequestId(data.id) && Array.isArray(data.keys) && data.keys.every(isKey)
                ? { type: 'reorder', id: data.id, keys: [...data.keys] }
                : null;
        case 'layout':
            return typeof data.action === 'string' && Object.prototype.hasOwnProperty.call(LAYOUT_COMMANDS, data.action)
                ? { type: 'layout', action: data.action as LayoutAction }
                : null;
        case 'status':
            return typeof data.ok === 'boolean' && Array.isArray(data.missing) && data.missing.every(item => typeof item === 'string')
                ? { type: 'status', ok: data.ok, missing: [...data.missing] }
                : null;
        default:
            return null;
    }
}

/** A message of the extension, or null for anything the page must not act on. */
export function parseExtensionMessage(raw: string): ExtensionMessage | null {
    const data = parseObject(raw);
    if (!data) {
        return null;
    }
    switch (data.type) {
        case 'upgrade':
            return isPageName(data.page) ? { type: 'upgrade', page: data.page } : null;
        case 'tabs': {
            const tabs = parseTabs(data.tabs);
            return tabs ? { type: 'tabs', tabs } : null;
        }
        case 'reordered': {
            const tabs = parseTabs(data.tabs);
            return isRequestId(data.id) && typeof data.ok === 'boolean' && tabs
                ? { type: 'reordered', id: data.id, ok: data.ok, tabs }
                : null;
        }
        default:
            return null;
    }
}

/**
 * The answer to `hello`: tabs when the page runs the version this extension
 * carries, else the name of that version to load.
 */
export function answerHello(pagePage: string, bundledPage: string): 'tabs' | ExtensionMessage {
    return pagePage === bundledPage ? 'tabs' : { type: 'upgrade', page: bundledPage };
}

/**
 * True when a `reorder` names exactly the rows shown now, each once — the
 * truncated tabs included. Anything else means the windows changed while the
 * tab was dragged, and the order is not written.
 */
export function isSameRows(keys: string[], shown: string[]): boolean {
    if (keys.length !== shown.length || new Set(keys).size !== keys.length) {
        return false;
    }
    const wanted = new Set(shown);
    return keys.every(key => wanted.has(key));
}

export interface Handshake {
    port: number;
    token: string;
}

export function parseHandshake(raw: string): Handshake | null {
    const data = parseObject(raw);
    if (!data) {
        return null;
    }
    const { port, token } = data;
    return typeof port === 'number' && Number.isInteger(port) && port > 0 && port < 65536
        && typeof token === 'string' && /^[0-9a-f]{32,128}$/.test(token)
        ? { port, token }
        : null;
}

/**
 * Address of the handshake file of a window, as the page reads it: the
 * extension's folder in the workspace storage of the window. The storage is
 * shared by all profiles of one data folder.
 */
export function handshakeUrl(userDataDir: string, workspaceId: string): string {
    return vscodeFileUrl(joinPath(userDataDir, 'User', 'workspaceStorage', workspaceId, EXTENSION_ID, HANDSHAKE_FILE));
}

/**
 * Whether the server lets a connection in: only a page of a VS Code window,
 * and only with the token of the handshake file. Compared in constant time.
 */
export function acceptsClient(origin: string | undefined, requestUrl: string | undefined, token: string): boolean {
    if (origin !== VSCODE_FILE_ORIGIN || !token) {
        return false;
    }
    let given = '';
    try {
        given = new URL(requestUrl ?? '/', 'ws://127.0.0.1').searchParams.get('token') ?? '';
    } catch {
        return false;
    }
    let difference = given.length ^ token.length;
    for (let index = 0; index < token.length; index++) {
        difference |= token.charCodeAt(index) ^ given.charCodeAt(index % Math.max(1, given.length));
    }
    return difference === 0;
}

/** Address the page connects to. */
export function channelUrl(handshake: Handshake): string {
    return `ws://127.0.0.1:${handshake.port}/?token=${handshake.token}`;
}

/**
 * How long the page waits before the next try to connect: `RETRY_INTERVAL_MS`
 * for `RETRY_WINDOW_MS` from the start of a run of failures, then
 * `SLOW_RETRY_INTERVAL_MS`.
 */
export function retryDelay(failingSince: number, now: number): number {
    return now - failingSince < RETRY_WINDOW_MS ? RETRY_INTERVAL_MS : SLOW_RETRY_INTERVAL_MS;
}

function parseObject(raw: string): Record<string, unknown> | null {
    if (typeof raw !== 'string' || raw.length > MAX_MESSAGE_BYTES) {
        return null;
    }
    try {
        const data: unknown = JSON.parse(raw);
        return typeof data === 'object' && data !== null && !Array.isArray(data) ? data as Record<string, unknown> : null;
    } catch {
        return null;
    }
}

function isKey(value: unknown): value is string {
    return typeof value === 'string' && value.length > 0 && value.length <= 256;
}

function isRequestId(value: unknown): value is number {
    return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0;
}

function parseTabs(value: unknown): TitleBarTab[] | null {
    if (!Array.isArray(value)) {
        return null;
    }
    const tabs: TitleBarTab[] = [];
    for (const item of value) {
        if (typeof item !== 'object' || item === null) {
            return null;
        }
        const { key, label, color, active } = item as Record<string, unknown>;
        if (!isKey(key) || typeof label !== 'string' || typeof color !== 'string' || !isCssColor(color)
            || typeof active !== 'boolean') {
            return null;
        }
        tabs.push({ key, label, color, active });
    }
    return tabs;
}

/** Only `#rrggbb` reaches a style: the page derives the pastel by adding an alpha to it. */
export function isCssColor(value: string): boolean {
    return /^#[0-9a-fA-F]{6}$/.test(value);
}
