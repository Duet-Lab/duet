import * as fs from 'fs/promises';
import * as os from 'os';
import * as path from 'path';
import type { Dirent } from 'fs';

/**
 * FileSystem interface for dependency injection.
 *
 * Used by WorkspaceManager and other core modules.
 * Enables easy mocking in tests without vi.mock() hacks.
 */
export interface FileSystem {
    /** Check if path exists and is accessible */
    access(path: string): Promise<void>;

    /** Read file contents as UTF-8 string */
    readFile(path: string, encoding: 'utf8'): Promise<string>;

    /** Write UTF-8 string to file */
    writeFile(path: string, data: string, encoding: 'utf8'): Promise<void>;

    /** Create directory (with optional recursive flag) */
    mkdir(path: string, options?: { recursive?: boolean }): Promise<string | undefined>;

    /** Read directory entries with file type information */
    readdir(path: string, options: { withFileTypes: true }): Promise<Dirent[]>;

    /** Rename/move file or directory */
    rename(oldPath: string, newPath: string): Promise<void>;

    /** Write file atomically using tmp + rename. Prevents corruption on crash. */
    atomicWriteFile(filePath: string, data: string, encoding: 'utf8'): Promise<void>;

    /** Remove file (unlink) */
    unlink(path: string): Promise<void>;

    /** Size, modification time and kind of a path; rejects when it does not exist */
    stat(path: string): Promise<FileStat>;

    /** Read at most `bytes` bytes from the start of a file as UTF-8 */
    readHead(path: string, bytes: number): Promise<string>;

    /**
     * Give an existing file a second name (a hard link). Never overwrites:
     * rejects with `EEXIST` when `newPath` exists. Creating a file this way is
     * how a file appears complete under its name, or not at all.
     */
    link(existingPath: string, newPath: string): Promise<void>;

    /** Set the permission bits of a file or folder. Does nothing on Windows, which has no such bits. */
    chmod(path: string, mode: number): Promise<void>;

    /** The canonical absolute path: every symbolic link resolved. Rejects when the path does not exist */
    realpath(path: string): Promise<string>;
}

export interface FileStat {
    mtimeMs: number;
    size: number;
    isDirectory: boolean;
}

/**
 * Default implementation using Node.js fs/promises.
 * Use this in production code.
 */
export const nodeFs: FileSystem = {
    access: fs.access,
    readFile: (filePath, encoding) => fs.readFile(filePath, encoding),
    writeFile: (filePath, data, encoding) => fs.writeFile(filePath, data, encoding),
    mkdir: fs.mkdir,
    readdir: (dirPath, options) => fs.readdir(dirPath, options),
    rename: fs.rename,
    unlink: fs.unlink,
    stat: async (filePath) => {
        const stat = await fs.stat(filePath);
        return { mtimeMs: stat.mtimeMs, size: stat.size, isDirectory: stat.isDirectory() };
    },
    readHead: async (filePath, bytes) => {
        const handle = await fs.open(filePath, 'r');
        try {
            const buffer = Buffer.alloc(bytes);
            const { bytesRead } = await handle.read(buffer, 0, bytes, 0);
            return buffer.subarray(0, bytesRead).toString('utf8');
        } finally {
            await handle.close();
        }
    },
    link: (existingPath, newPath) => fs.link(existingPath, newPath),
    realpath: (target) => fs.realpath(target),
    chmod: async (filePath, mode) => {
        if (process.platform !== 'win32') {
            await fs.chmod(filePath, mode);
        }
    },
    atomicWriteFile: async (filePath, data, encoding) => {
        // Write to temp file in same directory (ensures same filesystem for atomic rename)
        const dir = path.dirname(filePath);
        const basename = path.basename(filePath);
        const tmpPath = path.join(dir, `.${basename}.${process.pid}.tmp`);

        try {
            await fs.writeFile(tmpPath, data, encoding);
            await fs.rename(tmpPath, filePath);
        } catch (error) {
            // Cleanup temp file on error
            try {
                await fs.unlink(tmpPath);
            } catch {
                // Ignore cleanup errors
            }
            throw error;
        }
    },
};

/**
 * Create a mock FileSystem for testing.
 * All methods throw by default - override only what your test needs.
 */
export function createMockFs(overrides: Partial<FileSystem> = {}): FileSystem {
    const notImplemented = (method: string) => () => {
        throw new Error(`MockFs: ${method} not implemented`);
    };

    return {
        access: overrides.access ?? notImplemented('access'),
        readFile: overrides.readFile ?? notImplemented('readFile'),
        writeFile: overrides.writeFile ?? notImplemented('writeFile'),
        mkdir: overrides.mkdir ?? notImplemented('mkdir'),
        readdir: overrides.readdir ?? notImplemented('readdir'),
        rename: overrides.rename ?? notImplemented('rename'),
        unlink: overrides.unlink ?? notImplemented('unlink'),
        stat: overrides.stat ?? notImplemented('stat'),
        readHead: overrides.readHead ?? notImplemented('readHead'),
        atomicWriteFile: overrides.atomicWriteFile ?? notImplemented('atomicWriteFile'),
        link: overrides.link ?? notImplemented('link'),
        chmod: overrides.chmod ?? notImplemented('chmod'),
        realpath: overrides.realpath ?? notImplemented('realpath'),
    };
}
