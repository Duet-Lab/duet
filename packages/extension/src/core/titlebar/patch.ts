/**
 * The patch of the program: one `<script>` line in its `workbench.html`, on
 * macOS the taller title bar in its workbench bundle (`strip.ts`, DUE073), and
 * the checksums of those files in its `product.json`. Pure functions over the
 * text of the files; reading, writing and locking are
 * `vscode/titlebar/patcher.ts`.
 *
 * Whether the tabs are on is told by the files, never by a stored flag: after
 * an update of the program the line is gone and the state is honestly «off».
 * The line also tells which way an unfinished command was going: `enable`
 * and `finish` of an enabling put the edit into the bundle, `disable` and
 * `finish` of a disabling take it off.
 */

import { StripState, applyStrip, removeStrip, stripState } from './strip';

/** Where `workbench.html` lies under `<appRoot>/out/`: VS Code, VSCodium, Positron, Antigravity IDE; then Cursor. */
export const WORKBENCH_CANDIDATES: readonly string[] = [
    'vs/code/electron-browser/workbench/workbench.html',
    'vs/code/electron-sandbox/workbench/workbench.html'
];

/** Starts the line Duet adds; the line is found and removed by it. */
export const LINE_MARKER = '<!-- duet-titlebar -->';

/** The program's workbench file and its key among the checksums of `product.json`. */
export interface WorkbenchLocation {
    /** Absolute path of `workbench.html`. */
    file: string;
    /** Its path relative to `out/`, which is its key in `checksums`. */
    key: string;
    /** Absolute path of `product.json`. */
    product: string;
    /** Absolute path of the workbench bundle when the title bar may grow there (macOS), else null. */
    bundle: string | null;
}

/** The bundle as read: its text (bytes as `latin1`), the key of its checksum and how the program counts that checksum. */
export interface BundleText {
    text: string;
    key: string;
    hash: (text: string) => string;
}

/** A bundle that takes part in the patch: its edit can be made or taken off, and its checksum is in `product.json`. */
interface BundleReading extends BundleText {
    checksum: string;
    strip: Exclude<StripState, 'unsupported'>;
}

/**
 * - `off`: no Duet line, and the checksum matches the file;
 * - `on`: the Duet line, and the checksum matches;
 * - `half-on`: the Duet line, but the checksum is not of this file — an
 *   enabling was cut short after `workbench.html`, or someone else changed the files;
 * - `half-off`: the same for a disabling.
 */
export type PatchState = 'off' | 'on' | 'half-on' | 'half-off';

export type PatchCommand = 'enable' | 'disable' | 'finish';

/** What is wrong with the files when no command may touch them. */
export type FormatProblem =
    | { kind: 'no-html-end' }
    | { kind: 'no-checksum'; key: string }
    | { kind: 'checksum-not-unique'; key: string; count: number }
    | { kind: 'unreadable-product' };

export type PairReading =
    | { ok: true; state: PatchState; checksum: string; bundle: BundleReading | null }
    | { ok: false; problem: FormatProblem };

/** The line that loads the page loader. */
export function scriptLine(loaderUrl: string): string {
    return `${LINE_MARKER}<script type="module" src="${escapeAttribute(loaderUrl)}"></script>`;
}

export function hasLine(html: string): boolean {
    return html.includes(LINE_MARKER);
}

/**
 * The file with the line put right before the last `</html>`, followed by a
 * line break; null when the file has no `</html>`. A file that already has the
 * line is returned as it is.
 */
export function insertLine(html: string, line: string): string | null {
    if (hasLine(html)) {
        return html;
    }
    const end = html.lastIndexOf('</html>');
    return end === -1 ? null : `${html.slice(0, end)}${line}\n${html.slice(end)}`;
}

/**
 * The file without every Duet line: from the marker through its `</script>`
 * and the line break after it. Removing what `insertLine` added gives back
 * the original bytes.
 */
export function removeLine(html: string): string {
    let result = html;
    for (let start = result.indexOf(LINE_MARKER); start !== -1; start = result.indexOf(LINE_MARKER)) {
        const close = result.indexOf('</script>', start);
        let end = close === -1 ? result.indexOf('\n', start) : close + '</script>'.length;
        if (end === -1) {
            end = result.length;
        }
        if (result[end] === '\n') {
            end += 1;
        }
        result = result.slice(0, start) + result.slice(end);
    }
    return result;
}

/** The checksum `product.json` holds for the key, or the problem. */
export function readChecksum(productText: string, key: string): { checksum: string } | { problem: FormatProblem } {
    let data: unknown;
    try {
        data = JSON.parse(productText);
    } catch {
        return { problem: { kind: 'unreadable-product' } };
    }
    const checksums = typeof data === 'object' && data !== null ? (data as Record<string, unknown>).checksums : undefined;
    const checksum = typeof checksums === 'object' && checksums !== null ? (checksums as Record<string, unknown>)[key] : undefined;
    if (typeof checksum !== 'string' || !checksum) {
        return { problem: { kind: 'no-checksum', key } };
    }
    const count = occurrences(productText, checksum);
    return count === 1 ? { checksum } : { problem: { kind: 'checksum-not-unique', key, count } };
}

/**
 * State of the files. The line decides the side; the state is consistent
 * when every checksum matches its file. `product.json` is written last, so a
 * command cut off before it always leaves a checksum that does not match.
 *
 * @param hash - the checksum of a text as the program counts it: SHA-256 of
 *               its UTF-8 bytes, in base64 without `=` (`patcher.ts:checksumOf`)
 * @param bundle - the workbench bundle, when the title bar may grow there; a
 *                 bundle whose edit cannot be made or whose checksum is not
 *                 found once takes no part, and the tabs work as without it
 */
export function readPair(
    html: string,
    productText: string,
    key: string,
    hash: (text: string) => string,
    bundle?: BundleText | null
): PairReading {
    if (html.lastIndexOf('</html>') === -1) {
        return { ok: false, problem: { kind: 'no-html-end' } };
    }
    const found = readChecksum(productText, key);
    if ('problem' in found) {
        return { ok: false, problem: found.problem };
    }
    const taking = bundle ? bundleReading(productText, bundle) : null;
    const line = hasLine(html);
    const consistent = found.checksum === hash(html) && (!taking || taking.checksum === taking.hash(taking.text));
    const state: PatchState = line ? (consistent ? 'on' : 'half-on') : (consistent ? 'off' : 'half-off');
    return { ok: true, state, checksum: found.checksum, bundle: taking };
}

function bundleReading(productText: string, bundle: BundleText): BundleReading | null {
    const strip = stripState(bundle.text);
    if (strip === 'unsupported') {
        return null;
    }
    const found = readChecksum(productText, bundle.key);
    return 'problem' in found ? null : { ...bundle, checksum: found.checksum, strip };
}

/**
 * What a command does to the pair as it was read under the lock — what the
 * button showed does not matter, the pair may have changed while the window
 * waited for the lock.
 *
 * - `enable` and `disable` need a consistent pair, and do nothing when it is
 *   already in the state they lead to;
 * - `finish` writes into `product.json` the checksum of the `workbench.html`
 *   that lies on disk and touches nothing else; on a consistent pair there is
 *   nothing to finish.
 *
 * Only one occurrence of the old checksum is replaced in the text of
 * `product.json`, and the JSON is never written anew, so `enable` then
 * `disable` give back both files byte for byte.
 */
export type PatchPlan =
    | { kind: 'nothing'; state: PatchState }
    | { kind: 'write'; html: string | null; bundle: string | null; product: string; expected: PatchState }
    | { kind: 'refuse'; reason: 'unfinished'; state: PatchState }
    | { kind: 'refuse'; reason: 'format'; problem: FormatProblem };

export function planCommand(
    command: PatchCommand,
    html: string,
    productText: string,
    key: string,
    line: string,
    hash: (text: string) => string,
    bundle?: BundleText | null
): PatchPlan {
    const pair = readPair(html, productText, key, hash, bundle);
    if (!pair.ok) {
        return { kind: 'refuse', reason: 'format', problem: pair.problem };
    }
    const { state, checksum } = pair;
    const taking = pair.bundle;
    // The bundle brought to a side, and product.json with the checksums of what will lie on disk
    const bundleFor = (on: boolean): string | null => {
        if (!taking) {
            return null;
        }
        return on ? (taking.strip === 'plain' ? applyStrip(taking.text) : taking.text)
            : (taking.strip === 'patched' ? removeStrip(taking.text) : taking.text);
    };
    const productFor = (nextHtml: string, nextBundle: string | null): string => {
        const withHtml = productText.replace(checksum, () => hash(nextHtml));
        return taking && nextBundle !== null
            ? withHtml.replace(taking.checksum, () => taking.hash(nextBundle))
            : withHtml;
    };
    const changed = (next: string | null): string | null => (taking && next !== taking.text ? next : null);

    if (command === 'finish') {
        if (state === 'on' || state === 'off') {
            return { kind: 'nothing', state };
        }
        const nextBundle = bundleFor(state === 'half-on');
        return {
            kind: 'write',
            html: null,
            bundle: changed(nextBundle),
            product: productFor(html, nextBundle),
            expected: state === 'half-on' ? 'on' : 'off'
        };
    }

    if (state === 'half-on' || state === 'half-off') {
        return { kind: 'refuse', reason: 'unfinished', state };
    }
    const target: PatchState = command === 'enable' ? 'on' : 'off';
    if (state === target) {
        return { kind: 'nothing', state };
    }
    const next = command === 'enable' ? insertLine(html, line) : removeLine(html);
    if (next === null) {
        return { kind: 'refuse', reason: 'format', problem: { kind: 'no-html-end' } };
    }
    const nextBundle = bundleFor(command === 'enable');
    return { kind: 'write', html: next, bundle: changed(nextBundle), product: productFor(next, nextBundle), expected: target };
}

/** The state the command shown on the button leads from. */
export function commandFor(state: PatchState): PatchCommand {
    switch (state) {
        case 'off':
            return 'enable';
        case 'on':
            return 'disable';
        default:
            return 'finish';
    }
}

function occurrences(text: string, part: string): number {
    let count = 0;
    for (let at = text.indexOf(part); at !== -1; at = text.indexOf(part, at + part.length)) {
        count += 1;
    }
    return count;
}

function escapeAttribute(value: string): string {
    return value.replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}
