import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { WebSocket } from 'ws';
import { ActiveIntent } from '../../core/intents/active';
import { ExtensionMessage, channelUrl } from '../../core/titlebar/protocol';

const executed: unknown[][] = [];
vi.mock('vscode', () => ({
    commands: { executeCommand: vi.fn(async (...args: unknown[]) => { executed.push(args); }) },
    window: { showWarningMessage: vi.fn(), showInformationMessage: vi.fn() }
}));

import { TitleBarChannel } from '../../vscode/titlebar/channel';
import { IntentsRuntime } from '../../vscode/intents/IntentsRuntime';

const PAGE = 'page-0123456789abcdef.js';

function row(ticket: string, own = false): ActiveIntent {
    return {
        subject: 'intent', ticket, folder: `${ticket}_Name`, name: 'Name', icon: '', workspace: 'Lab',
        workspaceFile: `/w/${ticket}.code-workspace`, color: '#1f6f43', own, pending: false
    };
}

/** The part of the runtime the channel uses: the rows, their change event, the order. */
class FakeRuntime {
    rows: ActiveIntent[] = [];
    saved: string[][] = [];
    private listeners: (() => void)[] = [];
    getActive() { return this.rows; }
    onDidChange(listener: () => void) {
        this.listeners.push(listener);
        return { dispose: () => { this.listeners = this.listeners.filter(item => item !== listener); } };
    }
    async saveActiveOrder(keys: string[]) {
        this.saved.push(keys);
        this.rows = keys.map(key => this.rows.find(item => item.ticket === key) as ActiveIntent);
        this.set(this.rows);
    }
    set(rows: ActiveIntent[]) {
        this.rows = rows;
        this.listeners.forEach(listener => listener());
    }
}

/** A page: connects with the token of the handshake file and collects what the extension sends. */
async function page(storage: string, origin = 'vscode-file://vscode-app') {
    const handshake = JSON.parse(fs.readFileSync(path.join(storage, 'titlebar.json'), 'utf8'));
    const socket = new WebSocket(channelUrl(handshake), { origin });
    const received: ExtensionMessage[] = [];
    socket.on('message', data => received.push(JSON.parse(String(data))));
    await new Promise((resolve, reject) => { socket.once('open', resolve); socket.once('error', reject); });
    const next = async (count: number) => {
        for (let i = 0; i < 100 && received.length < count; i++) {
            await new Promise(resolve => setTimeout(resolve, 10));
        }
        return received;
    };
    const say = (message: object) => socket.send(JSON.stringify(message));
    return { socket, received, next, say };
}

describe('the channel server of a window', () => {
    let storage: string;
    let runtime: FakeRuntime;
    let channel: TitleBarChannel;

    beforeEach(async () => {
        executed.length = 0;
        storage = fs.mkdtempSync(path.join(os.tmpdir(), 'duet-channel-'));
        runtime = new FakeRuntime();
        runtime.rows = [row('A', true), row('B')];
        channel = await TitleBarChannel.open(storage, PAGE, runtime as unknown as IntentsRuntime);
    });

    afterEach(() => {
        channel.dispose();
        fs.rmSync(storage, { recursive: true, force: true });
    });

    it('writes the handshake only for its owner and removes it on dispose', () => {
        const file = path.join(storage, 'titlebar.json');
        expect(fs.statSync(file).mode & 0o777).toBe(0o600);
        channel.dispose();
        expect(fs.existsSync(file)).toBe(false);
    });

    it('refuses a page of another origin', async () => {
        await expect(page(storage, 'https://example.com')).rejects.toThrow();
    });

    it('tells a page of another version which one to load, and nothing else', async () => {
        const client = await page(storage);
        client.say({ type: 'hello', page: 'page-ffffffffffffffff.js' });
        expect(await client.next(1)).toEqual([{ type: 'upgrade', page: PAGE }]);
        client.say({ type: 'layout', action: 'left' });
        runtime.set([row('A', true)]);
        await new Promise(resolve => setTimeout(resolve, 100));
        expect(client.received).toHaveLength(1);
        expect(executed).toEqual([]);
        client.socket.close();
    });

    it('a page that reconnects gets every later change, even back to tabs it saw before', async () => {
        const first = await page(storage);
        first.say({ type: 'hello', page: PAGE });
        await first.next(1);
        runtime.set([row('A', true), row('B')]);
        await first.next(2);
        first.socket.close();
        await new Promise(resolve => setTimeout(resolve, 50));

        // While no page listens, a window closes
        runtime.set([row('A', true)]);
        const second = await page(storage);
        second.say({ type: 'hello', page: PAGE });
        const [hello] = await second.next(1);
        expect(hello).toMatchObject({ type: 'tabs', tabs: [{ key: 'A' }] });
        // It opens again: the page must hear of it
        runtime.set([row('A', true), row('B')]);
        const messages = await second.next(2);
        expect(messages[1]).toMatchObject({ type: 'tabs', tabs: [{ key: 'A' }, { key: 'B' }] });
        second.socket.close();
    });

    it('writes an order only of exactly the shown rows, and answers the request', async () => {
        const client = await page(storage);
        client.say({ type: 'hello', page: PAGE });
        await client.next(1);
        client.say({ type: 'reorder', id: 7, keys: ['B', 'C'] });
        client.say({ type: 'reorder', id: 8, keys: ['B', 'A'] });
        const messages = await client.next(4);
        const answers = messages.filter(message => message.type === 'reordered');
        expect(answers).toEqual([
            { type: 'reordered', id: 7, ok: false, tabs: expect.any(Array) },
            { type: 'reordered', id: 8, ok: true, tabs: [expect.objectContaining({ key: 'B' }), expect.objectContaining({ key: 'A' })] }
        ]);
        expect(runtime.saved).toEqual([['B', 'A']]);
        client.socket.close();
    });

    it('switches only to a shown row and runs only the four layout commands', async () => {
        const client = await page(storage);
        client.say({ type: 'hello', page: PAGE });
        await client.next(1);
        client.say({ type: 'switch', key: 'Z' });
        client.say({ type: 'switch', key: 'B' });
        client.say({ type: 'layout', action: 'bottom' });
        client.say({ type: 'command', command: 'workbench.action.quit' });
        await new Promise(resolve => setTimeout(resolve, 100));
        expect(executed).toEqual([
            ['duet.intents.switch', expect.objectContaining({ ticket: 'B' })],
            ['workbench.action.togglePanel']
        ]);
        client.socket.close();
    });
});
