import * as path from 'path';
import { FileSystem } from '../fs';
import { readWorkspaceManifest } from '../intents/tickets';
import { AgentCardView, AgentLine, AgentTileView } from '../chats/view';
import { Agent, readAgents, sortAgents } from './agents';
import {
    launchesFolder, launchFolderNameProblem, LaunchClock, LaunchFailure, LaunchOutcome, LAUNCH_TTL_SECONDS, POLL_MS, pressNewChat,
    startOpen, WRAPPER_LOG
} from './launches';
import { Readiness } from './wrapperSetting';

/**
 * The agents in the Claude card of the chat chooser (DUE069, decision Р9):
 * one tile per agent of the window's workspace, a press that opens a new
 * Claude chat tab with that agent, the wait and its outcome, and the link to
 * a plain chat. One per window: a launch outlives the chooser page that
 * started it, and a page opened later shows the same wait.
 *
 * The plain chat is a launch too, with a request that names no agent: the
 * Claude extension starts a tab's `claude` some time after its open command
 * has settled, so only the wrapper's answer tells that the plain tab has
 * taken its own request and cannot take the one of a tile pressed next.
 */

export const NOT_A_WORKSPACE = 'Окно не открыто на воркспейсе Duet';
export const NO_AGENTS = 'В воркспейсе нет агентов';

/** The text after «Чат открылся без агента X:». */
export function failureText(reason: LaunchFailure): string {
    switch (reason.kind) {
        case 'wrapper-error': return `обёртка ответила ошибкой: ${reason.reason}`;
        case 'timeout': return `обёртка не забрала запрос за ${LAUNCH_TTL_SECONDS} с`;
        case 'open-failed': return `команда открытия вкладки Claude завершилась ошибкой: ${reason.message}`;
        case 'request-lost': return `запрос на запуск пропал из папки запусков: ${reason.message}`;
    }
}

/** The line of a plain chat whose open command failed, with a request or without one. */
export const plainOpenFailedText = (message: string): string => `Не удалось открыть вкладку Claude: ${message}`;

/** The line of a plain chat opened without a request whose open command has not settled by the cap. */
export const PLAIN_OPEN_HUNG = `Команда открытия вкладки Claude не завершилась за ${LAUNCH_TTL_SECONDS} с`;

/**
 * The line of the card for an outcome; none when the launch is confirmed — the
 * open tab is the result. `agent` is null for the plain chat.
 */
export function outcomeLine(agent: string | null, outcome: LaunchOutcome): AgentLine | null {
    if (agent === null) {
        switch (outcome.kind) {
            case 'confirmed': return null;
            case 'not-launched': return outcome.reason.kind === 'open-failed'
                ? { kind: 'error', text: plainOpenFailedText(outcome.reason.message), log: false }
                : { kind: 'error', text: `Обычный чат открылся без подтверждения обёртки: ${failureText(outcome.reason)}`, log: true };
            case 'unconfirmed': return { kind: 'warning', text: 'Не удалось подтвердить запуск обычного чата', log: true };
        }
    }
    switch (outcome.kind) {
        case 'confirmed': return null;
        case 'not-launched': return { kind: 'error', text: `Чат открылся без агента ${agent}: ${failureText(outcome.reason)}`, log: true };
        case 'unconfirmed': return { kind: 'warning', text: `Не удалось подтвердить запуск с агентом ${agent}`, log: true };
    }
}

/** The tiles of the agents: by name without regard to case, the icon only when there is one. */
export function agentTiles(agents: readonly Agent[]): AgentTileView[] {
    return sortAgents(agents).map(agent => ({ name: agent.name, description: agent.description, icon: agent.icon }));
}

/** What the card holds, turned into what the page draws. */
export function cardView(card: {
    loaded: boolean;
    empty: { text: string; warning: boolean } | null;
    agents: readonly Agent[];
    busy: boolean;
    waiting: string | null;
    line: AgentLine | null;
}): AgentCardView {
    return {
        loading: !card.loaded,
        empty: card.empty,
        tiles: card.empty ? [] : agentTiles(card.agents),
        busy: card.busy,
        waiting: card.waiting,
        line: card.line
    };
}

export interface AgentCardPorts {
    fs: FileSystem;
    clock: LaunchClock;
    /** 8 lowercase hex characters, the random part of a request id. */
    randomHex(): string;
    /** DuetData; null when the extension has no pointer. */
    duetDataPath: string | null;
    /** The first folder of the window when it is on the local disk, or null. */
    firstFolder(): string | null;
    /** Why this window cannot launch an agent chat at all (the Claude extension missing, a remote window), or null. */
    windowProblem(): string | null;
    /** The readiness of the wrapper: `fresh` runs the procedure again (a press, «Обновить»), otherwise the last one told (drawing the card). */
    readiness(fresh: boolean): Promise<Readiness>;
    /** `claude-vscode.editor.open` with `OPEN_CHAT_ARGS`: a new Claude chat tab. */
    openChat(): Promise<void>;
    /** Open the wrapper's log in an editor, or say there is none yet. */
    openLog(file: string): Promise<void>;
    /** Show a line as a notification, with «Открыть журнал» when it has `log`: no chooser page is in sight. */
    notify(line: AgentLine, logFile: string | null): void;
    log(level: 'info' | 'warn' | 'error', message: string): void;
    /** Watch the agents folder and what makes the window a workspace while some page shows the card. */
    watch(on: boolean): void;
}

/** A page that shows the card. */
export interface AgentCardListener {
    update(view: AgentCardView): void;
    /** Whether the page is in sight: an outcome no page shows goes to a notification. */
    visible(): boolean;
}

const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error));

export class AgentCard {
    private listeners = new Set<AgentCardListener>();
    private agents: Agent[] = [];
    private empty: { text: string; warning: boolean } | null = null;
    private loaded = false;
    /**
     * A Claude chat tab is being opened by this card: an agent launch or the
     * plain chat until its outcome — the plain chat opened without a request
     * (the wrapper not ready) until its open command settles, at most 15 s.
     * Both refuse to start while it is held — the wrapper gives a pending
     * request to any new chat, so two opens at once could swap the agent
     * between the tabs.
     */
    private opening = false;
    /** The agent whose launch holds `opening`; null for the plain chat. */
    private waiting: string | null = null;
    private line: AgentLine | null = null;
    private lineLog: string | null = null;
    private reading = 0;
    /** Reasons already written to the log, by file, so a file saved again is not reported again. */
    private logged = new Map<string, string>();

    constructor(private readonly ports: AgentCardPorts) {}

    view(): AgentCardView {
        return cardView({ loaded: this.loaded, empty: this.empty, agents: this.agents, busy: this.opening, waiting: this.waiting, line: this.line });
    }

    private emit(): void {
        const view = this.view();
        this.listeners.forEach(listener => listener.update(view));
    }

    /** A page starts showing the card; the returned function ends it. The first page starts the watch, the last one ends it and the line. */
    subscribe(listener: AgentCardListener): () => void {
        this.listeners.add(listener);
        if (this.listeners.size === 1) {
            this.ports.watch(true);
        }
        listener.update(this.view());
        void this.refresh();
        return () => {
            if (!this.listeners.delete(listener)) {
                return;
            }
            if (this.listeners.size === 0) {
                this.ports.watch(false);
                this.line = null;
                this.lineLog = null;
            }
        };
    }

    /**
     * Read the agents and the state of the window again. With `recheck` («Обновить»)
     * the wrapper's procedure runs again; otherwise the last readiness it told is drawn.
     */
    async refresh(recheck = false): Promise<void> {
        const reading = ++this.reading;
        let agents: Agent[] = [];
        let empty: { text: string; warning: boolean } | null = null;
        try {
            const problem = this.ports.windowProblem();
            const folder = this.ports.firstFolder();
            const workspace = !problem && folder ? (await readWorkspaceManifest(folder, this.ports.fs)).name : null;
            if (problem) {
                empty = { text: problem, warning: true };
            } else if (!folder || workspace === null) {
                empty = { text: NOT_A_WORKSPACE, warning: false };
            } else {
                const read = await readAgents(this.ports.fs, folder);
                if (reading !== this.reading) {
                    return;
                }
                this.logSkipped(read.skipped);
                agents = read.agents;
                if (!agents.length) {
                    empty = { text: NO_AGENTS, warning: false };
                } else {
                    const ready = await this.ports.readiness(recheck);
                    if (!ready.ready) {
                        empty = { text: ready.reason, warning: true };
                    }
                }
            }
        } catch (error) {
            this.ports.log('error', `agents not read: ${errorText(error)}`);
            empty = { text: `Не удалось прочитать агентов: ${errorText(error)}`, warning: true };
        }
        if (reading !== this.reading) {
            return;
        }
        this.agents = agents;
        this.empty = empty;
        this.loaded = true;
        this.emit();
    }

    private logSkipped(skipped: readonly { file: string; reason: string }[]): void {
        const logged = new Map<string, string>();
        for (const skip of skipped) {
            if (this.logged.get(skip.file) !== skip.reason) {
                this.ports.log('warn', `agent skipped: ${skip.file}: ${skip.reason}`);
            }
            logged.set(skip.file, skip.reason);
        }
        this.logged = logged;
    }

    /** The end of a press: the line goes to the card, and to a notification when no page is in sight. */
    private finish(line: AgentLine | null, logFile: string | null): void {
        const seen = [...this.listeners].some(listener => listener.visible());
        if (line && !seen) {
            this.ports.notify(line, logFile);
        }
        this.line = this.listeners.size ? line : null;
        this.lineLog = this.listeners.size && line?.log ? logFile : null;
    }

    /**
     * A press of the tile of `name`. The wait counts from now. Starts nothing
     * while the card opens a chat (another launch, the plain chat) or for a
     * name the card does not show.
     */
    async press(name: string): Promise<void> {
        if (this.opening) {
            return;
        }
        const clickUtcMs = this.ports.clock.utcNow();
        const clickMonotonicMs = this.ports.clock.monotonicNow();
        if (this.empty || !this.agents.some(agent => agent.name === name)) {
            return;
        }
        this.opening = true;
        this.waiting = name;
        this.line = null;
        this.lineLog = null;
        this.emit();
        try {
            const refused = (text: string) => this.finish({ kind: 'error', text, log: false }, null);
            const problem = this.ports.windowProblem();
            if (problem) {
                refused(problem);
                return;
            }
            const folder = this.ports.firstFolder();
            const workspace = folder ? (await readWorkspaceManifest(folder, this.ports.fs)).name : null;
            if (!folder || workspace === null) {
                refused(NOT_A_WORKSPACE);
                return;
            }
            if (launchFolderNameProblem(workspace)) {
                refused(`Имя воркспейса «${workspace}» не может быть именем папки запусков чатов`);
                return;
            }
            const ready = await this.ports.readiness(true);
            if (!ready.ready) {
                refused(ready.reason);
                return;
            }
            if (this.ports.duetDataPath === null) {
                refused('Обёртка Duet не установлена — разверните бэкенд в Duet Host');
                return;
            }
            const launches = launchesFolder(this.ports.duetDataPath, workspace);
            let result: { id: string; outcome: LaunchOutcome };
            try {
                result = await pressNewChat(this.ports.fs, this.ports.clock, () => this.ports.randomHex(),
                    { folder: launches, agent: name, workspace, clickUtcMs, clickMonotonicMs }, () => this.ports.openChat());
            } catch (error) {
                this.ports.log('error', `launch request for ${name} not published in ${launches}: ${errorText(error)}`);
                refused(`Не удалось положить запрос на запуск чата с агентом ${name}: ${errorText(error)}`);
                return;
            }
            const { id, outcome } = result;
            this.ports.log('info', `launch ${id} of ${name}: ${outcome.kind}${outcome.kind === 'not-launched' ? ` (${outcome.reason.kind})` : ''}`);
            this.finish(outcomeLine(name, outcome), path.join(launches, WRAPPER_LOG));
        } catch (error) {
            this.ports.log('error', `launch of ${name} failed: ${errorText(error)}`);
            this.finish({ kind: 'error', text: `Не удалось открыть чат с агентом ${name}: ${errorText(error)}`, log: false }, null);
        } finally {
            this.opening = false;
            this.waiting = null;
            this.emit();
        }
    }

    /**
     * «Обычный чат без агента»: a new Claude chat tab with the default agent.
     * Not while the card opens a chat. When the wrapper is ready it is a
     * launch like a tile's, with a request that names no agent: the request
     * is published, the tab opened, and the card held until the wrapper's
     * answer (`result: no-agent`) or the deadline — the tab's `claude` starts
     * after the open command settles, and until it has taken this request it
     * would take the request of a tile pressed meanwhile. When the wrapper is
     * not ready, no wrapper takes a request: the tab is opened without one
     * and the card held until the open command settles, at most 15 s.
     */
    async plainChat(): Promise<void> {
        if (this.opening) {
            return;
        }
        const clickUtcMs = this.ports.clock.utcNow();
        const clickMonotonicMs = this.ports.clock.monotonicNow();
        this.opening = true;
        this.waiting = null;
        this.line = null;
        this.lineLog = null;
        this.emit();
        try {
            const target = await this.plainTarget();
            if (target === null) {
                await this.openWithoutRequest(clickMonotonicMs);
                return;
            }
            let result: { id: string; outcome: LaunchOutcome };
            try {
                result = await pressNewChat(this.ports.fs, this.ports.clock, () => this.ports.randomHex(),
                    { folder: target.folder, agent: null, workspace: target.workspace, clickUtcMs, clickMonotonicMs }, () => this.ports.openChat());
            } catch (error) {
                this.ports.log('error', `launch request of the plain chat not published in ${target.folder}: ${errorText(error)}`);
                this.finish({ kind: 'error', text: `Не удалось положить запрос на запуск обычного чата: ${errorText(error)}`, log: false }, null);
                return;
            }
            const { id, outcome } = result;
            this.ports.log('info', `launch ${id} of the plain chat: ${outcome.kind}${outcome.kind === 'not-launched' ? ` (${outcome.reason.kind})` : ''}`);
            this.finish(outcomeLine(null, outcome), path.join(target.folder, WRAPPER_LOG));
        } catch (error) {
            this.ports.log('error', `plain chat failed: ${errorText(error)}`);
            this.finish({ kind: 'error', text: plainOpenFailedText(errorText(error)), log: false }, null);
        } finally {
            this.opening = false;
            this.emit();
        }
    }

    /**
     * The launches folder a plain chat publishes its request in, or null when
     * no wrapper would take one: a window problem, no Duet workspace, a name
     * that cannot name the folder, the wrapper not ready, no DuetData. Checked
     * at the press, as for a tile; a check that throws counts as not ready.
     */
    private async plainTarget(): Promise<{ folder: string; workspace: string } | null> {
        try {
            if (this.ports.windowProblem()) {
                return null;
            }
            const folder = this.ports.firstFolder();
            const workspace = folder ? (await readWorkspaceManifest(folder, this.ports.fs)).name : null;
            if (!folder || workspace === null || launchFolderNameProblem(workspace)) {
                return null;
            }
            const ready = await this.ports.readiness(true);
            if (!ready.ready || this.ports.duetDataPath === null) {
                return null;
            }
            return { folder: launchesFolder(this.ports.duetDataPath, workspace), workspace };
        } catch (error) {
            this.ports.log('warn', `plain chat opens without a launch request: ${errorText(error)}`);
            return null;
        }
    }

    /**
     * The plain chat with no request: the open command, awaited until it
     * settles or `LAUNCH_TTL_SECONDS` after the click on the monotonic clock,
     * as a tile's open command is bounded — a command that never returns does
     * not hold the card.
     */
    private async openWithoutRequest(clickMonotonicMs: number): Promise<void> {
        let settled = false;
        let failure: string | null = null;
        const open = startOpen(() => this.ports.openChat()).then(
            () => { settled = true; },
            (error: unknown) => { settled = true; failure = errorText(error); });
        const deadline = clickMonotonicMs + LAUNCH_TTL_SECONDS * 1000;
        const cap = (async () => {
            while (!settled) {
                const left = deadline - this.ports.clock.monotonicNow();
                if (left <= 0) {
                    return;
                }
                await this.ports.clock.sleep(Math.min(POLL_MS, left));
            }
        })();
        await Promise.race([open, cap]);
        const failed: string | null = failure;
        if (failed !== null) {
            this.finish({ kind: 'error', text: plainOpenFailedText(failed), log: false }, null);
        } else if (!settled) {
            this.ports.log('warn', `plain chat: the open command has not settled in ${LAUNCH_TTL_SECONDS} s`);
            this.finish({ kind: 'warning', text: PLAIN_OPEN_HUNG, log: false }, null);
        }
    }

    /** «Открыть журнал» of the line: the log of the launches folder the last outcome came from. */
    async openLog(): Promise<void> {
        if (this.lineLog) {
            await this.ports.openLog(this.lineLog);
        }
    }

    /** Whether the card opens a chat: a tile's or the plain chat's launch waits, or the open command of a plain chat without a request has not settled. */
    get busy(): boolean {
        return this.opening;
    }
}
