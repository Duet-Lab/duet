import * as crypto from 'crypto';
import * as fs from 'fs';
import * as path from 'path';
import {
    BundleText, FormatProblem, PatchCommand, PatchState, WORKBENCH_CANDIDATES, WorkbenchLocation, planCommand, readPair, scriptLine
} from '../../core/titlebar/patch';
import { BUNDLE_KEY } from '../../core/titlebar/strip';
import { isPageName } from '../../core/titlebar/protocol';
import { vscodeFileUrl } from '../../core/titlebar/fileUrl';

/**
 * Reads and writes the patch of the program — `workbench.html`, on macOS the
 * workbench bundle, and `product.json` inside its installation — and keeps the
 * page files in the extension's global storage. The decisions are
 * `core/titlebar/patch.ts`.
 *
 * The only place where the extension writes outside its own files, and only
 * when the button is pressed.
 */

/** Files of the page in the global storage: `loader.js`, `current.json`, `page-<hash>.js`. */
export const STORAGE_FOLDER = 'titlebar';

/** How long a command waits for another window's command to finish: longer than a lock takes to go stale. */
const LOCK_WAIT_MS = 20_000;
const LOCK_RETRY_MS = 100;
/** A lock older than this is left over: a command takes well under a second. */
const LOCK_STALE_MS = 15_000;

/** Checksum of a text as the program counts it in `product.json`: SHA-256 of the UTF-8 bytes, base64 without `=`. */
export function checksumOf(text: string): string {
    return crypto.createHash('sha256').update(Buffer.from(text, 'utf8')).digest('base64').replace(/=+$/, '');
}

/** Checksum of the bundle, read as bytes in `latin1`: SHA-256 of those bytes, base64 without `=`. */
export function bundleChecksumOf(text: string): string {
    return crypto.createHash('sha256').update(Buffer.from(text, 'latin1')).digest('base64').replace(/=+$/, '');
}

/**
 * Where the program keeps `workbench.html` and its checksum; null for a
 * program Duet does not know. The bundle is named only on macOS, the one
 * place where its title bar getter runs.
 */
export function locateWorkbench(appRoot: string, platform: NodeJS.Platform = process.platform): WorkbenchLocation | null {
    const product = path.join(appRoot, 'product.json');
    const bundle = path.join(appRoot, 'out', ...BUNDLE_KEY.split('/'));
    for (const key of WORKBENCH_CANDIDATES) {
        const file = path.join(appRoot, 'out', ...key.split('/'));
        if (fs.existsSync(file) && fs.existsSync(product)) {
            return { file, key, product, bundle: platform === 'darwin' && fs.existsSync(bundle) ? bundle : null };
        }
    }
    return null;
}

export type StateReading =
    /** `strip`: whether the bundle takes part, i.e. the title bar grows when the tabs are on. */
    | { ok: true; state: PatchState; strip: boolean }
    | { ok: false; reason: string };

/** The state of the files as they lie on disk now. */
export async function readState(location: WorkbenchLocation): Promise<StateReading> {
    try {
        const [html, product, bundle] = await readFiles(location);
        const pair = readPair(html, product, location.key, checksumOf, bundle);
        return pair.ok ? { ok: true, state: pair.state, strip: !!pair.bundle } : { ok: false, reason: formatText(pair.problem) };
    } catch (error) {
        return { ok: false, reason: `не прочитать файлы VS Code: ${errorText(error)}` };
    }
}

async function readFiles(location: WorkbenchLocation): Promise<[string, string, BundleText | null]> {
    const [html, product, bundle] = await Promise.all([
        fs.promises.readFile(location.file, 'utf8'),
        fs.promises.readFile(location.product, 'utf8'),
        location.bundle ? fs.promises.readFile(location.bundle, 'latin1') : Promise.resolve(null)
    ]);
    return [html, product, bundle === null ? null : { text: bundle, key: BUNDLE_KEY, hash: bundleChecksumOf }];
}

export type CommandResult =
    /** The pair is in the state the command leads to: reload the window. */
    | { ok: true; state: PatchState; wrote: boolean }
    /** Nothing to reload; `message` is the one line to show. */
    | { ok: false; message: string };

/**
 * Run a command of the button in one critical section: take the lock, read
 * the files and decide anew, write `workbench.html`, the bundle and then
 * `product.json` (each through a temporary file and a rename), read them
 * again, and let the lock go. There is no rollback, which itself could fail: any state a cut-off
 * command leaves is recognised and finished by one press of the button.
 *
 * @param lockFile - the lock of the machine, `DuetData/titlebar.lock`
 * @param line - the `<script>` line `enable` writes
 */
export async function runCommand(
    command: PatchCommand,
    location: WorkbenchLocation,
    lockFile: string,
    line: string
): Promise<CommandResult> {
    let unlock: (() => void) | null;
    try {
        unlock = await lock(lockFile);
    } catch (error) {
        return { ok: false, message: `Вкладки в заголовке: ${errorText(error)}` };
    }
    if (!unlock) {
        return { ok: false, message: 'Другое окно сейчас включает или выключает вкладки в заголовке — попробуйте ещё раз.' };
    }
    try {
        let html: string;
        let product: string;
        let bundle: BundleText | null;
        try {
            [html, product, bundle] = await readFiles(location);
        } catch (error) {
            return { ok: false, message: `Вкладки в заголовке: не прочитать файлы VS Code — ${errorText(error)}` };
        }
        const plan = planCommand(command, html, product, location.key, line, checksumOf, bundle);
        if (plan.kind === 'nothing') {
            return { ok: true, state: plan.state, wrote: false };
        }
        if (plan.kind === 'refuse') {
            return {
                ok: false,
                message: plan.reason === 'format'
                    ? `Вкладки в заголовке не тронуты: ${formatText(plan.problem)}.`
                    : `Вкладки в заголовке: ${stateText(plan.state)} — сначала нажмите «${finishText(plan.state)}».`
            };
        }
        try {
            if (plan.html !== null) {
                await writeAtomic(location.file, plan.html);
            }
            if (plan.bundle !== null && location.bundle) {
                await writeAtomic(location.bundle, plan.bundle, 'latin1');
            }
            await writeAtomic(location.product, plan.product);
        } catch (error) {
            const after = await readState(location);
            const now = after.ok ? stateText(after.state) : after.reason;
            return { ok: false, message: `Вкладки в заголовке: ${writeErrorText(error)} Сейчас: ${now}.` };
        }
        const after = await readState(location);
        if (!after.ok) {
            return { ok: false, message: `Вкладки в заголовке: ${after.reason}.` };
        }
        if (after.state !== plan.expected) {
            return { ok: false, message: `Вкладки в заголовке: ожидалось «${stateText(plan.expected)}», а сейчас ${stateText(after.state)}.` };
        }
        return { ok: true, state: after.state, wrote: true };
    } finally {
        unlock();
    }
}

/**
 * Put the page this extension carries into the global storage: its version
 * file `page-<hash>.js` (kept if already there), the loader, and the pointer
 * `current.json` — written last, atomically, once the version file is whole.
 * Old versions are not removed: a live extension in another window may still
 * name any of them.
 *
 * @param bundle - `dist/page` of the extension
 * @returns the name of the page version
 */
export async function installPage(bundle: string, storage: string): Promise<string> {
    const [page, loader] = await Promise.all([
        fs.promises.readFile(path.join(bundle, 'titlebar.js'), 'utf8'),
        fs.promises.readFile(path.join(bundle, 'loader.js'), 'utf8')
    ]);
    const name = pageFileName(page);
    await fs.promises.mkdir(storage, { recursive: true });
    const versionFile = path.join(storage, name);
    if (await readOrNull(versionFile) !== page) {
        await writeAtomic(versionFile, page);
    }
    const loaderFile = path.join(storage, 'loader.js');
    if (await readOrNull(loaderFile) !== loader) {
        await writeAtomic(loaderFile, loader);
    }
    await writeAtomic(path.join(storage, 'current.json'), JSON.stringify({ page: name }) + '\n');
    return name;
}

/** Name of the version a page bundle is stored under. */
export function pageFileName(page: string): string {
    const name = `page-${crypto.createHash('sha256').update(page, 'utf8').digest('hex').slice(0, 16)}.js`;
    if (!isPageName(name)) {
        throw new Error(`bad page name ${name}`);
    }
    return name;
}

/** The line for `workbench.html`: it loads the loader from the global storage. */
export function lineFor(storage: string): string {
    return scriptLine(vscodeFileUrl(path.join(storage, 'loader.js')));
}

/** «включены», «выключены», … — for the one-line notices. */
export function stateText(state: PatchState): string {
    switch (state) {
        case 'on':
            return 'включены';
        case 'off':
            return 'выключены';
        case 'half-on':
            return 'включение не доведено';
        case 'half-off':
            return 'выключение не доведено';
    }
}

function finishText(state: PatchState): string {
    return state === 'half-on' ? 'Завершить включение вкладок' : 'Завершить выключение вкладок';
}

function formatText(problem: FormatProblem): string {
    switch (problem.kind) {
        case 'no-html-end':
            return 'формат VS Code изменился — в workbench.html нет </html>';
        case 'no-checksum':
            return `формат VS Code изменился — в product.json нет суммы ${problem.key}`;
        case 'checksum-not-unique':
            return `формат VS Code изменился — сумма ${problem.key} встречается в product.json ${problem.count} раз`;
        case 'unreadable-product':
            return 'формат VS Code изменился — product.json не читается как JSON';
    }
}

function writeErrorText(error: unknown): string {
    const code = (error as NodeJS.ErrnoException)?.code;
    const file = (error as NodeJS.ErrnoException)?.path ?? '';
    if (code === 'EROFS' || file.includes('/AppTranslocation/')) {
        return `VS Code запущен не из папки «Программы» (${file}) — перенесите его туда.`;
    }
    if (code === 'EACCES' || code === 'EPERM') {
        return `нет прав на запись ${file}.`;
    }
    return `запись не удалась — ${errorText(error)}.`;
}

function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error);
}

async function readOrNull(file: string): Promise<string | null> {
    try {
        return await fs.promises.readFile(file, 'utf8');
    } catch {
        return null;
    }
}

/** Write through a temporary file next to the target and a rename, so no reader sees half a file. */
async function writeAtomic(file: string, text: string, encoding: BufferEncoding = 'utf8'): Promise<void> {
    const temporary = `${file}.duet-${process.pid}.tmp`;
    try {
        await fs.promises.writeFile(temporary, text, encoding);
        await fs.promises.rename(temporary, file);
    } catch (error) {
        await fs.promises.unlink(temporary).catch(() => undefined);
        // The notice names the file that could not be written, not the temporary one
        if (error && typeof error === 'object') {
            (error as NodeJS.ErrnoException).path = file;
        }
        throw error;
    }
}

/**
 * Take the lock of the machine: a file holding the pid of its holder and a
 * random mark, created only if absent. A lock is free when its process is
 * gone, or when it is older than any command takes — a pid may belong to
 * another process after a restart. A stale lock is taken over by renaming it
 * aside first, so of two windows only one takes it over; the holder lets go
 * only of its own lock. Null when another window holds it for longer than
 * `LOCK_WAIT_MS`.
 */
async function lock(file: string): Promise<(() => void) | null> {
    await fs.promises.mkdir(path.dirname(file), { recursive: true });
    const mine = `${process.pid} ${crypto.randomBytes(8).toString('hex')}`;
    const until = Date.now() + LOCK_WAIT_MS;
    for (;;) {
        try {
            await fs.promises.writeFile(file, mine, { flag: 'wx' });
            return () => {
                try {
                    if (fs.readFileSync(file, 'utf8') === mine) {
                        fs.unlinkSync(file);
                    }
                } catch {
                    // already gone
                }
            };
        } catch (error) {
            if ((error as NodeJS.ErrnoException).code !== 'EEXIST') {
                throw error;
            }
        }
        const text = await readOrNull(file);
        if (text !== null && await isStale(file, text)) {
            await takeOver(file, text);
            continue;
        }
        if (Date.now() > until) {
            return null;
        }
        await new Promise(resolve => setTimeout(resolve, LOCK_RETRY_MS));
    }
}

/** A lock nobody holds any more: its process is gone, or it is older than `LOCK_STALE_MS`. */
async function isStale(file: string, text: string): Promise<boolean> {
    const age = await ageOf(file);
    if (age > LOCK_STALE_MS) {
        return true;
    }
    // An empty lock is one its holder is writing this moment
    return text !== '' && !isAlive(Number.parseInt(text, 10));
}

/**
 * Move a stale lock aside and remove it. If what was moved is not the lock
 * that was judged stale — another window took the lock over meanwhile — it is
 * put back, unless a lock already stands again.
 */
async function takeOver(file: string, stale: string): Promise<void> {
    const aside = `${file}.stale-${process.pid}-${crypto.randomBytes(4).toString('hex')}`;
    try {
        await fs.promises.rename(file, aside);
    } catch {
        return; // gone already
    }
    if (await readOrNull(aside) !== stale) {
        await fs.promises.link(aside, file).catch(() => undefined);
    }
    await fs.promises.unlink(aside).catch(() => undefined);
}

async function ageOf(file: string): Promise<number> {
    try {
        return Date.now() - (await fs.promises.stat(file)).mtimeMs;
    } catch {
        return Infinity;
    }
}

function isAlive(pid: number): boolean {
    if (!Number.isInteger(pid) || pid <= 0) {
        return false;
    }
    try {
        process.kill(pid, 0);
        return true;
    } catch (error) {
        return (error as NodeJS.ErrnoException).code === 'EPERM';
    }
}
