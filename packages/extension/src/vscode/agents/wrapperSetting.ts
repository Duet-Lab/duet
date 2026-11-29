import * as vscode from 'vscode';
import { nodeFs } from '../../core/fs';
import {
    binFolder, checkWrapper, Readiness, WRAPPER_MANIFEST, WRAPPER_SETTING, WRAPPER_SETTING_KEY, WRAPPER_SETTING_SECTION, WrapperCheck
} from '../../core/agents/wrapperSetting';

export const CLAUDE_EXTENSION_ID = 'anthropic.claude-code';

/** Why this window cannot launch an agent chat at all, or null: the Claude extension is missing, or the window is remote. */
export function windowProblem(): string | null {
    if (!vscode.extensions.getExtension(CLAUDE_EXTENSION_ID)) {
        return 'Расширение Claude Code не установлено или выключено — без него Duet не откроет чат с агентом';
    }
    if (vscode.env.remoteName !== undefined) {
        return 'Окно удалённое — обёртка Duet работает только в локальном окне';
    }
    return null;
}

/**
 * The setting `claudeCode.claudeProcessWrapper` of this editor: at activation,
 * whenever `DuetData/bin/claude-wrapper.json` appears or changes, when the
 * setting itself changes (the person fixes or breaks it; the procedure's own
 * write comes back here too and finds the value kept) and when the set of
 * extensions changes, the whole procedure runs — check what Host installed,
 * write the launcher into an empty global setting, tell whether the button is
 * ready. One run at a time. The chooser's Claude card shows the readiness
 * (`onDidChangeReadiness`, `current`) and checks it again at a press and at
 * «Обновить» (`check`).
 */
export class WrapperSetting implements vscode.Disposable {
    private readonly disposables: vscode.Disposable[] = [];
    private binWatcher: vscode.Disposable | null = null;
    private queue: Promise<unknown> = Promise.resolve();
    private lastReason: string | null = null;
    private last: Promise<Readiness> | null = null;
    private readonly changed = new vscode.EventEmitter<Readiness>();
    /** Fires when the readiness changes: another reason, or ready after a reason. The chooser redraws its Claude card. */
    readonly onDidChangeReadiness = this.changed.event;

    constructor(private readonly duetDataPath: string, private readonly log: vscode.LogOutputChannel) {}

    start(): void {
        this.watchBin();
        // `bin/` may not exist until Host deploys the backend for the first time; Host owns it, so it is not created here
        const root = vscode.workspace.createFileSystemWatcher(new vscode.RelativePattern(vscode.Uri.file(this.duetDataPath), 'bin'));
        this.disposables.push(
            root,
            root.onDidCreate(() => { this.watchBin(); void this.check(); }),
            vscode.extensions.onDidChange(() => { void this.check(); }),
            vscode.workspace.onDidChangeConfiguration(event => {
                if (event.affectsConfiguration(WRAPPER_SETTING)) {
                    void this.check();
                }
            })
        );
        void this.check();
    }

    private watchBin(): void {
        this.binWatcher?.dispose();
        const watcher = vscode.workspace.createFileSystemWatcher(
            new vscode.RelativePattern(vscode.Uri.file(binFolder(this.duetDataPath)), WRAPPER_MANIFEST));
        const run = () => { void this.check(); };
        this.binWatcher = vscode.Disposable.from(watcher, watcher.onDidCreate(run), watcher.onDidChange(run), watcher.onDidDelete(run));
    }

    /** Run the procedure; the readiness of the button, or why this window cannot have one. */
    check(): Promise<Readiness> {
        const run = this.queue.then(() => this.run(), () => this.run());
        this.queue = run;
        this.last = run;
        return run;
    }

    /** The readiness the last run told, without running the procedure again; the first run when none has been made. */
    current(): Promise<Readiness> {
        return this.last ?? this.check();
    }

    private async run(): Promise<Readiness> {
        const problem = windowProblem();
        if (problem) {
            return this.told({ ready: false, reason: problem });
        }
        const configuration = () => vscode.workspace.getConfiguration(WRAPPER_SETTING_SECTION);
        let result: WrapperCheck;
        try {
            result = await checkWrapper(nodeFs, this.duetDataPath, process.platform, {
                globalValue: () => configuration().inspect(WRAPPER_SETTING_KEY)?.globalValue,
                writeGlobal: value => Promise.resolve(configuration().update(WRAPPER_SETTING_KEY, value, vscode.ConfigurationTarget.Global))
            });
        } catch (error) {
            const message = error instanceof Error ? error.message : String(error);
            this.log.error(`wrapper check failed: ${message}`);
            return this.told({ ready: false, reason: `Не удалось проверить обёртку Duet: ${message}` });
        }
        if (result.action === 'write') {
            if (result.writeError) {
                this.log.error(`could not write ${WRAPPER_SETTING}: ${result.writeError}`);
            } else {
                this.log.info(`wrote ${WRAPPER_SETTING} = ${result.install.launcher}`);
            }
        }
        return this.told(result.readiness, result.install.launcher);
    }

    /** Log a change of readiness and announce it. */
    private told(readiness: Readiness, launcher?: string): Readiness {
        const reason = readiness.ready ? null : readiness.reason;
        if (reason !== this.lastReason) {
            this.log.info(reason ? `agent chats not ready: ${reason}` : `agent chats ready: ${launcher ?? ''}`);
            this.lastReason = reason;
            this.changed.fire(readiness);
        }
        return readiness;
    }

    dispose(): void {
        this.changed.dispose();
        this.binWatcher?.dispose();
        this.disposables.forEach(d => d.dispose());
    }
}
