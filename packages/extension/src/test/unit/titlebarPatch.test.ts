import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import {
    LINE_MARKER, PatchState, WORKBENCH_CANDIDATES, WorkbenchLocation, hasLine, insertLine, planCommand, readChecksum, readPair, removeLine, scriptLine
} from '../../core/titlebar/patch';
import { checksumOf, installPage, lineFor, locateWorkbench, pageFileName, readState, runCommand } from '../../vscode/titlebar/patcher';

// `workbench.html` and the checksums of `product.json` of VS Code 1.148.0, byte for byte
const FIXTURES = path.join(__dirname, 'fixtures', 'titlebar');
const HTML = fs.readFileSync(path.join(FIXTURES, 'workbench.html'), 'utf8');
const PRODUCT = fs.readFileSync(path.join(FIXTURES, 'product.json'), 'utf8');
const KEY = 'vs/code/electron-browser/workbench/workbench.html';
const LINE = scriptLine('vscode-file://vscode-app/Users/me/Library/Application%20Support/Code/User/globalStorage/duet-org.duet/titlebar/loader.js');

function stateOf(html: string, product: string): PatchState | 'format' {
    const pair = readPair(html, product, KEY, checksumOf);
    return pair.ok ? pair.state : 'format';
}

function apply(command: 'enable' | 'disable' | 'finish', html: string, product: string): { html: string; product: string } {
    const plan = planCommand(command, html, product, KEY, LINE, checksumOf);
    if (plan.kind !== 'write') {
        throw new Error(`expected a write, got ${plan.kind}`);
    }
    return { html: plan.html ?? html, product: plan.product };
}

describe('the line in workbench.html', () => {
    it('the fixture is the one VS Code 1.148 checks', () => {
        expect(checksumOf(HTML)).toBe('Jy2ZZdrDEOIkNVFIGQnt5xfjEHfc0fqlvjQnLx8V7ck');
        expect(stateOf(HTML, PRODUCT)).toBe('off');
    });

    it('goes right before </html>, starts with the marker and loads the loader as a module', () => {
        const patched = insertLine(HTML, LINE) as string;
        expect(patched).toContain(`${LINE}\n</html>`);
        expect(LINE.startsWith(LINE_MARKER)).toBe(true);
        expect(LINE).toContain('<script type="module" src="vscode-file://vscode-app/Users/me/Library/Application%20Support/');
        expect(hasLine(patched)).toBe(true);
    });

    it('a second insert changes nothing', () => {
        const once = insertLine(HTML, LINE) as string;
        expect(insertLine(once, LINE)).toBe(once);
    });

    it('removing it gives back the original bytes', () => {
        expect(removeLine(insertLine(HTML, LINE) as string)).toBe(HTML);
    });

    it('a file without </html> gets no line', () => {
        expect(insertLine('<html><body></body>', LINE)).toBeNull();
    });

    it('a quote in the address cannot leave the attribute', () => {
        expect(scriptLine('a"b')).toContain('src="a&quot;b"');
    });
});

describe('the checksum in product.json', () => {
    it('is found under the key of the located file', () => {
        expect(readChecksum(PRODUCT, KEY)).toEqual({ checksum: 'Jy2ZZdrDEOIkNVFIGQnt5xfjEHfc0fqlvjQnLx8V7ck' });
    });

    it('is a problem when missing or not unique', () => {
        expect(readChecksum(PRODUCT, 'vs/code/electron-sandbox/workbench/workbench.html')).toEqual({
            problem: { kind: 'no-checksum', key: 'vs/code/electron-sandbox/workbench/workbench.html' }
        });
        const twice = PRODUCT.replace('"version"', '"copy": "Jy2ZZdrDEOIkNVFIGQnt5xfjEHfc0fqlvjQnLx8V7ck",\n\t"version"');
        expect(readChecksum(twice, KEY)).toEqual({ problem: { kind: 'checksum-not-unique', key: KEY, count: 2 } });
        expect(readChecksum('{ not json', KEY)).toEqual({ problem: { kind: 'unreadable-product' } });
    });
});

describe('commands on the pair', () => {
    it('enable then disable gives back both files byte for byte', () => {
        const on = apply('enable', HTML, PRODUCT);
        expect(stateOf(on.html, on.product)).toBe('on');
        // Only the checksum of workbench.html changed; the JSON was not written anew
        expect(on.product.split('\n').filter((line, at) => line !== PRODUCT.split('\n')[at])).toEqual([
            `\t\t"${KEY}": "${checksumOf(on.html)}",`
        ]);
        const off = apply('disable', on.html, on.product);
        expect(off.html).toBe(HTML);
        expect(off.product).toBe(PRODUCT);
    });

    it('a command already done does nothing', () => {
        const on = apply('enable', HTML, PRODUCT);
        expect(planCommand('enable', on.html, on.product, KEY, LINE, checksumOf)).toEqual({ kind: 'nothing', state: 'on' });
        expect(planCommand('disable', HTML, PRODUCT, KEY, LINE, checksumOf)).toEqual({ kind: 'nothing', state: 'off' });
    });

    it('an enabling cut short after workbench.html is half-on, and finish completes it', () => {
        const on = apply('enable', HTML, PRODUCT);
        // Only workbench.html was written
        expect(stateOf(on.html, PRODUCT)).toBe('half-on');
        expect(planCommand('enable', on.html, PRODUCT, KEY, LINE, checksumOf)).toEqual({ kind: 'refuse', reason: 'unfinished', state: 'half-on' });
        expect(planCommand('disable', on.html, PRODUCT, KEY, LINE, checksumOf)).toEqual({ kind: 'refuse', reason: 'unfinished', state: 'half-on' });
        const finished = apply('finish', on.html, PRODUCT);
        expect(finished.html).toBe(on.html);
        expect(stateOf(finished.html, finished.product)).toBe('on');
        expect(finished.product).toBe(on.product);
    });

    it('a disabling cut short after workbench.html is half-off, and finish completes it', () => {
        const on = apply('enable', HTML, PRODUCT);
        const off = apply('disable', on.html, on.product);
        expect(stateOf(off.html, on.product)).toBe('half-off');
        const finished = apply('finish', off.html, on.product);
        expect(stateOf(finished.html, finished.product)).toBe('off');
        expect(finished.product).toBe(PRODUCT);
    });

    it('finish on a consistent pair has nothing to do', () => {
        expect(planCommand('finish', HTML, PRODUCT, KEY, LINE, checksumOf)).toEqual({ kind: 'nothing', state: 'off' });
    });

    it('a changed format is refused by every command', () => {
        const noEnd = HTML.replace('</html>', '');
        for (const command of ['enable', 'disable', 'finish'] as const) {
            expect(planCommand(command, noEnd, PRODUCT, KEY, LINE, checksumOf)).toEqual({
                kind: 'refuse', reason: 'format', problem: { kind: 'no-html-end' }
            });
            expect(planCommand(command, HTML, PRODUCT, 'vs/other.html', LINE, checksumOf)).toMatchObject({ kind: 'refuse', reason: 'format' });
        }
    });

    it('files changed by someone else are confirmed by finish as they lie, not put back', () => {
        const foreign = HTML.replace('<body', '<body data-other="1"');
        expect(stateOf(foreign, PRODUCT)).toBe('half-off');
        const finished = apply('finish', foreign, PRODUCT);
        expect(finished.html).toBe(foreign);
        expect(stateOf(finished.html, finished.product)).toBe('off');
    });
});

describe('the patch on disk', () => {
    let root: string;
    let storage: string;
    let location: WorkbenchLocation;

    // The lock of the machine, `DuetData/titlebar.lock`
    const lockFile = () => path.join(root, 'DuetData', 'titlebar.lock');

    beforeEach(() => {
        root = fs.mkdtempSync(path.join(os.tmpdir(), 'duet-titlebar-'));
        const appRoot = path.join(root, 'App Name.app', 'Contents', 'Resources', 'app');
        fs.mkdirSync(path.join(appRoot, 'out', 'vs', 'code', 'electron-browser', 'workbench'), { recursive: true });
        fs.writeFileSync(path.join(appRoot, 'out', ...KEY.split('/')), HTML);
        fs.writeFileSync(path.join(appRoot, 'product.json'), PRODUCT);
        storage = path.join(root, 'globalStorage', 'duet-org.duet', 'titlebar');
        location = locateWorkbench(appRoot, 'darwin') as WorkbenchLocation;
    });

    afterEach(() => {
        fs.rmSync(root, { recursive: true, force: true });
    });

    it('locates workbench.html of VS Code and of Cursor with the key of its checksum', () => {
        expect(location.key).toBe(WORKBENCH_CANDIDATES[0]);
        const cursor = path.join(root, 'cursor');
        fs.mkdirSync(path.join(cursor, 'out', 'vs', 'code', 'electron-sandbox', 'workbench'), { recursive: true });
        fs.writeFileSync(path.join(cursor, 'out', 'vs', 'code', 'electron-sandbox', 'workbench', 'workbench.html'), HTML);
        fs.writeFileSync(path.join(cursor, 'product.json'), PRODUCT);
        expect(locateWorkbench(cursor)).toEqual({
            file: path.join(cursor, 'out', 'vs', 'code', 'electron-sandbox', 'workbench', 'workbench.html'),
            key: 'vs/code/electron-sandbox/workbench/workbench.html',
            product: path.join(cursor, 'product.json'),
            bundle: null
        });
        expect(locateWorkbench(path.join(root, 'nothing'))).toBeNull();
    });

    it('enable and disable round-trip the files and leave no lock', async () => {
        const line = lineFor(storage);
        expect(await runCommand('enable', location, lockFile(), line)).toEqual({ ok: true, state: 'on', wrote: true });
        expect(await readState(location)).toEqual({ ok: true, state: 'on', strip: false });
        expect(fs.readFileSync(location.file, 'utf8')).toContain('globalStorage/duet-org.duet/titlebar/loader.js');
        expect(await runCommand('enable', location, lockFile(), line)).toEqual({ ok: true, state: 'on', wrote: false });
        expect(await runCommand('disable', location, lockFile(), line)).toEqual({ ok: true, state: 'off', wrote: true });
        expect(fs.readFileSync(location.file, 'utf8')).toBe(HTML);
        expect(fs.readFileSync(location.product, 'utf8')).toBe(PRODUCT);
        expect(fs.readdirSync(path.dirname(lockFile()))).toEqual([]);
    });

    it('a cut-off enabling is finished by the button', async () => {
        const line = lineFor(storage);
        // The process stopped between the two writes
        fs.writeFileSync(location.file, insertLine(HTML, line) as string);
        expect(await readState(location)).toEqual({ ok: true, state: 'half-on', strip: false });
        const refused = await runCommand('enable', location, lockFile(), line);
        expect(refused).toMatchObject({ ok: false });
        expect((refused as { message: string }).message).toContain('включение не доведено');
        expect(await runCommand('finish', location, lockFile(), line)).toEqual({ ok: true, state: 'on', wrote: true });
    });

    it('a lock of a process that is gone is free; a live one makes the command wait', async () => {
        fs.mkdirSync(path.dirname(lockFile()), { recursive: true });
        fs.writeFileSync(lockFile(), '999999999');
        expect(await runCommand('enable', location, lockFile(), lineFor(storage))).toMatchObject({ ok: true, state: 'on' });

        fs.writeFileSync(lockFile(), String(process.pid));
        const pending = runCommand('disable', location, lockFile(), lineFor(storage));
        setTimeout(() => fs.unlinkSync(lockFile()), 300);
        expect(await pending).toEqual({ ok: true, state: 'off', wrote: true });
    });

    it('a command that waited for the lock acts on the pair as it is when it gets the lock', async () => {
        const line = lineFor(storage);
        fs.mkdirSync(path.dirname(lockFile()), { recursive: true });
        fs.writeFileSync(lockFile(), String(process.pid));
        const pending = runCommand('enable', location, lockFile(), line);
        // Meanwhile another window enables the tabs and lets the lock go
        setTimeout(() => {
            fs.writeFileSync(location.file, insertLine(HTML, line) as string);
            fs.writeFileSync(location.product, PRODUCT.replace(checksumOf(HTML), checksumOf(insertLine(HTML, line) as string)));
            fs.unlinkSync(lockFile());
        }, 200);
        expect(await pending).toEqual({ ok: true, state: 'on', wrote: false });
    });

    it('a lock older than fifteen seconds is free even when its pid is alive', async () => {
        fs.mkdirSync(path.dirname(lockFile()), { recursive: true });
        const stale = lockFile();
        fs.writeFileSync(stale, String(process.pid));
        const old = new Date(Date.now() - 16_000);
        fs.utimesSync(stale, old, old);
        expect(await runCommand('enable', location, lockFile(), lineFor(storage))).toMatchObject({ ok: true, state: 'on' });
        expect(fs.readdirSync(path.dirname(lockFile()))).toEqual([]);
    });

    it('two windows pressing at once over a stale lock both finish, one after the other', async () => {
        fs.mkdirSync(path.dirname(lockFile()), { recursive: true });
        fs.writeFileSync(lockFile(), '999999999');
        const results = await Promise.all([
            runCommand('enable', location, lockFile(), lineFor(storage)),
            runCommand('enable', location, lockFile(), lineFor(storage))
        ]);
        expect(results.map(result => result.ok)).toEqual([true, true]);
        expect(results.filter(result => result.ok && result.wrote)).toHaveLength(1);
        expect(await readState(location)).toEqual({ ok: true, state: 'on', strip: false });
        expect(fs.readdirSync(path.dirname(lockFile()))).toEqual([]);
    });

    it('a file that cannot be written is named, and nothing is reloaded', async () => {
        fs.chmodSync(path.dirname(location.file), 0o555);
        try {
            const result = await runCommand('enable', location, lockFile(), lineFor(storage));
            expect(result).toMatchObject({ ok: false });
            expect((result as { message: string }).message).toContain(`нет прав на запись ${location.file}.`);
            expect((result as { message: string }).message).toContain('выключены');
        } finally {
            fs.chmodSync(path.dirname(location.file), 0o755);
        }
        expect(fs.readFileSync(location.file, 'utf8')).toBe(HTML);
    });

    it('installs the page under its hash, the loader and the pointer to the version', async () => {
        const bundle = path.join(root, 'bundle');
        fs.mkdirSync(bundle);
        fs.writeFileSync(path.join(bundle, 'titlebar.js'), 'export function mount() { return () => {}; }');
        fs.writeFileSync(path.join(bundle, 'loader.js'), '// loader');
        const name = await installPage(bundle, storage);
        expect(name).toBe(pageFileName('export function mount() { return () => {}; }'));
        expect(name).toMatch(/^page-[0-9a-f]{16}\.js$/);
        expect(JSON.parse(fs.readFileSync(path.join(storage, 'current.json'), 'utf8'))).toEqual({ page: name });
        expect(fs.readFileSync(path.join(storage, 'loader.js'), 'utf8')).toBe('// loader');

        // A new version is added; the old one stays for the windows that may still name it
        fs.writeFileSync(path.join(bundle, 'titlebar.js'), 'export function mount() { return () => 1; }');
        const next = await installPage(bundle, storage);
        expect(next).not.toBe(name);
        expect(fs.existsSync(path.join(storage, name))).toBe(true);
        expect(fs.existsSync(path.join(storage, next))).toBe(true);
        expect(JSON.parse(fs.readFileSync(path.join(storage, 'current.json'), 'utf8'))).toEqual({ page: next });
    });
});
