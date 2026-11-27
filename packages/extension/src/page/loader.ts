/**
 * The page loader: the one script the line in `workbench.html` loads, from
 * `<global storage>/titlebar/loader.js`.
 *
 * FROZEN CONTRACT. Chromium may serve this file from its cache for as long as
 * the line stands, whatever version of Duet wrote it, so a change here may
 * never reach a window. Every version of the page and of the extension relies on it:
 *
 * - `current.json` next to it: `{"page": "page-<hash>.js"}`, read with `cache: 'no-store'`;
 * - a page version is a module next to it that exports `mount(ctx)`;
 *   `mount` returns `dispose`;
 * - `ctx.upgrade(name)` asks to replace the running version with `name`;
 * - versions are replaced one at a time: `dispose` of the running one, then
 *   the import of the new one, then its `mount`. A second import of the same
 *   address does not run the module again, so starting is the call of `mount`,
 *   and a return A → B → A works.
 *
 * Every address of a version differs, so the cache never serves a stale page.
 */

interface MountContext {
    upgrade(page: string): void;
}

interface PageModule {
    mount(ctx: MountContext): () => void;
}

const PAGE_NAME = /^page-[0-9a-f]{8,64}\.js$/;

const base = new URL('./', import.meta.url);
let running: { name: string; dispose: () => void } | null = null;
let queue: Promise<void> = Promise.resolve();

function swap(name: unknown): void {
    if (typeof name !== 'string' || !PAGE_NAME.test(name)) {
        console.error('[Duet] title bar: not a page version:', name);
        return;
    }
    queue = queue.then(async () => {
        if (running?.name === name) {
            return;
        }
        if (running) {
            const dispose = running.dispose;
            running = null;
            try {
                dispose();
            } catch (error) {
                console.error('[Duet] title bar: dispose failed:', error);
            }
        }
        const module = await import(new URL(name, base).href) as PageModule;
        running = { name, dispose: module.mount({ upgrade: swap }) };
    }).catch(error => console.error('[Duet] title bar: page not started:', error));
}

async function start(): Promise<void> {
    try {
        const response = await fetch(new URL('current.json', base).href, { cache: 'no-store' });
        const current = await response.json() as { page?: unknown };
        swap(current.page);
    } catch (error) {
        console.error('[Duet] title bar: no current page:', error);
    }
}

void start();

export {};
