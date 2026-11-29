import type { Dirent } from 'fs';
import * as path from 'path';
import { FileSystem } from '../../../core/fs';

/**
 * In-memory FileSystem for unit tests: files and folders in maps, with counters
 * for the calls a test wants to assert on.
 */
export interface MemFs {
    fs: FileSystem;
    files: Map<string, string>;
    dirs: Set<string>;
    /** Permission bits set through `chmod`, by path. */
    modes: Map<string, number>;
    /** Bump the modification time of a file, as an edit would. */
    touch(filePath: string): void;
    calls: { readHead: number; stat: number; readdir: number; writeFile: number; atomicWriteFile: number };
}

export function createMemFs(initialFiles: Record<string, string> = {}, initialDirs: string[] = []): MemFs {
    const files = new Map<string, string>();
    const dirs = new Set<string>();
    const mtimes = new Map<string, number>();
    const modes = new Map<string, number>();
    const calls = { readHead: 0, stat: 0, readdir: 0, writeFile: 0, atomicWriteFile: 0 };
    let clock = 1000;

    const addDir = (dir: string): void => {
        let current = dir;
        while (current && current !== path.dirname(current) && !dirs.has(current)) {
            dirs.add(current);
            // A folder changes when an entry comes or goes, as on a real disk
            mtimes.set(path.dirname(current), ++clock);
            current = path.dirname(current);
        }
    };
    const put = (filePath: string, data: string): void => {
        addDir(path.dirname(filePath));
        files.set(filePath, data);
        mtimes.set(filePath, ++clock);
    };
    const missing = (target: string): NodeJS.ErrnoException => {
        const error: NodeJS.ErrnoException = new Error(`ENOENT: ${target}`);
        error.code = 'ENOENT';
        return error;
    };

    for (const [filePath, data] of Object.entries(initialFiles)) {
        put(filePath, data);
    }
    initialDirs.forEach(addDir);

    const fs: FileSystem = {
        access: async (target) => {
            if (!files.has(target) && !dirs.has(target)) {
                throw missing(target);
            }
        },
        readFile: async (target) => {
            const data = files.get(target);
            if (data === undefined) {
                throw missing(target);
            }
            return data;
        },
        writeFile: async (target, data) => {
            calls.writeFile++;
            if (!dirs.has(path.dirname(target))) {
                throw missing(path.dirname(target));
            }
            put(target, data);
        },
        atomicWriteFile: async (target, data) => {
            calls.atomicWriteFile++;
            if (!dirs.has(path.dirname(target))) {
                throw missing(path.dirname(target));
            }
            put(target, data);
        },
        mkdir: async (target) => {
            addDir(target);
            return undefined;
        },
        readdir: async (target) => {
            calls.readdir++;
            if (!dirs.has(target)) {
                throw missing(target);
            }
            const entry = (name: string, isDir: boolean): Dirent => ({
                name,
                isDirectory: () => isDir,
                isFile: () => !isDir
            } as unknown as Dirent);
            return [
                ...[...dirs].filter(d => d !== target && path.dirname(d) === target)
                    .map(d => entry(path.basename(d), true)),
                ...[...files.keys()].filter(f => path.dirname(f) === target)
                    .map(f => entry(path.basename(f), false))
            ];
        },
        rename: async (from, to) => {
            if (files.has(to) || dirs.has(to)) {
                const error: NodeJS.ErrnoException = new Error(`EEXIST: ${to}`);
                error.code = 'EEXIST';
                throw error;
            }
            if (files.has(from)) {
                put(to, files.get(from)!);
                files.delete(from);
                if (modes.has(from)) {
                    modes.set(to, modes.get(from)!);
                    modes.delete(from);
                }
                return;
            }
            if (!dirs.has(from)) {
                throw missing(from);
            }
            if (!dirs.has(path.dirname(to))) {
                throw missing(path.dirname(to));
            }
            mtimes.set(path.dirname(from), ++clock);
            mtimes.set(path.dirname(to), ++clock);
            for (const dir of [...dirs]) {
                if (dir === from || dir.startsWith(from + path.sep)) {
                    dirs.delete(dir);
                    dirs.add(to + dir.slice(from.length));
                }
            }
            for (const [filePath, data] of [...files]) {
                if (filePath.startsWith(from + path.sep)) {
                    files.delete(filePath);
                    files.set(to + filePath.slice(from.length), data);
                    mtimes.set(to + filePath.slice(from.length), mtimes.get(filePath) ?? ++clock);
                }
            }
        },
        unlink: async (target) => {
            if (!files.delete(target)) {
                throw missing(target);
            }
        },
        // A file of this disk is its text, so a second name is a copy: nothing writes a linked file again
        link: async (from, to) => {
            const data = files.get(from);
            if (data === undefined) {
                throw missing(from);
            }
            if (files.has(to) || dirs.has(to)) {
                const error: NodeJS.ErrnoException = new Error(`EEXIST: ${to}`);
                error.code = 'EEXIST';
                throw error;
            }
            put(to, data);
            if (modes.has(from)) {
                modes.set(to, modes.get(from)!);
            }
        },
        // No links on this disk: an existing path is its own real path
        realpath: async (target) => {
            if (!files.has(target) && !dirs.has(target)) {
                throw missing(target);
            }
            return target;
        },
        chmod: async (target, mode) => {
            if (!files.has(target) && !dirs.has(target)) {
                throw missing(target);
            }
            modes.set(target, mode);
        },
        stat: async (target) => {
            calls.stat++;
            if (files.has(target)) {
                return { mtimeMs: mtimes.get(target) ?? 0, size: files.get(target)!.length, isDirectory: false };
            }
            if (dirs.has(target)) {
                return { mtimeMs: mtimes.get(target) ?? 0, size: 0, isDirectory: true };
            }
            throw missing(target);
        },
        readHead: async (target, bytes) => {
            calls.readHead++;
            const data = files.get(target);
            if (data === undefined) {
                throw missing(target);
            }
            return data.slice(0, bytes);
        }
    };

    return {
        fs,
        files,
        dirs,
        modes,
        calls,
        touch: (filePath) => { mtimes.set(filePath, ++clock); }
    };
}

/**
 * The files of a workspace folder as they lie on disk since DUE063: a
 * `context.json` with its `version`, and an `INDEX.md` whose frontmatter
 * carries `name`, `icon` and `ticket-code`.
 */
export function workspaceFiles(
    folder: string,
    fields: { name: string; icon?: string; ticketCode?: string; meta?: boolean }
): Record<string, string> {
    const front = ['---', 'folder-type: workspace', `name: ${fields.name}`];
    if (fields.icon) {
        front.push(`icon: ${fields.icon}`);
    }
    if (fields.ticketCode) {
        front.push(`ticket-code: ${fields.ticketCode}`);
    }
    front.push('---', `# ${fields.name}`, '');
    return {
        [path.join(folder, 'context.json')]: JSON.stringify(fields.meta ? { version: 4, meta: true } : { version: 4 }),
        [path.join(folder, 'INDEX.md')]: front.join('\n')
    };
}
