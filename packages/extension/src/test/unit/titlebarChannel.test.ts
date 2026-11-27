import { describe, it, expect, afterEach } from 'vitest';
import { WebSocket, WebSocketServer } from 'ws';
import type { IncomingMessage } from 'http';
import { vscodeFileUrl } from '../../core/titlebar/fileUrl';
import {
    acceptsClient, answerHello, channelUrl, handshakeUrl, isSameRows, parseExtensionMessage, parseHandshake,
    parsePageMessage, retryDelay
} from '../../core/titlebar/protocol';

describe('vscode-file addresses', () => {
    it('encodes a space and keeps the slashes', () => {
        expect(vscodeFileUrl('/Users/me/Library/Application Support/Code/User/globalStorage/duet-org.duet/titlebar/loader.js'))
            .toBe('vscode-file://vscode-app/Users/me/Library/Application%20Support/Code/User/globalStorage/duet-org.duet/titlebar/loader.js');
    });

    it('turns a Windows path into /c:/… with forward slashes', () => {
        expect(vscodeFileUrl('C:\\Users\\Me\\AppData\\Roaming\\Code\\User\\globalStorage\\duet-org.duet\\titlebar\\loader.js'))
            .toBe('vscode-file://vscode-app/c:/Users/Me/AppData/Roaming/Code/User/globalStorage/duet-org.duet/titlebar/loader.js');
    });

    it('encodes #, % and non-Latin letters so they cannot change the address', () => {
        expect(vscodeFileUrl('/Users/a#b/100%/Мой диск')).toBe('vscode-file://vscode-app/Users/a%23b/100%25/%D0%9C%D0%BE%D0%B9%20%D0%B4%D0%B8%D1%81%D0%BA');
    });

    it('the handshake file of a window lies in its workspace storage, in the folder of the extension', () => {
        expect(handshakeUrl('/Users/me/Library/Application Support/Code', 'abc123'))
            .toBe('vscode-file://vscode-app/Users/me/Library/Application%20Support/Code/User/workspaceStorage/abc123/duet-org.duet/titlebar.json');
        expect(handshakeUrl('C:\\Users\\Me\\AppData\\Roaming\\Code', 'abc123'))
            .toBe('vscode-file://vscode-app/c:/Users/Me/AppData/Roaming/Code/User/workspaceStorage/abc123/duet-org.duet/titlebar.json');
    });
});

describe('messages of the page', () => {
    it('reads the five kinds', () => {
        expect(parsePageMessage('{"type":"hello","page":"page-0123456789abcdef.js"}')).toEqual({ type: 'hello', page: 'page-0123456789abcdef.js' });
        expect(parsePageMessage('{"type":"switch","key":"DUE070"}')).toEqual({ type: 'switch', key: 'DUE070' });
        expect(parsePageMessage('{"type":"reorder","id":3,"keys":["@DuetLab","DUE070"]}')).toEqual({ type: 'reorder', id: 3, keys: ['@DuetLab', 'DUE070'] });
        expect(parsePageMessage('{"type":"layout","action":"left"}')).toEqual({ type: 'layout', action: 'left' });
        expect(parsePageMessage('{"type":"status","ok":false,"missing":[".titlebar-right"]}')).toEqual({ type: 'status', ok: false, missing: ['.titlebar-right'] });
    });

    it('refuses anything else: no command can be run through the channel', () => {
        for (const raw of [
            '{"type":"command","command":"workbench.action.quit"}',
            '{"type":"layout","action":"quit"}',
            '{"type":"layout","action":"toString"}',
            '{"type":"hello","page":"../../evil.js"}',
            '{"type":"switch","key":""}',
            '{"type":"reorder","id":-1,"keys":[]}',
            '{"type":"reorder","id":1,"keys":[1]}',
            '[]', 'null', '{ broken', '"hello"'
        ]) {
            expect(parsePageMessage(raw), raw).toBeNull();
        }
        expect(parsePageMessage(`{"type":"switch","key":"${'x'.repeat(70_000)}"}`)).toBeNull();
    });
});

describe('messages of the extension', () => {
    const tab = { key: 'DUE070', label: '🤖 1: Title Bar Tabs', color: '#1f6f43', active: true };

    it('reads upgrade, tabs and reordered', () => {
        expect(parseExtensionMessage('{"type":"upgrade","page":"page-0123456789abcdef.js"}')).toEqual({ type: 'upgrade', page: 'page-0123456789abcdef.js' });
        expect(parseExtensionMessage(JSON.stringify({ type: 'tabs', tabs: [tab] }))).toEqual({ type: 'tabs', tabs: [tab] });
        expect(parseExtensionMessage(JSON.stringify({ type: 'reordered', id: 2, ok: false, tabs: [] }))).toEqual({ type: 'reordered', id: 2, ok: false, tabs: [] });
    });

    it('lets only a plain colour into a style', () => {
        expect(parseExtensionMessage(JSON.stringify({ type: 'tabs', tabs: [{ ...tab, color: 'red;background:url(x)' }] }))).toBeNull();
        expect(parseExtensionMessage(JSON.stringify({ type: 'upgrade', page: 'https://example.com/x.js' }))).toBeNull();
    });
});

describe('rules of the channel', () => {
    it('hello with the same version gets tabs, with another the name to load', () => {
        expect(answerHello('page-aaaaaaaaaaaaaaaa.js', 'page-aaaaaaaaaaaaaaaa.js')).toBe('tabs');
        expect(answerHello('page-aaaaaaaaaaaaaaaa.js', 'page-bbbbbbbbbbbbbbbb.js')).toEqual({ type: 'upgrade', page: 'page-bbbbbbbbbbbbbbbb.js' });
    });

    it('a reorder must name exactly the shown rows, each once', () => {
        expect(isSameRows(['B', 'A', 'C'], ['A', 'B', 'C'])).toBe(true);
        expect(isSameRows(['A', 'B'], ['A', 'B', 'C'])).toBe(false);
        expect(isSameRows(['A', 'B', 'D'], ['A', 'B', 'C'])).toBe(false);
        expect(isSameRows(['A', 'A', 'B'], ['A', 'B', 'B'])).toBe(false);
    });

    it('the page tries every half second for thirty seconds, then every five, while the window lives', () => {
        expect(retryDelay(0, 29_999)).toBe(500);
        expect(retryDelay(0, 30_000)).toBe(5_000);
        expect(retryDelay(0, 3_600_000)).toBe(5_000);
    });

    it('reads a handshake file and builds the address', () => {
        const token = 'ab'.repeat(24);
        expect(parseHandshake(JSON.stringify({ port: 54321, token }))).toEqual({ port: 54321, token });
        expect(channelUrl({ port: 54321, token })).toBe(`ws://127.0.0.1:54321/?token=${token}`);
        expect(parseHandshake('{"port":0,"token":"ab"}')).toBeNull();
        expect(parseHandshake('{"port":80,"token":"not hex"}')).toBeNull();
    });

    it('lets in only the origin of a VS Code window with the token', () => {
        const token = 'cd'.repeat(24);
        expect(acceptsClient('vscode-file://vscode-app', `/?token=${token}`, token)).toBe(true);
        expect(acceptsClient('vscode-file://vscode-app', '/?token=', token)).toBe(false);
        expect(acceptsClient('vscode-file://vscode-app', `/?token=${token}x`, token)).toBe(false);
        expect(acceptsClient('vscode-file://vscode-app', '/', token)).toBe(false);
        expect(acceptsClient('https://example.com', `/?token=${token}`, token)).toBe(false);
        expect(acceptsClient(undefined, `/?token=${token}`, token)).toBe(false);
        expect(acceptsClient('vscode-file://vscode-app', `/?token=${token}`, '')).toBe(false);
    });
});

describe('the channel server', () => {
    let server: WebSocketServer | null = null;

    afterEach(() => {
        server?.close();
        server = null;
    });

    async function start(token: string): Promise<number> {
        server = new WebSocketServer({
            host: '127.0.0.1', port: 0,
            verifyClient: (info: { origin: string; req: IncomingMessage }) => acceptsClient(info.origin, info.req.url, token)
        });
        await new Promise(resolve => server?.once('listening', resolve));
        const address = server.address();
        return typeof address === 'object' && address ? address.port : 0;
    }

    function connect(url: string, origin?: string): Promise<'open' | 'refused'> {
        return new Promise(resolve => {
            const socket = new WebSocket(url, origin ? { origin } : {});
            socket.once('open', () => {
                socket.close();
                resolve('open');
            });
            socket.once('error', () => resolve('refused'));
        });
    }

    it('refuses a connection without the token or from another origin', async () => {
        const token = 'ef'.repeat(24);
        const port = await start(token);
        expect(await connect(channelUrl({ port, token }), 'vscode-file://vscode-app')).toBe('open');
        expect(await connect(`ws://127.0.0.1:${port}/`, 'vscode-file://vscode-app')).toBe('refused');
        expect(await connect(channelUrl({ port, token }), 'https://example.com')).toBe('refused');
        expect(await connect(channelUrl({ port, token }))).toBe('refused');
    });
});
