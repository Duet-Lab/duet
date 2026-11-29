/**
 * The title bar page: tabs of the windows of «Активная Работа» and the Layout
 * button with its popup, drawn into the title bar of a VS Code window.
 *
 * Runs inside the window's page, next to the workbench: DOM only, no Node, no
 * `vscode`. Loaded by `loader.ts`, which calls `mount` and, on an upgrade,
 * the `dispose` it returned. Everything an instance owns — its elements, its
 * style, the class on the workbench, the socket, timers, listeners and
 * observers — is tied to its `AbortController` and goes away in `dispose`, so
 * a replaced instance can neither reconnect nor draw a second bar.
 *
 * The workbench allows no inline script and enforces Trusted Types, so the
 * DOM is built with `createElement` and `textContent` only.
 */

import {
    ANCHOR_TIMEOUT_MS, ExtensionMessage, LayoutAction, PageMessage, TitleBarTab,
    channelUrl, handshakeUrl, parseExtensionMessage, parseHandshake, retryDelay, tabTag
} from '../core/titlebar/protocol';
import { MIN_TAB_WIDTH, TAB_GAP, TabsLayout, layoutTabs } from '../core/titlebar/layout';
import {
    SHIFT_MS, TabsFeed, clampOffset, dropPlace, isDrag, placeInFull, settledOffset, shifts, targetSlot
} from '../core/titlebar/drag';

interface MountContext {
    upgrade(page: string): void;
}

interface WindowConfiguration {
    userDataDir?: string;
    workspace?: { id?: string };
}

interface VscodeGlobal {
    context?: { resolveConfiguration(): Promise<WindowConfiguration> };
}

/** Colour of the bar itself: neutral grey, as the tab strip of Chrome. */
const BAR_COLOR = '#dfe1e5';
/** Text on an inactive, pastel tab. */
const DARK_TEXT = '#202124';
/** The line under the bar of a window that has no tab of its own. */
const NEUTRAL_LINE = '#3c4043';
/** Horizontal padding inside a tab. */
const TAB_PADDING = 14;
/** Below this width a tab takes less padding, so the emoji and the number still show. */
const NARROW_TAB = 90;
const NARROW_PADDING = 5;
/** Width of one stock title bar button; the Layout button stands this many of them from the right edge. */
const BUTTON_WIDTH = 28;
const RIGHT_RESERVE_BUTTONS = 3;
/** Space kept free at both ends of the group. */
const GROUP_MARGIN = 8;
/** The system buttons of macOS, when the bar does not tell where they end. */
const MAC_CONTROLS_WIDTH = 78;
/**
 * The stock title bar with the command center. The tabs and the Layout button
 * stay in the top this many pixels; what the patch adds below (DUE073) goes to
 * the line, and a lower bar is all tabs, as before.
 */
const TAB_ZONE = 35;
/**
 * A bar at least this much taller than the tab zone has the room under the
 * active tab, in the line, for the ticket line: the label stays where it is.
 * A lower bar puts the ticket line right under the label inside the tab.
 */
const TAG_ROOM = 10;

const PAGE = pageName();

const CSS = `
.monaco-workbench.duet-tabs-on .part.titlebar,
.monaco-workbench.duet-tabs-on .part.titlebar.inactive { background-color: ${BAR_COLOR} !important; }
.monaco-workbench.duet-tabs-on .part.titlebar .titlebar-center > * { display: none !important; }
.monaco-workbench.duet-tabs-on .part.titlebar .titlebar-right > :not(.window-controls-container) { display: none !important; }
.monaco-workbench.duet-tabs-on.mac .part.titlebar .titlebar-left > :not(.window-controls-container) { display: none !important; }
.monaco-workbench:not(.duet-tabs-on) .duet-titlebar { display: none !important; }
.duet-titlebar { position: absolute; inset: 0; z-index: 30; pointer-events: none; }
.duet-tabs { position: absolute; top: 0; height: min(100%, ${TAB_ZONE}px); pointer-events: auto; -webkit-app-region: no-drag; }
.duet-tab {
    position: absolute; bottom: 0; height: calc(100% - 6px); box-sizing: border-box;
    padding: 0 ${TAB_PADDING}px; display: flex; align-items: center; justify-content: center;
    border-radius: 9px 9px 0 0; cursor: default; user-select: none; -webkit-user-select: none;
    font-size: 12px; line-height: 1; white-space: nowrap;
    transition: transform ${SHIFT_MS}ms ease, box-shadow ${SHIFT_MS}ms ease;
}
/* An inactive tab stops above the line; the active one runs into it */
.duet-tab:not(.active) { bottom: 3px; height: calc(100% - 9px); }
.duet-tab-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; max-width: 100%; }
/* The active tab only: the ticket number, or «biz» for a workspace window, monospace, a light shade of the window colour.
   On a taller bar it sits under the tab, in the line, and the label keeps its place; on a lower one, right under the label */
.duet-tab-tag { display: none; }
.duet-tab.active .duet-tab-tag {
    display: block; position: absolute; left: 4px; right: 4px; top: calc(100% - 1px); text-align: center;
    overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    font-family: var(--monaco-monospace-font, ui-monospace, 'SF Mono', Menlo, Consolas, monospace);
    font-size: 9px; line-height: 1; letter-spacing: 0.08em; font-weight: 500;
    color: color-mix(in srgb, var(--duet-tab-color) 28%, #ffffff);
}
.duet-titlebar:not(.duet-tall) .duet-tab.active { flex-direction: column; }
.duet-titlebar:not(.duet-tall) .duet-tab.active .duet-tab-tag { position: static; max-width: 100%; margin-top: 2px; }
.duet-tab.active::before, .duet-tab.active::after {
    content: ''; position: absolute; bottom: 0; width: 9px; height: 9px; pointer-events: none;
}
.duet-tab.active::before { left: -9px; background: radial-gradient(circle at 0 0, transparent 9px, var(--duet-tab-color) 9.5px); }
.duet-tab.active::after { right: -9px; background: radial-gradient(circle at 100% 0, transparent 9px, var(--duet-tab-color) 9.5px); }
.duet-tab.dragging { transition: box-shadow ${SHIFT_MS}ms ease; z-index: 2; box-shadow: 0 2px 8px rgba(0, 0, 0, 0.28); }
.duet-tab.settling { transition: transform ${SHIFT_MS}ms ease; z-index: 2; }
.duet-measure { position: absolute; visibility: hidden; white-space: nowrap; font-size: 12px; left: -10000px; top: 0; }
.duet-line { position: absolute; left: 0; right: 0; top: calc(min(100%, ${TAB_ZONE}px) - 3px); bottom: 0; pointer-events: none; }
.duet-layout { position: absolute; top: 0; height: min(100%, ${TAB_ZONE}px); display: flex; align-items: center; pointer-events: auto; -webkit-app-region: no-drag; }
.duet-layout .duet-popup { -webkit-app-region: no-drag; }
.duet-layout-button {
    position: relative; z-index: 2; width: 26px; height: 26px; display: flex; align-items: center; justify-content: center;
    border-radius: 6px; cursor: pointer; color: #3c4043; font-size: 16px;
}
.duet-layout-button:hover { background: rgba(0, 0, 0, 0.08); }
.duet-layout.open .duet-layout-button { color: #e8eaed; background: #45474b; }
.duet-popup {
    position: absolute; z-index: 1; display: grid; grid-template-columns: repeat(3, 28px); grid-template-rows: repeat(2, 28px);
    gap: 6px; padding: 4px; background: #2b2d31; border-radius: 12px; box-shadow: 0 8px 24px rgba(0, 0, 0, 0.4);
}
.duet-popup-button {
    width: 28px; height: 28px; display: flex; align-items: center; justify-content: center; border-radius: 7px;
    cursor: pointer; color: #8a8d91; font-size: 16px;
}
.duet-popup-button.on { color: #e8eaed; background: #45474b; }
.duet-layout-button > .codicon, .duet-popup-button > .codicon { color: inherit !important; }
.duet-popup-button:hover { outline: 1px solid rgba(255, 255, 255, 0.18); }
`;

export function mount(ctx: MountContext): () => void {
    const page = new TitleBarPage(ctx);
    void page.start();
    return () => page.dispose();
}

interface Anchors {
    workbench: HTMLElement;
    container: HTMLElement;
    left: HTMLElement | null;
}

interface Drag {
    key: string;
    pointerId: number;
    startX: number;
    startY: number;
    element: HTMLElement;
    /** Index among the shown tabs. */
    index: number;
    started: boolean;
    /** The press could not start a drag: the order is being written. A release is then no click either. */
    blocked: boolean;
    barWidth: number;
    slot: number;
}

class TitleBarPage {
    private readonly abort = new AbortController();
    private readonly feed = new TabsFeed();
    private socket: WebSocket | null = null;
    private anchors: Anchors | null = null;
    /** What the page could not find in the bar, once it has given up waiting. */
    private missing: string[] | null = null;
    private statusSent = false;
    /** True once the first tabs came: only then is the stock bar hidden. */
    private received = false;
    /** While a dropped tab settles, drawing waits; the last request is kept. */
    private settling = false;
    private pendingDraw: TitleBarTab[] | null = null;

    private style: HTMLElement | null = null;
    private root: HTMLElement | null = null;
    private strip: HTMLElement | null = null;
    private line: HTMLElement | null = null;
    private measure: HTMLElement | null = null;
    private layoutBox: HTMLElement | null = null;
    private popup: HTMLElement | null = null;

    /** What is drawn: the tabs, which of them are shown, where. */
    private drawn: TitleBarTab[] = [];
    private layout: TabsLayout | null = null;
    private elements = new Map<string, HTMLElement>();
    private drag: Drag | null = null;

    constructor(private readonly ctx: MountContext) { }

    private get signal(): AbortSignal {
        return this.abort.signal;
    }

    async start(): Promise<void> {
        try {
            const vscodeGlobal = (window as unknown as { vscode?: VscodeGlobal }).vscode;
            const config = await vscodeGlobal?.context?.resolveConfiguration();
            const workspaceId = config?.workspace?.id;
            // A window without a folder has no workspace storage, hence no channel: its bar stays as it is
            if (!config?.userDataDir || !workspaceId || this.signal.aborted) {
                return;
            }
            void this.connect(handshakeUrl(config.userDataDir, workspaceId));
            const found = await this.findAnchors();
            if (this.signal.aborted) {
                return;
            }
            if ('missing' in found) {
                // The bar is left as it is; the extension says so once
                this.missing = found.missing;
                this.sendStatus();
                return;
            }
            this.anchors = found;
            this.build(found);
            if (this.received) {
                this.draw(this.feed.tabs);
            }
        } catch (error) {
            console.error('[Duet] title bar:', error);
        }
    }

    dispose(): void {
        this.abort.abort();
        this.socket?.close();
        this.socket = null;
        this.popupObserver?.disconnect();
        this.anchors?.workbench.classList.remove('duet-tabs-on');
        this.root?.remove();
        this.style?.remove();
    }

    // ---- finding the bar ----

    private findAnchors(): Promise<Anchors | { missing: string[] }> {
        const read = (): Anchors | { missing: string[] } => {
            const workbench = document.querySelector<HTMLElement>('.monaco-workbench');
            const container = document.querySelector<HTMLElement>('.part.titlebar > .titlebar-container');
            const center = container?.querySelector('.titlebar-center');
            const right = container?.querySelector('.titlebar-right');
            if (!workbench || !container || !center || !right) {
                return {
                    missing: [
                        ...(workbench ? [] : ['.monaco-workbench']),
                        ...(container ? [] : ['.part.titlebar > .titlebar-container']),
                        ...(center ? [] : ['.titlebar-center']),
                        ...(right ? [] : ['.titlebar-right'])
                    ]
                };
            }
            return { workbench, container, left: container.querySelector<HTMLElement>('.titlebar-left') };
        };
        return new Promise(resolve => {
            const first = read();
            if (!('missing' in first)) {
                resolve(first);
                return;
            }
            const observer = new MutationObserver(() => {
                const now = read();
                if (!('missing' in now)) {
                    finish(now);
                }
            });
            const timer = setTimeout(() => finish(read()), ANCHOR_TIMEOUT_MS);
            const finish = (result: Anchors | { missing: string[] }) => {
                observer.disconnect();
                clearTimeout(timer);
                this.signal.removeEventListener('abort', onAbort);
                resolve(result);
            };
            const onAbort = () => finish({ missing: [] });
            this.signal.addEventListener('abort', onAbort);
            observer.observe(document.documentElement, { childList: true, subtree: true });
        });
    }

    // ---- the channel ----

    private async connect(url: string): Promise<void> {
        let failingSince = Date.now();
        while (!this.signal.aborted) {
            try {
                const response = await fetch(url, { cache: 'no-store', signal: this.signal });
                const handshake = response.ok ? parseHandshake(await response.text()) : null;
                if (!handshake) {
                    throw new Error(`no handshake (${response.status})`);
                }
                const socket = await this.open(channelUrl(handshake));
                await this.serve(socket);
                // The connection was lost: keep the tabs drawn and try again
                failingSince = Date.now();
            } catch {
                if (this.signal.aborted) {
                    return;
                }
            }
            await this.sleep(retryDelay(failingSince, Date.now()));
        }
    }

    private open(url: string): Promise<WebSocket> {
        return new Promise((resolve, reject) => {
            const socket = new WebSocket(url);
            const fail = () => {
                cleanup();
                socket.close();
                reject(new Error('not connected'));
            };
            const opened = () => {
                cleanup();
                resolve(socket);
            };
            const cleanup = () => {
                socket.removeEventListener('open', opened);
                socket.removeEventListener('error', fail);
                socket.removeEventListener('close', fail);
                this.signal.removeEventListener('abort', fail);
            };
            socket.addEventListener('open', opened);
            socket.addEventListener('error', fail);
            socket.addEventListener('close', fail);
            this.signal.addEventListener('abort', fail);
        });
    }

    /** Talk over one socket until it closes. */
    private serve(socket: WebSocket): Promise<void> {
        this.socket = socket;
        return new Promise(resolve => {
            const closed = () => {
                socket.removeEventListener('message', received);
                socket.removeEventListener('close', closed);
                this.signal.removeEventListener('abort', closed);
                if (this.socket === socket) {
                    this.socket = null;
                }
                socket.close();
                this.lost();
                resolve();
            };
            const received = (event: MessageEvent) => {
                const message = typeof event.data === 'string' ? parseExtensionMessage(event.data) : null;
                if (message) {
                    this.receive(message);
                }
            };
            socket.addEventListener('message', received);
            socket.addEventListener('close', closed);
            this.signal.addEventListener('abort', closed);
            this.send({ type: 'hello', page: PAGE });
            this.sendStatus();
        });
    }

    private send(message: PageMessage): boolean {
        if (this.socket?.readyState !== WebSocket.OPEN) {
            return false;
        }
        this.socket.send(JSON.stringify(message));
        return true;
    }

    /** Tell the extension, once, that the bar has no places for the tabs. */
    private sendStatus(): void {
        if (!this.statusSent && this.missing && this.send({ type: 'status', ok: false, missing: this.missing })) {
            this.statusSent = true;
        }
    }

    private receive(message: ExtensionMessage): void {
        switch (message.type) {
            case 'upgrade':
                // The loader disposes this instance and mounts the named version
                this.ctx.upgrade(message.page);
                return;
            case 'tabs': {
                this.received = true;
                const verdict = this.feed.receive(message.tabs);
                if (verdict === 'cancel') {
                    this.cancelDrag(false);
                }
                if (verdict !== 'hold') {
                    this.draw(this.feed.tabs);
                }
                return;
            }
            case 'reordered':
                this.received = true;
                if (this.feed.answer(message.id, message.tabs)) {
                    this.draw(this.feed.tabs);
                }
                return;
        }
    }

    private lost(): void {
        if (this.drag) {
            this.cancelDrag(false);
        }
        if (this.feed.busy) {
            this.feed.disconnect();
            this.draw(this.feed.tabs);
        }
    }

    // ---- building and drawing ----

    private build(anchors: Anchors): void {
        const style = element('style');
        style.textContent = CSS;
        document.head.appendChild(style);
        this.style = style;

        const root = element('div', 'duet-titlebar');
        const strip = element('div', 'duet-tabs');
        const line = element('div', 'duet-line');
        const measure = element('div', 'duet-measure');
        const layoutBox = element('div', 'duet-layout');
        // The glyph sits in its own element: the codicon rule would override the button's flex centring
        const button = element('div', 'duet-layout-button');
        button.appendChild(element('span', 'codicon codicon-layout'));
        button.title = 'Customize Layout';
        button.setAttribute('role', 'button');
        layoutBox.appendChild(button);
        root.append(line, strip, layoutBox, measure);
        anchors.container.appendChild(root);

        this.root = root;
        this.strip = strip;
        this.line = line;
        this.measure = measure;
        this.layoutBox = layoutBox;

        const options = { signal: this.signal };
        button.addEventListener('click', event => {
            event.stopPropagation();
            if (this.popup) {
                this.closePopup();
                this.send({ type: 'layout', action: 'customize' });
            } else {
                this.openPopup();
            }
        }, options);
        // A press outside the popup, or Escape, closes it
        document.addEventListener('pointerdown', event => {
            if (this.popup && !layoutBox.contains(event.target as Node)) {
                this.closePopup();
            }
        }, { capture: true, signal: this.signal });
        document.addEventListener('keydown', event => {
            if (event.key !== 'Escape') {
                return;
            }
            if (this.drag?.started) {
                event.preventDefault();
                event.stopPropagation();
                this.cancelDrag(true);
            } else if (this.popup) {
                event.preventDefault();
                event.stopPropagation();
                this.closePopup();
            }
        }, { capture: true, signal: this.signal });

        // A press in a webview never reaches this document; the window losing focus to it does
        window.addEventListener('blur', () => this.closePopup(), options);
        strip.addEventListener('pointerdown', event => this.press(event), options);
        strip.addEventListener('pointermove', event => this.move(event), options);
        strip.addEventListener('pointerup', event => this.release(event), options);
        strip.addEventListener('pointercancel', () => this.cancelDrag(true), options);
        strip.addEventListener('lostpointercapture', () => {
            if (this.drag) {
                this.cancelDrag(true);
            }
        }, options);

        // A change of the bar's width redraws the tabs; during a drag it cancels it
        const resize = new ResizeObserver(() => {
            if (this.drag?.started && this.anchors && this.anchors.container.clientWidth !== this.drag.barWidth) {
                this.cancelDrag(true);
            }
            // A settling tab is redrawn when it has settled; before the first tabs nothing is drawn at all
            if (!this.drag && !this.settling && this.received) {
                this.draw(this.feed.busy ? this.drawn : this.feed.tabs);
            }
        });
        resize.observe(anchors.container);
        this.signal.addEventListener('abort', () => resize.disconnect());
        // Elements of the right part come and go; where the group may stand depends on them
        const children = new MutationObserver(() => this.place());
        children.observe(anchors.container, { childList: true });
        this.signal.addEventListener('abort', () => children.disconnect());
    }

    private draw(tabs: TitleBarTab[]): void {
        // Until the extension has sent tabs the stock bar stays as it is: a window whose channel never
        // comes up — Duet disabled there, or not started — keeps its title and buttons
        if (!this.anchors || !this.strip || !this.line || !this.measure || !this.received) {
            return;
        }
        if (this.settling) {
            this.pendingDraw = tabs;
            return;
        }
        const sameOrder = tabs.map(tab => tab.key).join('\n') === this.drawn.map(tab => tab.key).join('\n');
        if (this.drag && !this.drag.started && !sameOrder) {
            // The order changed under a press that is not a drag yet: its place is no longer sure, so it is dropped
            const press = this.drag;
            this.drag = null;
            press.blocked = true;
            releaseCapture(press);
        }
        if (!this.anchors.workbench.classList.contains('duet-tabs-on')) {
            // From the first tabs on, the stock content of the bar is hidden
            this.anchors.workbench.classList.add('duet-tabs-on');
        }
        this.drawn = tabs;
        const elements = new Map<string, HTMLElement>();
        for (const tab of tabs) {
            const node = this.elements.get(tab.key) ?? this.tabElement(tab.key);
            paintTab(node, tab);
            elements.set(tab.key, node);
        }
        for (const [key, node] of this.elements) {
            if (!elements.has(key)) {
                node.remove();
            }
        }
        this.elements = elements;
        const own = tabs.find(tab => tab.active);
        this.line.style.background = own ? own.color : NEUTRAL_LINE;
        this.place();
    }

    /** Measure, lay out and position the drawn tabs and the Layout button. */
    private place(): void {
        if (!this.anchors || !this.strip || !this.measure || !this.layoutBox || this.drag?.started || this.settling || !this.received) {
            return;
        }
        const container = this.anchors.container;
        const bar = container.getBoundingClientRect();
        this.root?.classList.toggle('duet-tall', bar.height >= TAB_ZONE + TAG_ROOM);
        const rightControls = this.windowControls('right');
        const rightReserve = RIGHT_RESERVE_BUTTONS * BUTTON_WIDTH + (rightControls ? bar.right - rightControls.left : 0);
        this.layoutBox.style.right = `${Math.round(rightReserve)}px`;
        const layoutLeft = this.layoutBox.getBoundingClientRect().left - bar.left;

        const natural = this.drawn.map(tab => this.naturalWidth(tab.label));
        const layout = layoutTabs({
            natural,
            own: this.drawn.findIndex(tab => tab.active),
            barWidth: bar.width,
            from: this.leftEdge(bar) + GROUP_MARGIN,
            to: layoutLeft - GROUP_MARGIN
        });
        this.layout = layout;
        this.strip.style.left = `${layout.left}px`;
        this.strip.style.width = `${layout.width}px`;

        const shown = new Set(layout.shown);
        let left = 0;
        this.drawn.forEach((tab, index) => {
            const node = this.elements.get(tab.key);
            if (!node) {
                return;
            }
            if (!shown.has(index)) {
                node.remove();
                return;
            }
            const width = layout.widths[layout.shown.indexOf(index)];
            node.style.left = `${left}px`;
            node.style.width = `${width}px`;
            // A narrow tab keeps room for the emoji and the number
            node.style.padding = width < NARROW_TAB ? `0 ${NARROW_PADDING}px` : '';
            node.style.transform = '';
            left += width + TAB_GAP;
        });
        // Shown tabs in their order, so the tab order of the DOM is the order on screen
        for (const index of layout.shown) {
            const node = this.elements.get(this.drawn[index].key);
            if (node) {
                this.strip.appendChild(node);
            }
        }
    }

    /** Where the free space for the group starts: after the system buttons and what the left part keeps. */
    private leftEdge(bar: DOMRect): number {
        let edge = 0;
        const controls = this.windowControls('left');
        if (controls) {
            edge = Math.max(edge, controls.right - bar.left);
        } else if (this.anchors?.workbench.classList.contains('mac')) {
            edge = MAC_CONTROLS_WIDTH;
        }
        // On Windows and Linux the menu stays on the left
        for (const child of Array.from(this.anchors?.left?.children ?? [])) {
            const rect = child.getBoundingClientRect();
            if (rect.width > 0 && getComputedStyle(child).display !== 'none') {
                edge = Math.max(edge, rect.right - bar.left);
            }
        }
        return edge;
    }

    /** The window buttons on one side of the bar, when the page can see them. */
    private windowControls(side: 'left' | 'right'): DOMRect | null {
        const bar = this.anchors?.container.getBoundingClientRect();
        if (!bar) {
            return null;
        }
        for (const node of Array.from(document.querySelectorAll('.part.titlebar .window-controls-container'))) {
            const rect = node.getBoundingClientRect();
            if (rect.width === 0) {
                continue;
            }
            const onLeft = rect.left + rect.width / 2 < bar.left + bar.width / 2;
            if (onLeft === (side === 'left')) {
                return rect;
            }
        }
        return null;
    }

    private naturalWidth(label: string): number {
        if (!this.measure) {
            return MIN_TAB_WIDTH;
        }
        this.measure.textContent = label;
        return this.measure.getBoundingClientRect().width + 2 * TAB_PADDING;
    }

    private tabElement(key: string): HTMLElement {
        const node = element('div', 'duet-tab');
        node.dataset.key = key;
        node.appendChild(element('span', 'duet-tab-label'));
        node.appendChild(element('span', 'duet-tab-tag'));
        return node;
    }

    // ---- clicks and dragging ----

    private press(event: PointerEvent): void {
        if (event.button !== 0 || this.drag) {
            return;
        }
        const node = (event.target as HTMLElement).closest<HTMLElement>('.duet-tab');
        const key = node?.dataset.key;
        const index = key && this.layout ? this.shownKeys().indexOf(key) : -1;
        if (!node || !key || index === -1 || !this.anchors) {
            return;
        }
        node.setPointerCapture(event.pointerId);
        this.drag = {
            key, pointerId: event.pointerId, startX: event.clientX, startY: event.clientY, element: node, index,
            // While the last drop settles, what is drawn is not yet the layout: no drag, and no click
            started: false, blocked: this.settling, barWidth: this.anchors.container.clientWidth, slot: index
        };
    }

    private move(event: PointerEvent): void {
        const drag = this.drag;
        if (!drag || event.pointerId !== drag.pointerId || drag.blocked) {
            return;
        }
        const dx = event.clientX - drag.startX;
        if (!drag.started) {
            if (!isDrag(dx, event.clientY - drag.startY)) {
                return;
            }
            if (!this.feed.startDrag()) {
                // The last order is still being written: no new drag, and no click either
                drag.blocked = true;
                return;
            }
            drag.started = true;
            drag.element.classList.add('dragging');
        }
        const widths = this.shownWidths();
        const offset = clampOffset(dx, drag.index, widths);
        drag.slot = targetSlot(drag.index, offset, widths);
        drag.element.style.transform = `translateX(${offset}px)`;
        const aside = shifts(drag.index, drag.slot, widths);
        this.shownKeys().forEach((key, index) => {
            const node = this.elements.get(key);
            if (node && index !== drag.index) {
                node.style.transform = aside[index] ? `translateX(${aside[index]}px)` : '';
            }
        });
    }

    private release(event: PointerEvent): void {
        const drag = this.drag;
        if (!drag || event.pointerId !== drag.pointerId) {
            return;
        }
        if (!drag.started) {
            this.drag = null;
            releaseCapture(drag);
            if (!drag.blocked) {
                this.click(drag.key);
            }
            return;
        }
        // A tab dropped outside the group goes back, as with Escape
        const group = this.strip?.getBoundingClientRect();
        const inside = !!group && event.clientX >= group.left && event.clientX <= group.right
            && event.clientY >= group.top - 10 && event.clientY <= group.bottom + 10;
        const place = inside ? dropPlace(this.shownKeys(), drag.key, drag.slot) : null;
        const full = place ? placeInFull(this.drawn.map(tab => tab.key), drag.key, place) : null;
        if (!full) {
            this.cancelDrag(true);
            return;
        }
        this.drag = null;
        releaseCapture(drag);
        // The tab settles into its place; then the new order is drawn, unless the answer came meanwhile
        drag.element.classList.remove('dragging');
        drag.element.classList.add('settling');
        drag.element.style.transform = `translateX(${settledOffset(drag.index, drag.slot, this.shownWidths())}px)`;
        const byKey = new Map(this.drawn.map(tab => [tab.key, tab]));
        const reordered = full.map(key => byKey.get(key)).filter((tab): tab is TitleBarTab => !!tab);
        const id = this.feed.drop();
        if (!this.send({ type: 'reorder', id, keys: full })) {
            // No connection: nothing will answer, the last tabs of the extension stay
            this.feed.disconnect();
        }
        this.settling = true;
        this.pendingDraw = null;
        this.later(SHIFT_MS, () => {
            drag.element.classList.remove('settling');
            this.settling = false;
            const pending = this.pendingDraw;
            this.pendingDraw = null;
            this.draw(pending ?? (this.feed.waiting ? reordered : this.feed.tabs));
        });
    }

    /** End a drag without a new order; `animate` lets the tabs glide back. */
    private cancelDrag(animate: boolean): void {
        const drag = this.drag;
        this.drag = null;
        if (!drag) {
            return;
        }
        releaseCapture(drag);
        drag.element.classList.remove('dragging');
        if (animate) {
            drag.element.classList.add('settling');
            this.later(SHIFT_MS, () => drag.element.classList.remove('settling'));
        }
        for (const node of this.elements.values()) {
            node.style.transform = '';
        }
        if (drag.started) {
            this.feed.cancelDrag();
        }
        this.draw(this.feed.busy ? this.drawn : this.feed.tabs);
    }

    private click(key: string): void {
        const tab = this.drawn.find(item => item.key === key);
        // A click on the own tab does nothing
        if (tab && !tab.active) {
            this.send({ type: 'switch', key });
        }
    }

    private shownKeys(): string[] {
        return this.layout ? this.layout.shown.map(index => this.drawn[index]?.key).filter(Boolean) : [];
    }

    private shownWidths(): number[] {
        return this.layout ? [...this.layout.widths] : [];
    }

    // ---- the Layout popup ----

    private openPopup(): void {
        if (!this.layoutBox || !this.anchors || this.popup) {
            return;
        }
        const popup = element('div', 'duet-popup');
        const cell = () => element('div');
        const left = this.popupButton('layout-sidebar-left', 'left', 'Primary Side Bar');
        const right = this.popupButton('layout-sidebar-right', 'right', 'Secondary Side Bar');
        const bottom = this.popupButton('layout-panel', 'bottom', 'Panel');
        // The middle of the top row stays empty: the Layout button itself stands there
        popup.append(left, cell(), right, cell(), bottom, cell());
        this.layoutBox.appendChild(popup);
        this.layoutBox.classList.add('open');
        this.popup = popup;

        // Put the empty middle cell right over the Layout button
        const button = this.layoutBox.querySelector('.duet-layout-button') as HTMLElement;
        const box = this.layoutBox.getBoundingClientRect();
        const target = button.getBoundingClientRect();
        const hole = popup.children[1].getBoundingClientRect();
        const popupRect = popup.getBoundingClientRect();
        popup.style.left = `${target.left + target.width / 2 - (hole.left - popupRect.left + hole.width / 2) - box.left}px`;
        // …but never above the top of the window
        const top = target.top + target.height / 2 - (hole.top - popupRect.top + hole.height / 2);
        popup.style.top = `${Math.max(top, 0) - box.top}px`;

        const workbench = this.anchors.workbench;
        const paint = () => {
            left.classList.toggle('on', !workbench.classList.contains('nosidebar'));
            right.classList.toggle('on', !workbench.classList.contains('noauxiliarybar'));
            bottom.classList.toggle('on', !workbench.classList.contains('nopanel'));
        };
        paint();
        // The highlight follows the workbench, so it is right when a panel is toggled otherwise, by Cmd+B too
        const observer = new MutationObserver(paint);
        observer.observe(workbench, { attributes: true, attributeFilter: ['class'] });
        this.popupObserver = observer;
    }

    private popupObserver: MutationObserver | null = null;

    private popupButton(icon: string, action: LayoutAction, title: string): HTMLElement {
        const node = element('div', 'duet-popup-button');
        node.appendChild(element('span', `codicon codicon-${icon}`));
        node.title = title;
        node.setAttribute('role', 'button');
        node.addEventListener('click', event => {
            event.stopPropagation();
            this.send({ type: 'layout', action });
        }, { signal: this.signal });
        return node;
    }

    private closePopup(): void {
        this.popupObserver?.disconnect();
        this.popupObserver = null;
        this.popup?.remove();
        this.popup = null;
        this.layoutBox?.classList.remove('open');
    }

    // ---- timers tied to the instance ----

    private later(ms: number, run: () => void): void {
        const cancel = () => clearTimeout(timer);
        const timer = setTimeout(() => {
            this.signal.removeEventListener('abort', cancel);
            if (!this.signal.aborted) {
                run();
            }
        }, ms);
        this.signal.addEventListener('abort', cancel, { once: true });
    }

    private sleep(ms: number): Promise<void> {
        return new Promise(resolve => {
            const done = () => {
                clearTimeout(timer);
                this.signal.removeEventListener('abort', done);
                resolve();
            };
            const timer = setTimeout(done, ms);
            this.signal.addEventListener('abort', done, { once: true });
        });
    }
}

function releaseCapture(drag: Drag): void {
    if (drag.element.hasPointerCapture(drag.pointerId)) {
        drag.element.releasePointerCapture(drag.pointerId);
    }
}

function paintTab(node: HTMLElement, tab: TitleBarTab): void {
    const label = node.firstElementChild as HTMLElement;
    if (label.textContent !== tab.label) {
        label.textContent = tab.label;
    }
    const tag = label.nextElementSibling as HTMLElement;
    const tagText = tabTag(tab.key);
    if (tag.textContent !== tagText) {
        tag.textContent = tagText;
    }
    node.title = tab.label;
    node.classList.toggle('active', tab.active);
    node.style.setProperty('--duet-tab-color', tab.color);
    // Active: the saturated colour and white text. Others: the light version of their colour over the grey bar, dark text
    node.style.background = tab.active ? tab.color : `${tab.color}33`;
    node.style.color = tab.active ? '#ffffff' : DARK_TEXT;
}

function element(tag: string, className?: string): HTMLElement {
    const node = document.createElement(tag);
    if (className) {
        node.className = className;
    }
    return node;
}

/** The file name of this version: `page-<hash>.js`, as the loader imported it. */
function pageName(): string {
    const path = new URL(import.meta.url).pathname;
    return path.slice(path.lastIndexOf('/') + 1);
}
