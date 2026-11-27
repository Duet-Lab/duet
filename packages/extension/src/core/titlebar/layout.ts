/**
 * Where the tabs stand in the title bar and how wide they are (decided by the
 * user, D3: no scrolling, as in Chrome). Pure arithmetic in CSS pixels; the
 * page measures and draws.
 *
 * No Node or VS Code imports: the page bundle includes this file.
 */

/** Narrowest a tab gets: about the emoji and the number. */
export const MIN_TAB_WIDTH = 56;
/** Widest a tab gets however long its name. */
export const MAX_TAB_WIDTH = 240;
/** Space between two tabs. */
export const TAB_GAP = 2;

export interface TabsLayout {
    /** Indexes of the shown tabs, in the full order. */
    shown: number[];
    /** Width of each shown tab, in the order of `shown`. */
    widths: number[];
    /** Left edge of the group, from the left edge of the bar. */
    left: number;
    /** Width of the whole group. */
    width: number;
}

export interface LayoutInput {
    /** Width each tab would take with its whole label, in the full order. */
    natural: number[];
    /** Index of the window's own tab; -1 when the window has none. */
    own: number;
    /** Width of the whole bar: the group is centred on it. */
    barWidth: number;
    /** The free space for the group: after the system buttons… */
    from: number;
    /** …and before the Layout button. */
    to: number;
}

/**
 * - While the tabs fit with their whole labels, each takes its own width and
 *   the group is centred on the bar.
 * - When they do not, the widest shrink first, down to a common width, so
 *   that the group fills the free space; a long name ends in an ellipsis.
 * - When even `MIN_TAB_WIDTH` each does not fit, only the start of the full
 *   order is shown, as many as fit, and the rest is cut off on the right. The
 *   own tab is always shown: when it is not among the start, it takes the
 *   last shown place.
 *
 * The group is centred on the bar and moved only as far as it must to stay
 * inside the free space.
 */
export function layoutTabs(input: LayoutInput): TabsLayout {
    const room = Math.max(0, input.to - input.from);
    const count = input.natural.length;
    const natural = input.natural.map(width => clamp(width, MIN_TAB_WIDTH, MAX_TAB_WIDTH));

    let shown = natural.map((_, index) => index);
    let widths: number[];
    if (count === 0) {
        widths = [];
    } else if (sum(natural) + gaps(count) <= room) {
        widths = natural;
    } else {
        const cap = waterLevel(natural, room - gaps(count));
        if (cap >= MIN_TAB_WIDTH) {
            widths = natural.map(width => Math.min(width, cap));
        } else {
            const fit = Math.max(1, Math.floor((room + TAB_GAP) / (MIN_TAB_WIDTH + TAB_GAP)));
            shown = shownIndexes(count, fit, input.own);
            const each = Math.max(MIN_TAB_WIDTH, Math.floor((room - gaps(shown.length)) / shown.length));
            widths = shown.map(index => Math.min(natural[index], each));
        }
    }
    const width = sum(widths) + gaps(widths.length);
    const centred = (input.barWidth - width) / 2;
    const left = Math.max(input.from, Math.min(centred, input.to - width));
    return { shown, widths, left: Math.round(left), width };
}

/**
 * The first `fit` tabs; when the own tab is not among them it takes the last
 * place. With a single place only the own tab is shown.
 */
export function shownIndexes(count: number, fit: number, own: number): number[] {
    const places = Math.min(count, Math.max(1, fit));
    const start = Array.from({ length: places }, (_, index) => index);
    if (own < 0 || own < places) {
        return start;
    }
    return [...start.slice(0, places - 1), own];
}

/**
 * The common width the widest tabs are cut down to so that all of them take
 * `room`: each tab narrower than it keeps its own width.
 */
export function waterLevel(widths: number[], room: number): number {
    const sorted = [...widths].sort((a, b) => a - b);
    let left = room;
    for (let index = 0; index < sorted.length; index++) {
        const rest = sorted.length - index;
        const level = left / rest;
        if (level <= sorted[index]) {
            return Math.floor(level);
        }
        left -= sorted[index];
    }
    return sorted.length ? sorted[sorted.length - 1] : 0;
}

function gaps(count: number): number {
    return Math.max(0, count - 1) * TAB_GAP;
}

function sum(values: number[]): number {
    return values.reduce((total, value) => total + value, 0);
}

function clamp(value: number, low: number, high: number): number {
    return Math.min(high, Math.max(low, Math.ceil(value)));
}
