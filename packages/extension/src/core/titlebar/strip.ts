/**
 * The wider strip under the tabs (DUE073): VS Code's title bar on macOS made
 * `STRIP_EXTRA` pixels taller by one edit of its workbench bundle, so the
 * coloured line under the tabs gets the extra height. Pure functions over the
 * text of the bundle, read as bytes (`latin1`) so no other byte can change.
 *
 * The edit goes only into the branch with the command center, where the stock
 * height is 35px; with the command center off the bar keeps its 32 or 28px and
 * the page needs no knowledge of the edit.
 */

/** How many pixels the title bar grows. */
export const STRIP_EXTRA = 12;

/** The bundle under `out/`, and the key of its checksum in `product.json`. */
export const BUNDLE_KEY = 'vs/workbench/workbench.desktop.main.js';

const MARK = '/*duet-titlebar*/';
const PLAIN = /\(this\.isCommandCenterVisible\?([\w$]+):this\.macTitlebarSize\)/g;
const PATCHED = /\(this\.isCommandCenterVisible\?([\w$]+)\+\d+\/\*duet-titlebar\*\/:this\.macTitlebarSize\)/g;

/**
 * - `plain`: the stock expression is there exactly once and there is no edit;
 * - `patched`: Duet's edit is there exactly once;
 * - `unsupported`: anything else, and then the bundle is left alone.
 */
export type StripState = 'plain' | 'patched' | 'unsupported';

export function stripState(text: string): StripState {
    const plain = count(text, PLAIN);
    const patched = count(text, PATCHED);
    if (plain === 1 && patched === 0) {
        return 'plain';
    }
    if (plain === 0 && patched === 1) {
        return 'patched';
    }
    return 'unsupported';
}

/** The bundle with the edit; call only on a `plain` one. */
export function applyStrip(text: string): string {
    return text.replace(PLAIN, (_, height: string) =>
        `(this.isCommandCenterVisible?${height}+${STRIP_EXTRA}${MARK}:this.macTitlebarSize)`);
}

/** The bundle without the edit, byte for byte as it was. */
export function removeStrip(text: string): string {
    return text.replace(PATCHED, (_, height: string) => `(this.isCommandCenterVisible?${height}:this.macTitlebarSize)`);
}

function count(text: string, pattern: RegExp): number {
    return text.match(pattern)?.length ?? 0;
}
