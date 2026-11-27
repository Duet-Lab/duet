/**
 * Dragging a tab, as in Chrome: the pure part. The page feeds it pointer
 * offsets and measured widths and draws what it answers.
 *
 * No Node or VS Code imports: the page bundle includes this file.
 */

import { TitleBarTab } from './protocol';
import { TAB_GAP } from './layout';

/** A press that moves the pointer by more than this is a drag; less is a click. */
export const DRAG_THRESHOLD_PX = 4;

/** How long the neighbours take to make room, and the dropped tab to settle. */
export const SHIFT_MS = 150;

export function isDrag(dx: number, dy: number): boolean {
    return Math.hypot(dx, dy) > DRAG_THRESHOLD_PX;
}

/** Left edges of tabs laid side by side from 0. */
export function leftEdges(widths: number[], gap: number = TAB_GAP): number[] {
    const lefts: number[] = [];
    let at = 0;
    for (const width of widths) {
        lefts.push(at);
        at += width + gap;
    }
    return lefts;
}

/** The offset of the dragged tab kept inside the group: it never leaves it. */
export function clampOffset(dx: number, dragged: number, widths: number[], gap: number = TAB_GAP): number {
    const lefts = leftEdges(widths, gap);
    const groupWidth = lefts.length ? lefts[lefts.length - 1] + widths[widths.length - 1] : 0;
    const left = Math.min(Math.max(lefts[dragged] + dx, 0), groupWidth - widths[dragged]);
    return left - lefts[dragged];
}

/**
 * The place among the shown tabs where the dragged one lands, as in Chrome: a
 * neighbour gives way as soon as the leading edge of the dragged tab passes
 * its middle.
 */
export function targetSlot(dragged: number, dx: number, widths: number[], gap: number = TAB_GAP): number {
    const lefts = leftEdges(widths, gap);
    const left = lefts[dragged] + dx;
    const right = left + widths[dragged];
    let slot = 0;
    for (let index = 0; index < widths.length; index++) {
        const middle = lefts[index] + widths[index] / 2;
        // A tab before it stays before until the left edge passes its middle; a tab after it comes before once the right edge does
        if ((index < dragged && middle < left) || (index > dragged && middle < right)) {
            slot += 1;
        }
    }
    return slot;
}

/**
 * How far each other tab moves aside to make room while the dragged one is
 * over `slot`; zero for the dragged one itself.
 */
export function shifts(dragged: number, slot: number, widths: number[], gap: number = TAB_GAP): number[] {
    const room = widths[dragged] + gap;
    return widths.map((_, index) => {
        if (index === dragged) {
            return 0;
        }
        if (dragged < slot && index > dragged && index <= slot) {
            return -room;
        }
        if (slot < dragged && index >= slot && index < dragged) {
            return room;
        }
        return 0;
    });
}

/** Offset of the dragged tab from its first place once it sits in `slot`. */
export function settledOffset(dragged: number, slot: number, widths: number[], gap: number = TAB_GAP): number {
    const order = moveIndex(widths.map((_, index) => index), dragged, slot);
    const lefts = leftEdges(order.map(index => widths[index]), gap);
    return lefts[slot] - leftEdges(widths, gap)[dragged];
}

/**
 * Where a dropped tab goes, told by a neighbour rather than by a place
 * number: with some tabs cut off, the shown ones are only part of the full
 * order. Before the shown tab that follows it after the drop; after the last
 * one when none follows. Null when the tab stays where it was.
 */
export type DropPlace = { anchor: string; side: 'before' | 'after' };

export function dropPlace(shownKeys: string[], dragged: string, slot: number): DropPlace | null {
    const from = shownKeys.indexOf(dragged);
    if (from === -1 || from === slot) {
        return null;
    }
    const others = shownKeys.filter(key => key !== dragged);
    if (others.length === 0) {
        return null;
    }
    return slot < others.length
        ? { anchor: others[slot], side: 'before' }
        : { anchor: others[others.length - 1], side: 'after' };
}

/**
 * The full order with the dragged key put right next to the anchor; the
 * hidden keys keep their order. Null when nothing changes or a key is not there.
 */
export function placeInFull(full: string[], dragged: string, place: DropPlace): string[] | null {
    if (!full.includes(dragged) || !full.includes(place.anchor) || dragged === place.anchor) {
        return null;
    }
    const rest = full.filter(key => key !== dragged);
    const at = rest.indexOf(place.anchor) + (place.side === 'after' ? 1 : 0);
    const next = [...rest.slice(0, at), dragged, ...rest.slice(at)];
    return next.join('\n') === full.join('\n') ? null : next;
}

/** `items` with the item at `from` moved to `to`. */
export function moveIndex<T>(items: T[], from: number, to: number): T[] {
    const rest = items.filter((_, index) => index !== from);
    return [...rest.slice(0, to), items[from], ...rest.slice(to)];
}

/**
 * The tabs the page shows, and what it holds back while a tab is dragged or
 * its new order is being written.
 *
 * - While a tab is dragged, incoming tabs are kept, not drawn. If the set of
 *   windows changed, the drag is cancelled and the kept tabs are drawn.
 * - After the drop the page draws the new order at once and sends `reorder`
 *   with a request number. Until `reordered` with that number comes, incoming
 *   tabs are kept, and no new drag starts. With the answer the page draws its
 *   tabs; tabs that come after it are drawn as usual. Plain `tabs` never stand
 *   for the answer.
 * - A refusal or a lost connection ends the wait: the page draws the last
 *   tabs the extension sent, and does not ask again.
 */
export class TabsFeed {
    /** The last tabs the extension sent, whatever is drawn. */
    private latest: TitleBarTab[] = [];
    private phase: 'idle' | 'dragging' | 'waiting' = 'idle';
    private waitingFor = -1;
    private nextId = 1;

    /** The full order as the extension last sent it. */
    get keys(): string[] {
        return this.latest.map(tab => tab.key);
    }

    get tabs(): TitleBarTab[] {
        return this.latest;
    }

    get busy(): boolean {
        return this.phase !== 'idle';
    }

    get waiting(): boolean {
        return this.phase === 'waiting';
    }

    /**
     * New tabs from the extension.
     *
     * @returns `draw` — draw them; `cancel` — the drag in progress is cancelled
     *          and they are to be drawn; `hold` — keep what is drawn
     */
    receive(tabs: TitleBarTab[]): 'draw' | 'cancel' | 'hold' {
        const changed = !sameSet(this.keys, tabs.map(tab => tab.key));
        this.latest = tabs;
        if (this.phase === 'idle') {
            return 'draw';
        }
        if (this.phase === 'dragging' && changed) {
            this.phase = 'idle';
            return 'cancel';
        }
        return 'hold';
    }

    /** True when a drag may start now. */
    startDrag(): boolean {
        if (this.phase !== 'idle') {
            return false;
        }
        this.phase = 'dragging';
        return true;
    }

    /** The drag ended without a new order: Escape, a drop outside the group, a drop on its own place. */
    cancelDrag(): void {
        if (this.phase === 'dragging') {
            this.phase = 'idle';
        }
    }

    /** The drag ended with a new order: the number of the request to send. */
    drop(): number {
        this.phase = 'waiting';
        this.waitingFor = this.nextId++;
        return this.waitingFor;
    }

    /** The answer to a `reorder`. True when it is the one awaited: draw `tabs`. */
    answer(id: number, tabs: TitleBarTab[]): boolean {
        this.latest = tabs;
        if (this.phase !== 'waiting' || id !== this.waitingFor) {
            return this.phase === 'idle';
        }
        this.phase = 'idle';
        return true;
    }

    /** The connection is lost: any drag or wait ends; draw `tabs`. */
    disconnect(): void {
        this.phase = 'idle';
    }
}

function sameSet(a: string[], b: string[]): boolean {
    if (a.length !== b.length) {
        return false;
    }
    const set = new Set(a);
    return b.every(key => set.has(key));
}
