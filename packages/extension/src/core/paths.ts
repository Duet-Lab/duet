import * as path from 'path';
import * as os from 'os';

export class Paths {
    private readonly dataFolder: string;

    constructor(dataFolder?: string) {
        const folder = dataFolder || path.join(os.homedir(), 'DuetData');
        this.dataFolder = this.normalizePath(folder);
    }

    private normalizePath(inputPath: string): string {
        if (inputPath === '~' || inputPath.startsWith('~/') || inputPath.startsWith('~\\')) {
            return path.join(os.homedir(), inputPath.slice(1));
        }
        return path.normalize(inputPath);
    }

    get root(): string {
        return this.dataFolder;
    }

    get reposPath(): string {
        return path.join(this.dataFolder, 'repos');
    }

    get workspacesPath(): string {
        return path.join(this.dataFolder, 'workspaces');
    }

    /** Window markers and the order of active intents, one subfolder per program. */
    get intentsPath(): string {
        return path.join(this.dataFolder, 'intents');
    }

    /** `intents/<program>/` — the only intents folder a window of that program reads and writes. */
    intentsProgramPath(program: string): string {
        return path.join(this.intentsPath, program);
    }

    /**
     * `views/work/tickets/<owner folder>/<number>.json` — what is expanded in the
     * «Рабочая папка» view for a ticket. Kept per machine and shared by the programs.
     */
    workTicketViewPath(ownerPath: string, ticketNumber: string): string {
        return path.join(this.dataFolder, 'views', 'work', 'tickets', path.basename(ownerPath), `${ticketNumber}.json`);
    }

    /** `views/work/windows/<program>/<window key>.json` — the settings of the view that belong to one window. */
    workWindowViewPath(program: string, windowKey: string): string {
        return path.join(this.dataFolder, 'views', 'work', 'windows', program, `${windowKey}.json`);
    }

    /**
     * `titlebar.lock` — held while a window puts the title bar patch on or takes it off. One for the
     * machine, so no two windows patch at once, whatever their program or data folder.
     */
    get titleBarLockPath(): string {
        return path.join(this.dataFolder, 'titlebar.lock');
    }

    /** `workspaces/<owner>/<ticket folder>.code-workspace` — the workspace file of an intent. */
    intentWorkspacePath(ownerName: string, ticketFolder: string): string {
        return path.join(this.workspacesPath, ownerName, `${ticketFolder}.code-workspace`);
    }
}
