import { describe, it, expect } from 'vitest';
import * as path from 'path';
import { createMemFs, MemFs } from './helpers/memFs';
import {
    checkWrapper, launcherPath, planSetting, readiness, readWrapperInstall, sameLauncher, wrapperManifestPath, WrapperInstall, WrapperSettingStore
} from '../../core/agents/wrapperSetting';

const data = '/Users/me/DuetData';
const launcher = path.join(data, 'bin', 'claude-wrapper');

function install(mem: MemFs, protocol: unknown = 1): void {
    mem.files.set(launcher, '#!/bin/sh\n');
    mem.files.set(wrapperManifestPath(data), JSON.stringify({ protocol, hostVersion: '0.1.40', release: '0123456789abcdef' }));
    mem.dirs.add(path.dirname(launcher));
}

/** The user settings of the editor: one global value. */
function settings(initial?: unknown, failWrite = false): WrapperSettingStore & { value: unknown; writes: string[] } {
    const store = {
        value: initial,
        writes: [] as string[],
        globalValue: () => store.value,
        writeGlobal: async (value: string) => {
            if (failWrite) {
                throw new Error('Unable to write to User Settings');
            }
            store.writes.push(value);
            store.value = value;
        }
    };
    return store;
}

const installed: WrapperInstall = { launcher, launcherExists: true, protocol: 1, hostVersion: '0.1.40' };

describe('the launcher and its description', () => {
    it('bin/claude-wrapper, bin/claude-wrapper.exe on Windows', () => {
        expect(launcherPath(data, 'darwin')).toBe(launcher);
        expect(launcherPath('C:\\DuetData', 'win32').endsWith('claude-wrapper.exe')).toBe(true);
    });

    it('reads what Host installed; a missing or broken description has no protocol', async () => {
        const mem = createMemFs();
        expect(await readWrapperInstall(mem.fs, data, 'darwin')).toEqual({ launcher, launcherExists: false, protocol: null, hostVersion: null });
        install(mem);
        expect(await readWrapperInstall(mem.fs, data, 'darwin')).toEqual(installed);
        mem.files.set(wrapperManifestPath(data), '{"protocol": "1"');
        expect((await readWrapperInstall(mem.fs, data, 'darwin')).protocol).toBeNull();
        mem.files.set(wrapperManifestPath(data), '{"protocol": "1"}');
        expect((await readWrapperInstall(mem.fs, data, 'darwin')).protocol).toBeNull();
    });

    it('paths are compared normalized, and without case on Windows only', () => {
        expect(sameLauncher('/Users/me/DuetData/bin/../bin/claude-wrapper', launcher, 'darwin')).toBe(true);
        expect(sameLauncher('/users/me/duetdata/bin/claude-wrapper', launcher, 'darwin')).toBe(false);
        expect(sameLauncher('c:\\duetdata\\BIN\\claude-wrapper.exe', 'C:\\DuetData\\bin\\claude-wrapper.exe', 'win32')).toBe(true);
    });
});

describe('writing the setting', () => {
    it('an empty setting is written, one that is ours is kept, another program is not touched', () => {
        for (const empty of [undefined, null, '', '   ']) {
            expect(planSetting(installed, empty, 'darwin')).toBe('write');
        }
        expect(planSetting(installed, launcher, 'darwin')).toBe('keep');
        expect(planSetting(installed, '/opt/other/wrapper', 'darwin')).toBe('leave-foreign');
    });

    it('nothing is written while the wrapper is missing or speaks another protocol', () => {
        expect(planSetting({ ...installed, launcherExists: false }, undefined, 'darwin')).toBe('not-installed');
        expect(planSetting({ ...installed, protocol: null }, undefined, 'darwin')).toBe('not-installed');
        expect(planSetting({ ...installed, protocol: 2 }, undefined, 'darwin')).toBe('not-installed');
    });

    it('empty, own and foreign values through the whole procedure', async () => {
        const mem = createMemFs();
        install(mem);
        const empty = settings('');
        expect((await checkWrapper(mem.fs, data, 'darwin', empty)).readiness).toEqual({ ready: true });
        expect(empty.writes).toEqual([launcher]);

        const own = settings(launcher);
        expect((await checkWrapper(mem.fs, data, 'darwin', own)).action).toBe('keep');
        expect(own.writes).toEqual([]);

        const foreign = settings('/opt/other/wrapper');
        const check = await checkWrapper(mem.fs, data, 'darwin', foreign);
        expect(foreign.writes).toEqual([]);
        expect(foreign.value).toBe('/opt/other/wrapper');
        expect(check.readiness).toEqual({ ready: false, reason: 'В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента' });
    });

    it('a write that fails leaves the button not ready, with the error', async () => {
        const mem = createMemFs();
        install(mem);
        const check = await checkWrapper(mem.fs, data, 'darwin', settings(undefined, true));
        expect(check.writeError).toBe('Unable to write to User Settings');
        expect(check.readiness.ready).toBe(false);
    });
});

describe('readiness of the button', () => {
    it('missing, compatible and incompatible wrapper', () => {
        expect(readiness({ ...installed, launcherExists: false }, launcher, 'darwin'))
            .toEqual({ ready: false, reason: 'Обёртка Duet не установлена — разверните бэкенд в Duet Host' });
        expect(readiness({ ...installed, protocol: null }, launcher, 'darwin'))
            .toEqual({ ready: false, reason: 'Обёртка Duet не установлена — разверните бэкенд в Duet Host' });
        const other = readiness({ ...installed, protocol: 2 }, launcher, 'darwin');
        expect(other.ready).toBe(false);
        expect(!other.ready && other.reason.startsWith('Обёртка Duet другой версии')).toBe(true);
        expect(readiness(installed, launcher, 'darwin')).toEqual({ ready: true });
    });

    it('the window was open before Host deployed the backend: once the description appears the empty setting is written and the button is ready', async () => {
        const mem = createMemFs();
        const store = settings(undefined);
        const before = await checkWrapper(mem.fs, data, 'darwin', store);
        expect(before.action).toBe('not-installed');
        expect(before.readiness.ready).toBe(false);
        expect(store.writes).toEqual([]);

        install(mem); // Host deploys; the watcher of claude-wrapper.json runs the procedure again
        const after = await checkWrapper(mem.fs, data, 'darwin', store);
        expect(store.writes).toEqual([launcher]);
        expect(after.readiness).toEqual({ ready: true });
    });

    it('the description changes to another protocol: the button is no longer ready, the setting stays', async () => {
        const mem = createMemFs();
        install(mem);
        const store = settings(launcher);
        expect((await checkWrapper(mem.fs, data, 'darwin', store)).readiness.ready).toBe(true);
        install(mem, 2);
        const check = await checkWrapper(mem.fs, data, 'darwin', store);
        expect(check.readiness.ready).toBe(false);
        expect(store.value).toBe(launcher);
    });
});
