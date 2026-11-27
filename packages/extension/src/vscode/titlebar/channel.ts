import * as crypto from 'crypto';
import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';
import type { IncomingMessage } from 'http';
import { WebSocket, WebSocketServer } from 'ws';
import {
    ExtensionMessage, HANDSHAKE_FILE, LAYOUT_COMMANDS, MAX_MESSAGE_BYTES, PageMessage,
    acceptsClient, answerHello, isSameRows, parsePageMessage
} from '../../core/titlebar/protocol';
import { titleBarTabs } from '../../core/titlebar/tabs';
import { IntentsRuntime } from '../intents/IntentsRuntime';
import { say } from '../notify';

/**
 * The extension's end of the channel to the title bar page of its window: a
 * WebSocket server on `127.0.0.1`, found by the page through
 * `<workspace storage>/titlebar.json`.
 *
 * It accepts only the origin of a VS Code window and the token of the file,
 * and does only five things: send the tabs, switch to a row that is shown,
 * write an order of the shown rows, run one of the four layout commands, say
 * that the page found no places in the bar. No other command can be run
 * through it.
 */
export class TitleBarChannel implements vscode.Disposable {
    private readonly ready = new Set<WebSocket>();
    private readonly subscription: vscode.Disposable | undefined;
    private statusShown = false;

    private constructor(
        private readonly server: WebSocketServer,
        private readonly handshake: string,
        private readonly bundledPage: string,
        private readonly runtime: IntentsRuntime | null
    ) {
        server.on('connection', socket => this.accept(socket));
        this.subscription = runtime?.onDidChange(() => this.broadcast());
    }

    /**
     * Open the server and write the handshake file.
     *
     * @param storage - the extension's workspace storage of this window
     * @param bundledPage - the page version this extension carries: `page-<hash>.js`
     */
    static async open(storage: string, bundledPage: string, runtime: IntentsRuntime | null): Promise<TitleBarChannel> {
        const token = crypto.randomBytes(24).toString('hex');
        const server = new WebSocketServer({
            host: '127.0.0.1',
            port: 0,
            maxPayload: MAX_MESSAGE_BYTES,
            verifyClient: (info: { origin: string; req: IncomingMessage }) => acceptsClient(info.origin, info.req.url, token)
        });
        await new Promise<void>((resolve, reject) => {
            server.once('listening', resolve);
            server.once('error', reject);
        });
        const address = server.address();
        const port = typeof address === 'object' && address ? address.port : 0;
        const handshake = path.join(storage, HANDSHAKE_FILE);
        try {
            await fs.promises.mkdir(storage, { recursive: true });
            const temporary = `${handshake}.${process.pid}.tmp`;
            await fs.promises.writeFile(temporary, JSON.stringify({ port, token }), { encoding: 'utf8', mode: 0o600 });
            await fs.promises.rename(temporary, handshake);
        } catch (error) {
            server.close();
            throw error;
        }
        return new TitleBarChannel(server, handshake, bundledPage, runtime);
    }

    dispose(): void {
        this.subscription?.dispose();
        for (const socket of this.server.clients) {
            socket.terminate();
        }
        this.server.close();
        try {
            fs.unlinkSync(this.handshake);
        } catch {
            // already gone
        }
    }

    private accept(socket: WebSocket): void {
        socket.on('message', (data, isBinary) => {
            const message = isBinary ? null : parsePageMessage(data.toString());
            if (message) {
                void this.handle(socket, message).catch(error => console.error('[Duet] title bar channel:', error));
            }
        });
        socket.on('close', () => this.ready.delete(socket));
        socket.on('error', () => this.ready.delete(socket));
    }

    private async handle(socket: WebSocket, message: PageMessage): Promise<void> {
        if (message.type === 'hello') {
            const answer = answerHello(message.page, this.bundledPage);
            if (answer === 'tabs') {
                this.ready.add(socket);
                send(socket, { type: 'tabs', tabs: this.tabs() });
            } else {
                this.ready.delete(socket);
                send(socket, answer);
            }
            return;
        }
        // Everything else only from a page of the version this extension carries
        if (!this.ready.has(socket)) {
            return;
        }
        switch (message.type) {
            case 'switch': {
                const row = this.runtime?.getActive().find(active => active.ticket === message.key);
                if (row) {
                    // The same command as a click on the row of «Активная Работа»
                    await vscode.commands.executeCommand('duet.intents.switch', row);
                }
                return;
            }
            case 'reorder': {
                const shown = this.runtime?.getActive().map(row => row.ticket) ?? [];
                let ok = false;
                if (this.runtime && isSameRows(message.keys, shown)) {
                    try {
                        await this.runtime.saveActiveOrder(message.keys);
                        ok = true;
                    } catch (error) {
                        console.error('[Duet] order of active windows not written:', error);
                    }
                }
                send(socket, { type: 'reordered', id: message.id, ok, tabs: this.tabs() });
                return;
            }
            case 'layout':
                await vscode.commands.executeCommand(LAYOUT_COMMANDS[message.action]);
                return;
            case 'status':
                if (!message.ok && !this.statusShown) {
                    this.statusShown = true;
                    say('Вкладки не встали: VS Code изменил Title Bar.');
                }
                return;
        }
    }

    private tabs() {
        return titleBarTabs(this.runtime?.getActive() ?? []);
    }

    /** Send the current tabs to every page that said hello with this version. */
    private broadcast(): void {
        const message: ExtensionMessage = { type: 'tabs', tabs: this.tabs() };
        for (const socket of this.ready) {
            send(socket, message);
        }
    }
}

function send(socket: WebSocket, message: ExtensionMessage): void {
    if (socket.readyState === WebSocket.OPEN) {
        socket.send(JSON.stringify(message));
    }
}
