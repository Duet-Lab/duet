import { describe, it, expect, beforeEach, afterEach } from 'vitest';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { BundleText, PatchState, WorkbenchLocation, insertLine, planCommand, readPair, scriptLine } from '../../core/titlebar/patch';
import { BUNDLE_KEY, STRIP_EXTRA, applyStrip, removeStrip, stripState } from '../../core/titlebar/strip';
import { bundleChecksumOf, checksumOf, lineFor, locateWorkbench, readState, runCommand } from '../../vscode/titlebar/patcher';

// `workbench.html` and the checksums of `product.json` of VS Code 1.148.0, byte for byte
const FIXTURES = path.join(__dirname, 'fixtures', 'titlebar');
const HTML = fs.readFileSync(path.join(FIXTURES, 'workbench.html'), 'utf8');
const KEY = 'vs/code/electron-browser/workbench/workbench.html';
const LINE = scriptLine('vscode-file://vscode-app/Users/me/titlebar/loader.js');

// The title bar getter of macOS as it stands in the bundle of VS Code 1.148.0, in a bundle with a non-ASCII byte
const GETTER = 'get minimumHeight(){return Ht?(this.isCommandCenterVisible?Fye:this.macTitlebarSize)/(this.preventZoom?ev(we(this.element)):1):super.minimumHeight}get maximumHeight(){return this.minimumHeight}';
const BUNDLE = Buffer.from(`var s="é—";class X{${GETTER}}`, 'utf8').toString('latin1');
const PRODUCT = fs.readFileSync(path.join(FIXTURES, 'product.json'), 'utf8')
    .replace('xKJlIRvOGin4r5BHQOzAn3O8L2qlfr9sSWnc1uWM6QE', bundleChecksumOf(BUNDLE));

const bundleOf = (text: string): BundleText => ({ text, key: BUNDLE_KEY, hash: bundleChecksumOf });

function stateOf(html: string, product: string, bundle: string): PatchState | 'format' {
    const pair = readPair(html, product, KEY, checksumOf, bundleOf(bundle));
    return pair.ok ? pair.state : 'format';
}

function apply(command: 'enable' | 'disable' | 'finish', html: string, product: string, bundle: string) {
    const plan = planCommand(command, html, product, KEY, LINE, checksumOf, bundleOf(bundle));
    if (plan.kind !== 'write') {
        throw new Error(`expected a write, got ${plan.kind}`);
    }
    return { html: plan.html ?? html, bundle: plan.bundle ?? bundle, product: plan.product };
}

describe('the edit of the bundle', () => {
    it('adds the extra height to the branch with the command center only', () => {
        expect(stripState(BUNDLE)).toBe('plain');
        const patched = applyStrip(BUNDLE);
        expect(patched).toContain(`(this.isCommandCenterVisible?Fye+${STRIP_EXTRA}/*duet-titlebar*/:this.macTitlebarSize)/(this.preventZoom`);
        expect(stripState(patched)).toBe('patched');
    });

    it('taking it off gives back the bytes', () => {
        expect(removeStrip(applyStrip(BUNDLE))).toBe(BUNDLE);
    });

    it('knows an edit with another number as its own', () => {
        const older = applyStrip(BUNDLE).replace(`+${STRIP_EXTRA}/*`, '+20/*');
        expect(stripState(older)).toBe('patched');
        expect(removeStrip(older)).toBe(BUNDLE);
    });

    it('leaves alone a bundle without the expression, with two of them, or with both forms', () => {
        expect(stripState('var a=1;')).toBe('unsupported');
        expect(stripState(BUNDLE + BUNDLE)).toBe('unsupported');
        expect(stripState(BUNDLE + applyStrip(BUNDLE))).toBe('unsupported');
    });

    it('takes any minified name of the constant', () => {
        const renamed = BUNDLE.replace('?Fye:', '?$a1:');
        expect(stripState(renamed)).toBe('plain');
        expect(removeStrip(applyStrip(renamed))).toBe(renamed);
    });
});

describe('commands with the bundle', () => {
    it('enable then disable gives back all three files byte for byte', () => {
        const on = apply('enable', HTML, PRODUCT, BUNDLE);
        expect(stripState(on.bundle)).toBe('patched');
        expect(stateOf(on.html, on.product, on.bundle)).toBe('on');
        const off = apply('disable', on.html, on.product, on.bundle);
        expect(off.html).toBe(HTML);
        expect(off.bundle).toBe(BUNDLE);
        expect(off.product).toBe(PRODUCT);
        expect(stateOf(off.html, off.product, off.bundle)).toBe('off');
    });

    it('an enabling cut short after any file is half-on, and finish completes it', () => {
        const on = apply('enable', HTML, PRODUCT, BUNDLE);
        // After workbench.html; after the bundle
        for (const [bundle, product] of [[BUNDLE, PRODUCT], [on.bundle, PRODUCT]]) {
            expect(stateOf(on.html, product, bundle)).toBe('half-on');
            const finished = apply('finish', on.html, product, bundle);
            expect(finished).toEqual({ html: on.html, bundle: on.bundle, product: on.product });
        }
    });

    it('a disabling cut short after any file is half-off, and finish completes it', () => {
        const on = apply('enable', HTML, PRODUCT, BUNDLE);
        const off = apply('disable', on.html, on.product, on.bundle);
        for (const [bundle, product] of [[on.bundle, on.product], [BUNDLE, on.product]]) {
            expect(stateOf(off.html, product, bundle)).toBe('half-off');
            expect(apply('finish', off.html, product, bundle)).toEqual({ html: HTML, bundle: BUNDLE, product: PRODUCT });
        }
    });

    it('a bundle that cannot take the edit takes no part: the tabs work as without it', () => {
        const foreign = 'var a=1;';
        const on = apply('enable', HTML, PRODUCT, foreign);
        expect(on.bundle).toBe(foreign);
        expect(stateOf(on.html, on.product, foreign)).toBe('on');
        expect(readPair(on.html, on.product, KEY, checksumOf, bundleOf(foreign))).toMatchObject({ ok: true, bundle: null });
    });

    it('a bundle whose checksum product.json does not hold takes no part', () => {
        const product = PRODUCT.replace(`"${BUNDLE_KEY}"`, '"vs/other.js"');
        const on = apply('enable', HTML, product, BUNDLE);
        expect(on.bundle).toBe(BUNDLE);
        expect(stateOf(on.html, on.product, BUNDLE)).toBe('on');
    });
});

describe('the bundle on disk', () => {
    let root: string;
    let appRoot: string;
    let location: WorkbenchLocation;
    const lockFile = () => path.join(root, 'DuetData', 'titlebar.lock');

    beforeEach(() => {
        root = fs.mkdtempSync(path.join(os.tmpdir(), 'duet-strip-'));
        appRoot = path.join(root, 'app');
        fs.mkdirSync(path.join(appRoot, 'out', 'vs', 'code', 'electron-browser', 'workbench'), { recursive: true });
        fs.mkdirSync(path.join(appRoot, 'out', 'vs', 'workbench'), { recursive: true });
        fs.writeFileSync(path.join(appRoot, 'out', ...KEY.split('/')), HTML);
        fs.writeFileSync(path.join(appRoot, 'out', ...BUNDLE_KEY.split('/')), Buffer.from(BUNDLE, 'latin1'));
        fs.writeFileSync(path.join(appRoot, 'product.json'), PRODUCT);
        location = locateWorkbench(appRoot, 'darwin') as WorkbenchLocation;
    });

    afterEach(() => {
        fs.rmSync(root, { recursive: true, force: true });
    });

    it('is named on macOS only', () => {
        expect(location.bundle).toBe(path.join(appRoot, 'out', ...BUNDLE_KEY.split('/')));
        expect(locateWorkbench(appRoot, 'win32')?.bundle).toBeNull();
    });

    it('enable and disable round-trip all three files', async () => {
        const original = fs.readFileSync(location.bundle as string);
        const line = lineFor(path.join(root, 'storage'));
        expect(await runCommand('enable', location, lockFile(), line)).toEqual({ ok: true, state: 'on', wrote: true });
        expect(await readState(location)).toEqual({ ok: true, state: 'on', strip: true });
        expect(fs.readFileSync(location.bundle as string, 'latin1')).toContain(`+${STRIP_EXTRA}/*duet-titlebar*/`);
        expect(await runCommand('disable', location, lockFile(), line)).toEqual({ ok: true, state: 'off', wrote: true });
        expect(fs.readFileSync(location.bundle as string).equals(original)).toBe(true);
        expect(fs.readFileSync(location.file, 'utf8')).toBe(HTML);
        expect(fs.readFileSync(location.product, 'utf8')).toBe(PRODUCT);
    });
});
