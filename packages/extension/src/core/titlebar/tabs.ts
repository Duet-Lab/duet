import { ActiveIntent, activeRowText, rowNumber } from '../intents/active';
import { TitleBarTab, isCssColor } from './protocol';

/**
 * Colour of a window without one — a workspace window not opened by Duet's
 * button: dark grey, as the frame of an incognito window (decided by the user, D4).
 */
export const INCOGNITO_COLOR = '#3c4043';

/**
 * The tabs of the title bar: one per row of «Активная Работа», in its order.
 * The label is the row's text — emoji, number and name, without the ticket
 * number and without the red dot (`activeRowText`) — so a tab and its row
 * always carry the same number, the one Cmd+1…9 switches to. The tab of the
 * window that shows the bar is the active one.
 */
export function titleBarTabs(active: ActiveIntent[]): TitleBarTab[] {
    return active.map(row => {
        const text = activeRowText(row, rowNumber(active, row.ticket));
        return {
            key: row.ticket,
            label: row.icon ? `${row.icon} ${text.label}` : text.label,
            color: tabColor(row.color),
            active: row.own
        };
    });
}

/** The window colour as `#rrggbb`; the incognito grey when the window has none or it is not a plain colour. */
export function tabColor(color: string | null): string {
    const hex = color ? /^#([0-9a-f]{3}|[0-9a-f]{6}|[0-9a-f]{8})$/i.exec(color.trim())?.[1] : undefined;
    if (!hex) {
        return INCOGNITO_COLOR;
    }
    // `#abc` → `#aabbcc`; the alpha of `#rrggbbaa` is dropped: the tab is opaque
    const rgb = hex.length === 3 ? [...hex].map(digit => digit + digit).join('') : hex.slice(0, 6);
    const result = `#${rgb.toLowerCase()}`;
    return isCssColor(result) ? result : INCOGNITO_COLOR;
}
