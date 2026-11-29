import * as path from 'path';
import { FileSystem } from '../fs';
import { LAUNCH_PROTOCOL } from './launches';

/**
 * The setting `claudeCode.claudeProcessWrapper` of the editor (DUE069): the
 * program through which the Claude extension launches every `claude`. The
 * wrapper is one per machine, installed by Duet Host into `DuetData/bin/`; the
 * Duet extension of each editor only points the setting at it. The setting is
 * machine-scoped: only the user settings of the editor hold it.
 */
export const WRAPPER_SETTING_SECTION = 'claudeCode';
export const WRAPPER_SETTING_KEY = 'claudeProcessWrapper';
export const WRAPPER_SETTING = `${WRAPPER_SETTING_SECTION}.${WRAPPER_SETTING_KEY}`;

/** `DuetData/bin`. */
export function binFolder(duetDataPath: string): string {
    return path.join(duetDataPath, 'bin');
}

/** The launcher the setting points at: `bin/claude-wrapper`, `bin/claude-wrapper.exe` on Windows. */
export function launcherPath(duetDataPath: string, platform: NodeJS.Platform): string {
    return path.join(binFolder(duetDataPath), platform === 'win32' ? 'claude-wrapper.exe' : 'claude-wrapper');
}

/** `bin/claude-wrapper.json`: `{"protocol", "hostVersion", "release"}` of the installed wrapper. */
export const WRAPPER_MANIFEST = 'claude-wrapper.json';

export function wrapperManifestPath(duetDataPath: string): string {
    return path.join(binFolder(duetDataPath), WRAPPER_MANIFEST);
}

/** What lies in `DuetData/bin/`. */
export interface WrapperInstall {
    launcher: string;
    launcherExists: boolean;
    /** `protocol` of `claude-wrapper.json`; null when the file is missing, unreadable or has no numeric `protocol`. */
    protocol: number | null;
    hostVersion: string | null;
}

export async function readWrapperInstall(fs: FileSystem, duetDataPath: string, platform: NodeJS.Platform): Promise<WrapperInstall> {
    const launcher = launcherPath(duetDataPath, platform);
    let launcherExists = false;
    try {
        launcherExists = !(await fs.stat(launcher)).isDirectory;
    } catch {
        launcherExists = false;
    }
    let protocol: number | null = null;
    let hostVersion: string | null = null;
    try {
        const data: unknown = JSON.parse(await fs.readFile(wrapperManifestPath(duetDataPath), 'utf8'));
        if (typeof data === 'object' && data !== null && !Array.isArray(data)) {
            const record = data as Record<string, unknown>;
            protocol = typeof record.protocol === 'number' ? record.protocol : null;
            hostVersion = typeof record.hostVersion === 'string' ? record.hostVersion : null;
        }
    } catch {
        // missing or not JSON: not installed
    }
    return { launcher, launcherExists, protocol, hostVersion };
}

/** Whether two paths name one file: normalized, and on Windows without regard to case. */
export function sameLauncher(a: string, b: string, platform: NodeJS.Platform): boolean {
    const norm = (p: string) => {
        const normalized = (platform === 'win32' ? path.win32 : path.posix).normalize(p.trim());
        return platform === 'win32' ? normalized.toLowerCase() : normalized;
    };
    return norm(a) === norm(b);
}

/** An empty global value: not set, or only white space. */
export function isEmptySetting(value: unknown): boolean {
    return value === undefined || value === null || (typeof value === 'string' && value.trim() === '');
}

export type SettingAction = 'write' | 'keep' | 'leave-foreign' | 'not-installed';

/**
 * What to do with the global value of the setting: point an empty one at the
 * launcher; keep one that already points there; never touch a value that names
 * another program. Nothing is written while the wrapper is not installed in a
 * version this extension speaks: a setting that names a missing program would
 * break every launch of Claude.
 */
export function planSetting(install: WrapperInstall, globalValue: unknown, platform: NodeJS.Platform): SettingAction {
    if (!install.launcherExists || install.protocol !== LAUNCH_PROTOCOL) {
        return 'not-installed';
    }
    if (isEmptySetting(globalValue)) {
        return 'write';
    }
    return typeof globalValue === 'string' && sameLauncher(globalValue, install.launcher, platform) ? 'keep' : 'leave-foreign';
}

export type Readiness = { ready: true } | { ready: false; reason: string };

/**
 * Whether the button can launch an agent chat: the launcher exists,
 * `claude-wrapper.json` names the protocol of this extension, and the global
 * setting points at the launcher. Otherwise the reason, as the button says it.
 */
export function readiness(install: WrapperInstall, globalValue: unknown, platform: NodeJS.Platform): Readiness {
    if (!install.launcherExists || install.protocol === null) {
        return { ready: false, reason: 'Обёртка Duet не установлена — разверните бэкенд в Duet Host' };
    }
    if (install.protocol !== LAUNCH_PROTOCOL) {
        return {
            ready: false,
            reason: `Обёртка Duet другой версии: протокол ${install.protocol}, а расширение Duet знает протокол ${LAUNCH_PROTOCOL} — `
                + 'обновите Duet Host и расширение Duet до одной версии'
        };
    }
    if (isEmptySetting(globalValue)) {
        return { ready: false, reason: `Настройка ${WRAPPER_SETTING} пуста, а записать в неё путь к обёртке Duet не удалось` };
    }
    if (typeof globalValue !== 'string' || !sameLauncher(globalValue, install.launcher, platform)) {
        return { ready: false, reason: `В ${WRAPPER_SETTING} указана другая программа — Duet не может выбрать агента` };
    }
    return { ready: true };
}

/** The global value of the setting, as the editor holds it. */
export interface WrapperSettingStore {
    globalValue(): unknown;
    writeGlobal(value: string): Promise<void>;
}

export interface WrapperCheck {
    install: WrapperInstall;
    action: SettingAction;
    /** Why writing the setting failed, when it was tried and failed. */
    writeError: string | null;
    readiness: Readiness;
}

/**
 * The whole procedure, run at activation, whenever `claude-wrapper.json`
 * appears or changes, and at a press of the button: read `bin/`, write the
 * launcher into an empty global setting, tell whether the button is ready.
 */
export async function checkWrapper(
    fs: FileSystem,
    duetDataPath: string,
    platform: NodeJS.Platform,
    store: WrapperSettingStore
): Promise<WrapperCheck> {
    const install = await readWrapperInstall(fs, duetDataPath, platform);
    const action = planSetting(install, store.globalValue(), platform);
    let writeError: string | null = null;
    if (action === 'write') {
        try {
            await store.writeGlobal(install.launcher);
        } catch (error) {
            writeError = error instanceof Error ? error.message : String(error);
        }
    }
    return { install, action, writeError, readiness: readiness(install, store.globalValue(), platform) };
}
