import * as vscode from 'vscode';
import { randomBytes } from 'crypto';
import { performance } from 'perf_hooks';
import { nodeFs } from '../../core/fs';
import { Paths } from '../../core/paths';
import { AgentCard } from '../../core/agents/card';
import { LaunchClock, OPEN_CHAT_ARGS, OPEN_CHAT_COMMAND } from '../../core/agents/launches';
import { WrapperSetting, windowProblem } from './wrapperSetting';

const OPEN_LOG = 'Открыть журнал';

const clock: LaunchClock = {
    utcNow: () => Date.now(),
    monotonicNow: () => performance.now(),
    sleep: ms => new Promise(resolve => setTimeout(resolve, ms))
};

function firstFolder(): string | null {
    const folder = vscode.workspace.workspaceFolders?.[0];
    return folder && folder.uri.scheme === 'file' ? folder.uri.fsPath : null;
}

/** «Открыть журнал»: the wrapper's log in an editor, or a word that there is none yet. */
async function openLog(file: string): Promise<void> {
    try {
        await nodeFs.stat(file);
    } catch {
        void vscode.window.showWarningMessage(`Журнала обёртки ещё нет: ${file}`);
        return;
    }
    await vscode.window.showTextDocument(vscode.Uri.file(file), { preview: true });
}

/**
 * The watch of the card while a chooser page shows it: the first folder — the
 * files that make it a workspace and every file below `.claude/agents/`,
 * subfolders included, as the reader scans them — the folders of the window,
 * the set of extensions and the readiness of the wrapper. A burst of events
 * reads the card once, 100 ms after the last one.
 */
class CardWatch implements vscode.Disposable {
    private folderWatch: vscode.Disposable | null = null;
    private others: vscode.Disposable[] = [];
    private timer: ReturnType<typeof setTimeout> | undefined;

    constructor(private readonly refresh: () => void, private readonly wrapper: WrapperSetting | null) {}

    start(): void {
        this.stop();
        this.watchFolder();
        const run = () => this.schedule();
        this.others = [
            vscode.workspace.onDidChangeWorkspaceFolders(() => { this.watchFolder(); run(); }),
            vscode.extensions.onDidChange(run),
            ...(this.wrapper ? [this.wrapper.onDidChangeReadiness(run)] : [])
        ];
    }

    private watchFolder(): void {
        this.folderWatch?.dispose();
        this.folderWatch = null;
        const folder = firstFolder();
        if (!folder) {
            return;
        }
        const watcher = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(
            vscode.Uri.file(folder), '{context.json,INDEX.md,.claude,.claude/agents,.claude/agents/**}'));
        const run = () => this.schedule();
        this.folderWatch = vscode.Disposable.from(watcher, watcher.onDidCreate(run), watcher.onDidChange(run), watcher.onDidDelete(run));
    }

    private schedule(): void {
        if (this.timer) {
            clearTimeout(this.timer);
        }
        this.timer = setTimeout(() => { this.timer = undefined; this.refresh(); }, 100);
    }

    stop(): void {
        if (this.timer) {
            clearTimeout(this.timer);
            this.timer = undefined;
        }
        this.folderWatch?.dispose();
        this.folderWatch = null;
        this.others.forEach(d => d.dispose());
        this.others = [];
    }

    dispose(): void {
        this.stop();
    }
}

/**
 * Agent chats (DUE069): the setting of the wrapper, run at activation, and the
 * agents of the Claude card of the chat chooser. Needs only the DuetData path;
 * without the pointer the card shows that the wrapper is not installed.
 */
export function registerAgentChats(context: vscode.ExtensionContext, paths: Paths | null): AgentCard {
    const log = vscode.window.createOutputChannel('Duet Agents', { log: true });
    const wrapper = paths ? new WrapperSetting(paths.root, log) : null;
    let card!: AgentCard;
    const watch = new CardWatch(() => { void card.refresh(); }, wrapper);
    card = new AgentCard({
        fs: nodeFs,
        clock,
        randomHex: () => randomBytes(4).toString('hex'),
        duetDataPath: paths?.root ?? null,
        firstFolder,
        windowProblem,
        readiness: async fresh => {
            if (!wrapper) {
                return { ready: false, reason: 'Обёртка Duet не установлена — разверните бэкенд в Duet Host' };
            }
            return fresh ? wrapper.check() : wrapper.current();
        },
        openChat: async () => { await vscode.commands.executeCommand(OPEN_CHAT_COMMAND, ...OPEN_CHAT_ARGS); },
        openLog,
        notify: (line, logFile) => {
            const show = line.kind === 'error' ? vscode.window.showErrorMessage : vscode.window.showWarningMessage;
            const actions = line.log && logFile ? [OPEN_LOG] : [];
            void Promise.resolve(show(line.text, ...actions)).then(answer => (answer === OPEN_LOG && logFile ? openLog(logFile) : undefined))
                .catch(error => log.error(`cannot show the outcome: ${error instanceof Error ? error.message : String(error)}`));
        },
        log: (level, message) => { log[level](message); },
        watch: on => { if (on) { watch.start(); } else { watch.stop(); } }
    });
    context.subscriptions.push(log, watch, ...(wrapper ? [wrapper] : []));
    wrapper?.start();
    return card;
}
