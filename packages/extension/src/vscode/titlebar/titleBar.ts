import * as fs from 'fs';
import * as path from 'path';
import * as vscode from 'vscode';
import { PatchCommand, WorkbenchLocation, hasLine } from '../../core/titlebar/patch';
import { Paths } from '../../core/paths';
import { IntentsRuntime } from '../intents/IntentsRuntime';
import { messageOf, say } from '../notify';
import { TitleBarChannel } from './channel';
import { STORAGE_FOLDER, StateReading, installPage, lineFor, locateWorkbench, readState, runCommand } from './patcher';

/**
 * Tabs in the title bar (DUE070): the button in the title of «Активная
 * Работа» that puts the patch on the program and takes it off, and the
 * channel to the page of this window while the patch stands.
 *
 * While there is no patch the extension does nothing here but read the two
 * files to show the button: no server, no page files, no handshake file.
 */

/** Context key: `off`, `on`, `half-on`, `half-off` — which of the four commands the button shows. */
const STATE_KEY = 'duet.titlebar.state';
/** Context key: the program has a `workbench.html` Duet knows, on macOS or Windows. */
const SUPPORTED_KEY = 'duet.titlebar.supported';

const COMMANDS: ReadonlyArray<[string, PatchCommand]> = [
    ['duet.titlebar.enable', 'enable'],
    ['duet.titlebar.disable', 'disable'],
    ['duet.titlebar.finishOn', 'finish'],
    ['duet.titlebar.finishOff', 'finish']
];

/**
 * Registered only where Duet is set up (the pointer names DuetData): without it the side bar asks to
 * install and start Duet, and the button is not shown.
 */
export async function registerTitleBar(
    context: vscode.ExtensionContext,
    runtime: IntentsRuntime | null,
    paths: Paths
): Promise<void> {
    const supportedPlatform = process.platform === 'darwin' || process.platform === 'win32';
    const location = supportedPlatform ? locateWorkbench(vscode.env.appRoot) : null;
    await vscode.commands.executeCommand('setContext', SUPPORTED_KEY, !!location);

    const storage = path.join(context.globalStorageUri.fsPath, STORAGE_FOLDER);
    const bundle = vscode.Uri.joinPath(context.extensionUri, 'dist', 'page').fsPath;

    let running = false;
    const refresh = async (): Promise<StateReading | null> => {
        if (!location) {
            return null;
        }
        const reading = await readState(location);
        await vscode.commands.executeCommand('setContext', STATE_KEY, reading.ok ? reading.state : 'off');
        return reading;
    };

    for (const [id, command] of COMMANDS) {
        context.subscriptions.push(vscode.commands.registerCommand(id, async () => {
            if (!location || running) {
                return;
            }
            running = true;
            try {
                await press(location, storage, paths.titleBarLockPath, bundle, command);
            } finally {
                running = false;
                await refresh();
            }
        }));
    }

    // The button in another window must not stay in an old state after a press here
    context.subscriptions.push(vscode.window.onDidChangeWindowState(state => {
        if (state.focused) {
            void refresh();
        }
    }));

    const reading = await refresh();
    const state = reading?.ok ? `${reading.state}, ${reading.strip ? 'the title bar grows' : 'the title bar keeps its height'}` : 'unreadable';
    console.log(`[Duet] title bar: ${location ? `${location.file} — ${state}` : 'not supported here'}`);
    if (location) {
        await startChannel(context, location, storage, bundle, runtime);
    }
}

/** Put the patch on, take it off or finish it, and reload this window when the pair is as the command wants it. */
async function press(
    location: WorkbenchLocation,
    storage: string,
    lockFile: string,
    bundle: string,
    command: PatchCommand
): Promise<void> {
    if (command === 'enable') {
        // The page must lie in the storage before the line that loads it is written
        try {
            await installPage(bundle, storage);
        } catch (error) {
            say(`Вкладки в заголовке не включены: не записать файлы страницы — ${messageOf(error)}`);
            return;
        }
    }
    const result = await runCommand(command, location, lockFile, lineFor(storage));
    if (!result.ok) {
        say(result.message);
        return;
    }
    await vscode.commands.executeCommand('workbench.action.reloadWindow');
}

/**
 * While the line stands in `workbench.html`, bring the page of this window
 * the version this extension carries and open the channel to it. A window
 * without a folder has no workspace storage and no channel: its bar stays stock.
 */
async function startChannel(
    context: vscode.ExtensionContext,
    location: WorkbenchLocation,
    storage: string,
    bundle: string,
    runtime: IntentsRuntime | null
): Promise<void> {
    let html: string;
    try {
        html = await fs.promises.readFile(location.file, 'utf8');
    } catch {
        return;
    }
    if (!hasLine(html) || !context.storageUri) {
        console.log(`[Duet] title bar: no channel (${hasLine(html) ? 'window without a folder' : 'no patch'})`);
        return;
    }
    try {
        const page = await installPage(bundle, storage);
        const channel = await TitleBarChannel.open(context.storageUri.fsPath, page, runtime);
        context.subscriptions.push(channel);
        console.log(`[Duet] title bar: channel open for ${page}`);
    } catch (error) {
        console.error('[Duet] title bar channel not opened:', error);
    }
}
