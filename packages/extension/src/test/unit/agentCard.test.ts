/* eslint-disable @typescript-eslint/naming-convention */
import { describe, it, expect, vi } from 'vitest';
import * as path from 'path';
import { createMemFs, MemFs } from './helpers/memFs';
import { Agent } from '../../core/agents/agents';
import {
    AgentCard, AgentCardPorts, agentTiles, cardView, failureText, NO_AGENTS, NOT_A_WORKSPACE, outcomeLine
} from '../../core/agents/card';
import { launchesFolder, LaunchClock, pendingName, takenName, WRAPPER_LOG } from '../../core/agents/launches';
import { Readiness } from '../../core/agents/wrapperSetting';
import { AgentCardView, AgentLine } from '../../core/chats/view';

const ws = '/drive/DuetDev';
const data = '/data';
const folder = launchesFolder(data, 'DuetDev');
const click = Date.parse('2026-11-28T15:30:00.123Z');
const agentFile = (name: string) => path.join(ws, '.claude', 'agents', name);
const agentText = (front: string[]) => ['---', ...front, '---', '', 'You are an agent.', ''].join('\n');

function workspace(agents: Record<string, string> = {}): MemFs {
    return createMemFs({
        [path.join(ws, 'context.json')]: JSON.stringify({ version: 1 }),
        [path.join(ws, 'INDEX.md')]: '---\nname: DuetDev\n---\n',
        ...Object.fromEntries(Object.entries(agents).map(([file, text]) => [agentFile(file), text]))
    });
}

const twoAgents = {
    'socrates.md': agentText(['name: Socrates', 'icon: 🦉', 'description: Asks questions until the answer is clear']),
    'aristotle.md': agentText(['name: aristotle', 'description: Sorts things into kinds'])
};

function fakeClock(): LaunchClock & { utc: number; monotonic: number; onSleep: Array<() => void | Promise<void>> } {
    const c = {
        utc: click, monotonic: 5000,
        onSleep: [] as Array<() => void | Promise<void>>,
        utcNow: () => c.utc,
        monotonicNow: () => c.monotonic,
        sleep: async (ms: number) => {
            c.utc += ms;
            c.monotonic += ms;
            for (const hook of c.onSleep) {
                await hook();
            }
        }
    };
    return c;
}

/** The only pending request of the folder: what a wrapper would take. */
function pendingId(mem: MemFs): string | null {
    const name = [...mem.files.keys()].map(file => path.basename(file)).find(base => /^\d{14}_[0-9a-f]{8}\.txt$/.test(base));
    return name ? name.slice(0, -4) : null;
}

/** A wrapper that takes the pending request and appends `result`, or leaves it. */
async function wrapperTakes(mem: MemFs, result: string | null): Promise<void> {
    const id = pendingId(mem);
    if (!id) {
        throw new Error('no pending request');
    }
    await mem.fs.rename(path.join(folder, pendingName(id)), path.join(folder, takenName(id)));
    if (result !== null) {
        const file = path.join(folder, takenName(id));
        mem.files.set(file, mem.files.get(file)! + `--- taken 2026-11-28T15:30:00.912Z pid 1\nresult: ${result}\n`);
    }
}

function harness(options: { mem?: MemFs; ready?: Readiness; problem?: string | null; open?: (mem: MemFs) => Promise<void> } = {}) {
    const mem = options.mem ?? workspace(twoAgents);
    const clock = fakeClock();
    const notices: Array<{ line: AgentLine; logFile: string | null }> = [];
    const logs: string[] = [];
    const watching: boolean[] = [];
    let ready: Readiness = options.ready ?? { ready: true };
    let problem = options.problem ?? null;
    const ports: AgentCardPorts = {
        fs: mem.fs,
        clock,
        randomHex: () => '7f3a91c2',
        duetDataPath: data,
        firstFolder: () => ws,
        windowProblem: () => problem,
        readiness: vi.fn(async () => ready),
        openChat: vi.fn(async () => { await options.open?.(mem); }),
        openLog: vi.fn(async () => undefined),
        notify: (line, logFile) => { notices.push({ line, logFile }); },
        log: (level, message) => { logs.push(`${level}: ${message}`); },
        watch: on => { watching.push(on); }
    };
    const card = new AgentCard(ports);
    const views: AgentCardView[] = [];
    let visible = true;
    const listener = { update: (view: AgentCardView) => { views.push(JSON.parse(JSON.stringify(view))); }, visible: () => visible };
    return {
        mem, clock, ports, card, views, notices, logs, watching, listener,
        setReady: (value: Readiness) => { ready = value; },
        setProblem: (value: string | null) => { problem = value; },
        setVisible: (value: boolean) => { visible = value; },
        last: () => views[views.length - 1]
    };
}

const agent = (name: string, icon = '', description = 'd'): Agent => ({ file: `/a/${name}.md`, name, description, icon, hasInitialPrompt: false });

describe('the page model of the agent tiles', () => {
    it('tiles by name without regard to case, with the icon only when there is one', () => {
        expect(agentTiles([agent('socrates', '🦉', 'Asks'), agent('Aristotle'), agent('plato')])).toEqual([
            { name: 'Aristotle', description: 'd', icon: '' },
            { name: 'plato', description: 'd', icon: '' },
            { name: 'socrates', description: 'Asks', icon: '🦉' }
        ]);
    });

    it('an empty line stands instead of the tiles; before the first read the card is loading', () => {
        expect(cardView({ loaded: false, empty: null, agents: [], busy: false, waiting: null, line: null }))
            .toEqual({ loading: true, empty: null, tiles: [], busy: false, waiting: null, line: null });
        expect(cardView({ loaded: true, empty: { text: NO_AGENTS, warning: false }, agents: [agent('x')], busy: false, waiting: null, line: null }).tiles).toEqual([]);
    });

    it('the three outcomes as lines of the card', () => {
        expect(outcomeLine('Socrates', { kind: 'confirmed' })).toBeNull();
        expect(outcomeLine('Socrates', { kind: 'not-launched', reason: { kind: 'wrapper-error', reason: 'protocol 2 unsupported' } })).toEqual(
            { kind: 'error', text: 'Чат открылся без агента Socrates: обёртка ответила ошибкой: protocol 2 unsupported', log: true });
        expect(outcomeLine('Socrates', { kind: 'unconfirmed' })).toEqual({ kind: 'warning', text: 'Не удалось подтвердить запуск с агентом Socrates', log: true });
        expect(outcomeLine(null, { kind: 'confirmed' })).toBeNull();
        expect(outcomeLine(null, { kind: 'not-launched', reason: { kind: 'timeout' } })).toEqual(
            { kind: 'error', text: 'Обычный чат открылся без подтверждения обёртки: обёртка не забрала запрос за 15 с', log: true });
        expect(outcomeLine(null, { kind: 'not-launched', reason: { kind: 'open-failed', message: 'boom' } })).toEqual(
            { kind: 'error', text: 'Не удалось открыть вкладку Claude: boom', log: false });
        expect(outcomeLine(null, { kind: 'unconfirmed' })).toEqual({ kind: 'warning', text: 'Не удалось подтвердить запуск обычного чата', log: true });
        expect(failureText({ kind: 'timeout' })).toBe('обёртка не забрала запрос за 15 с');
        expect(failureText({ kind: 'open-failed', message: 'boom' })).toBe('команда открытия вкладки Claude завершилась ошибкой: boom');
        expect(failureText({ kind: 'request-lost', message: 'ENOENT' })).toBe('запрос на запуск пропал из папки запусков: ENOENT');
    });
});

describe('the agent card: what it shows', () => {
    it('the tiles of the workspace, sorted, and the watch while a page shows the card', async () => {
        const h = harness();
        const unsubscribe = h.card.subscribe(h.listener);
        expect(h.views[0].loading).toBe(true);
        await h.card.refresh();
        expect(h.last()).toEqual({
            loading: false, empty: null, busy: false, waiting: null, line: null,
            tiles: [
                { name: 'aristotle', description: 'Sorts things into kinds', icon: '' },
                { name: 'Socrates', description: 'Asks questions until the answer is clear', icon: '🦉' }
            ]
        });
        expect(h.watching).toEqual([true]);
        unsubscribe();
        expect(h.watching).toEqual([true, false]);
    });

    it.each([
        ['not a Duet workspace', createMemFs({ [agentFile('a.md')]: twoAgents['socrates.md'] }), { ready: true } as Readiness, { text: NOT_A_WORKSPACE, warning: false }],
        ['no agents', workspace(), { ready: true } as Readiness, { text: NO_AGENTS, warning: false }],
        ['the wrapper not ready', workspace(twoAgents), { ready: false, reason: 'Обёртка Duet не установлена — разверните бэкенд в Duet Host' } as Readiness,
            { text: 'Обёртка Duet не установлена — разверните бэкенд в Duet Host', warning: true }]
    ])('one line instead of the tiles: %s', async (_label, mem, ready, empty) => {
        const h = harness({ mem, ready });
        h.card.subscribe(h.listener);
        await h.card.refresh();
        expect(h.last()).toMatchObject({ loading: false, empty, tiles: [] });
    });

    it('a window problem comes first: the Claude extension missing, a remote window', async () => {
        const h = harness({ problem: 'Окно удалённое — обёртка Duet работает только в локальном окне' });
        h.card.subscribe(h.listener);
        await h.card.refresh();
        expect(h.last().empty).toEqual({ text: 'Окно удалённое — обёртка Duet работает только в локальном окне', warning: true });
        expect(h.ports.readiness).not.toHaveBeenCalled();
    });

    it('drawing the card asks the last readiness; a press and «Обновить» run the procedure again', async () => {
        const h = harness({ open: mem => wrapperTakes(mem, 'agent-added') });
        h.card.subscribe(h.listener);
        await h.card.refresh();
        expect(vi.mocked(h.ports.readiness).mock.calls.every(([fresh]) => fresh === false)).toBe(true);
        await h.card.press('Socrates');
        expect(vi.mocked(h.ports.readiness).mock.calls.at(-1)).toEqual([true]);
        await h.card.refresh(true);
        expect(vi.mocked(h.ports.readiness).mock.calls.at(-1)).toEqual([true]);
    });

    it('«Обновить» draws the readiness it checked: the tiles come back when the wrapper became ready', async () => {
        const h = harness({ ready: { ready: false, reason: 'В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента' } });
        h.card.subscribe(h.listener);
        await h.card.refresh();
        expect(h.last().tiles).toEqual([]);
        vi.mocked(h.ports.readiness).mockImplementation(async fresh => (fresh ? { ready: true } : { ready: false, reason: 'stale' }));
        await h.card.refresh(true);
        expect(h.last()).toMatchObject({ empty: null, tiles: [{ name: 'aristotle' }, { name: 'Socrates' }] });
    });

    it('a skipped file is logged once per reason', async () => {
        const h = harness({ mem: workspace({ ...twoAgents, 'broken.md': agentText(['description: no name']) }) });
        h.card.subscribe(h.listener);
        await h.card.refresh();
        await h.card.refresh();
        expect(h.logs.filter(line => line.includes('broken.md'))).toEqual([`warn: agent skipped: ${agentFile('broken.md')}: Claude Code does not load it: no name in the frontmatter`]);
    });
});

describe('the agent card: a press', () => {
    async function ready(options: Parameters<typeof harness>[0] = {}) {
        const h = harness(options);
        h.card.subscribe(h.listener);
        await h.card.refresh();
        h.views.length = 0;
        return h;
    }

    it('confirmed: the pressed tile waits, the request names the agent, then the card is as before with no line', async () => {
        let during: AgentCardView | undefined;
        let request = '';
        const h = await ready({
            open: async mem => {
                request = mem.files.get(path.join(folder, pendingName(pendingId(mem)!)))!;
                await wrapperTakes(mem, 'agent-added');
            }
        });
        h.listener.update = view => { during ??= view.waiting ? view : undefined; h.views.push(view); };
        await h.card.press('Socrates');
        expect(during).toMatchObject({ waiting: 'Socrates', line: null });
        expect(request).toContain('agent: Socrates\n');
        expect(request).toContain('workspace: DuetDev\n');
        expect(h.last()).toMatchObject({ waiting: null, line: null });
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(h.notices).toEqual([]);
    });

    it('not launched: the wrapper said error — an error line with «Открыть журнал», which opens wrapper.log of the launches folder', async () => {
        const h = await ready({ open: mem => wrapperTakes(mem, 'error protocol 2 unsupported, wrapper protocol 1') });
        await h.card.press('Socrates');
        expect(h.last().line).toEqual({ kind: 'error', text: 'Чат открылся без агента Socrates: обёртка ответила ошибкой: protocol 2 unsupported, wrapper protocol 1', log: true });
        await h.card.openLog();
        expect(h.ports.openLog).toHaveBeenCalledWith(path.join(folder, WRAPPER_LOG));
    });

    it('not launched: nobody took the request — expired at the deadline, counted on the monotonic clock', async () => {
        const h = await ready();
        await h.card.press('Socrates');
        expect(h.last().line?.text).toBe('Чат открылся без агента Socrates: обёртка не забрала запрос за 15 с');
        expect([...h.mem.files.keys()].some(file => path.basename(file).startsWith('_expired_'))).toBe(true);
        expect(h.clock.monotonic - 5000).toBe(15000);
    });

    it('unconfirmed: taken, no result line — a warning with «Открыть журнал»', async () => {
        const h = await ready({ open: mem => wrapperTakes(mem, null) });
        await h.card.press('Socrates');
        expect(h.last().line).toEqual({ kind: 'warning', text: 'Не удалось подтвердить запуск с агентом Socrates', log: true });
    });

    it('a failed open command settles at once', async () => {
        const h = await ready({ open: async () => { throw new Error('command not found'); } });
        await h.card.press('Socrates');
        expect(h.last().line?.text).toBe('Чат открылся без агента Socrates: команда открытия вкладки Claude завершилась ошибкой: command not found');
        expect(h.clock.monotonic).toBeLessThanOrEqual(5000 + 100);
    });

    it('a condition not met at the press is the line, and nothing is published or opened', async () => {
        const h = await ready();
        h.setReady({ ready: false, reason: 'В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента' });
        await h.card.press('Socrates');
        expect(h.last()).toMatchObject({ waiting: null, line: { kind: 'error', text: 'В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента', log: false } });
        h.setReady({ ready: true });
        h.setProblem('Расширение Claude Code не установлено или выключено — без него Duet не откроет чат с агентом');
        await h.card.press('Socrates');
        expect(h.last().line?.text).toBe('Расширение Claude Code не установлено или выключено — без него Duet не откроет чат с агентом');
        expect(h.ports.openChat).not.toHaveBeenCalled();
        expect([...h.mem.files.keys()].some(file => file.startsWith(folder))).toBe(false);
    });

    it('a request that cannot be published: the line, and no chat', async () => {
        const h = await ready();
        h.mem.fs.link = async () => { throw new Error('EACCES: permission denied'); };
        await h.card.press('Socrates');
        expect(h.last().line).toEqual({ kind: 'error', text: 'Не удалось положить запрос на запуск чата с агентом Socrates: EACCES: permission denied', log: false });
        expect(h.ports.openChat).not.toHaveBeenCalled();
    });

    it('a name the card does not show starts nothing', async () => {
        const h = await ready();
        await h.card.press('Mallory');
        expect(h.views).toEqual([]);
        expect(h.ports.openChat).not.toHaveBeenCalled();
    });

    it('while a launch waits, another tile and the plain chat start nothing', async () => {
        let release!: () => void;
        const h = await ready({ open: async () => { await new Promise<void>(resolve => { release = resolve; }); } });
        h.clock.onSleep.push(async () => {
            if (h.clock.monotonic === 5100) {
                await h.card.press('aristotle');
                await h.card.plainChat();
                await wrapperTakes(h.mem, 'agent-added');
                release();
            }
        });
        await h.card.press('Socrates');
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect([...h.mem.files.keys()].filter(file => path.basename(file).startsWith('_'))).toHaveLength(1);
        expect(h.last()).toMatchObject({ waiting: null, line: null });
    });

    /** An open command that settles when the test says so. */
    function heldOpen(h: ReturnType<typeof harness>) {
        const held: { release: () => void; fail: (error: Error) => void } = { release: () => undefined, fail: () => undefined };
        h.ports.openChat = vi.fn(() => new Promise<void>((resolve, reject) => { held.release = resolve; held.fail = reject; }));
        return held;
    }
    const launchFiles = (h: ReturnType<typeof harness>) => [...h.mem.files.keys()].filter(file => file.startsWith(folder));

    /** At `afterMs` of waiting on the fake clock, run `act` once. */
    function at(h: ReturnType<typeof harness>, afterMs: number, act: () => void | Promise<void>): void {
        let done = false;
        h.clock.onSleep.push(async () => {
            if (!done && h.clock.monotonic - 5000 >= afterMs) {
                done = true;
                await act();
            }
        });
    }
    const notReady: Readiness = { ready: false, reason: 'В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента' };

    it('the plain chat publishes a request without the agent line, holds the card while it waits, and is confirmed by result: no-agent', async () => {
        let request = '';
        const h = await ready({ open: async mem => { request = mem.files.get(path.join(folder, pendingName(pendingId(mem)!)))!; } });
        let during: AgentCardView | undefined;
        at(h, 300, async () => {
            during = h.card.view();
            await wrapperTakes(h.mem, 'no-agent');
        });
        await h.card.plainChat();
        expect(request).toBe('protocol: 1\ncreated: 2026-11-28T15:30:00.123Z\nworkspace: DuetDev\n');
        expect(during).toMatchObject({ busy: true, waiting: null, line: null });
        expect(h.views[0]).toMatchObject({ busy: true, waiting: null });
        expect(h.last()).toMatchObject({ busy: false, waiting: null, line: null });
        expect(h.card.busy).toBe(false);
        expect(h.clock.monotonic - 5000).toBe(300);
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(h.ports.readiness).toHaveBeenLastCalledWith(true);
        expect(h.logs.some(line => /^info: launch 20261128153015_7f3a91c2 of the plain chat: confirmed$/.test(line))).toBe(true);
        expect(h.notices).toEqual([]);
    });

    it('the plain chat then an immediate tile press: the press is refused until the plain outcome, then goes through', async () => {
        const h = await ready({ open: async () => undefined });
        at(h, 100, async () => {
            await h.card.press('Socrates');
            await h.card.press('aristotle');
            await h.card.plainChat();
            expect(h.card.busy).toBe(true);
            // the open command has settled long ago; the plain tab's claude takes its request only now
            await wrapperTakes(h.mem, 'no-agent');
        });
        await h.card.plainChat();
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(launchFiles(h).map(file => path.basename(file))).toEqual(['_20261128153015_7f3a91c2.txt']);
        expect(h.card.busy).toBe(false);
        h.ports.randomHex = () => '0000000b';
        h.ports.openChat = vi.fn(async () => { await wrapperTakes(h.mem, 'agent-added'); });
        await h.card.press('Socrates');
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(h.last()).toMatchObject({ busy: false, line: null });
        expect(launchFiles(h)).toHaveLength(2);
    });

    it.each([
        ['the wrapper answers an error', (mem: MemFs) => wrapperTakes(mem, 'error protocol 1 unsupported, wrapper protocol 2'),
            { kind: 'error', text: 'Обычный чат открылся без подтверждения обёртки: обёртка ответила ошибкой: protocol 1 unsupported, wrapper protocol 2', log: true }],
        ['the wrapper answers as for a tile', (mem: MemFs) => wrapperTakes(mem, 'agent-added'),
            { kind: 'error', text: 'Обычный чат открылся без подтверждения обёртки: обёртка ответила ошибкой: agent-added', log: true }],
        ['nobody takes the request', async () => undefined,
            { kind: 'error', text: 'Обычный чат открылся без подтверждения обёртки: обёртка не забрала запрос за 15 с', log: true }],
        ['taken with no result line', (mem: MemFs) => wrapperTakes(mem, null),
            { kind: 'warning', text: 'Не удалось подтвердить запуск обычного чата', log: true }],
        ['the open command fails', async () => { throw new Error('no such command'); },
            { kind: 'error', text: 'Не удалось открыть вкладку Claude: no such command', log: false }]
    ] as const)('the outcomes of the plain chat: %s', async (_label, open, line) => {
        const h = await ready({ open });
        await h.card.plainChat();
        expect(h.last()).toMatchObject({ busy: false, waiting: null, line });
        expect(h.card.busy).toBe(false);
        if (line.log) {
            await h.card.openLog();
            expect(h.ports.openLog).toHaveBeenCalledWith(path.join(folder, WRAPPER_LOG));
        }
    });

    it('a plain chat nobody answers holds the card until the deadline on the monotonic clock, and expires its request', async () => {
        const h = await ready();
        let busyAt14s = false;
        at(h, 14_900, () => { busyAt14s = h.card.busy; });
        await h.card.plainChat();
        expect(busyAt14s).toBe(true);
        expect(h.clock.monotonic - 5000).toBe(15_000);
        expect(launchFiles(h).map(file => path.basename(file))).toEqual(['_expired_20261128153015_7f3a91c2.txt']);
        expect(h.card.busy).toBe(false);
    });

    it('a plain chat whose open command never settles releases the card at the deadline', async () => {
        const h = await ready();
        heldOpen(h);
        await h.card.plainChat();
        expect(h.clock.monotonic - 5000).toBe(15_000);
        expect(h.last()).toMatchObject({ busy: false, line: { kind: 'error', text: 'Обычный чат открылся без подтверждения обёртки: обёртка не забрала запрос за 15 с' } });
        h.ports.openChat = vi.fn(async () => { await wrapperTakes(h.mem, 'agent-added'); });
        await h.card.press('Socrates');
        expect(h.ports.openChat).toHaveBeenCalledOnce();
    });

    it('a plain chat whose request cannot be published: the line, and no chat', async () => {
        const h = await ready();
        h.mem.fs.link = async () => { throw new Error('EACCES: permission denied'); };
        await h.card.plainChat();
        expect(h.last()).toMatchObject({ busy: false, line: { kind: 'error', text: 'Не удалось положить запрос на запуск обычного чата: EACCES: permission denied', log: false } });
        expect(h.ports.openChat).not.toHaveBeenCalled();
    });

    it('the plain chat in a workspace with no agents publishes its request all the same', async () => {
        const h = await ready({ mem: workspace(), open: mem => wrapperTakes(mem, 'no-agent') });
        expect(h.card.view().empty).toEqual({ text: NO_AGENTS, warning: false });
        await h.card.plainChat();
        expect(launchFiles(h)).toHaveLength(1);
        expect(h.last()).toMatchObject({ busy: false, line: null });
    });

    it.each([
        ['the wrapper not ready', (h: ReturnType<typeof harness>) => { h.setReady(notReady); }],
        ['a window problem', (h: ReturnType<typeof harness>) => { h.setProblem('Окно удалённое — обёртка Duet работает только в локальном окне'); }],
        ['no DuetData', (h: ReturnType<typeof harness>) => { (h.ports as { duetDataPath: string | null }).duetDataPath = null; }],
        ['a check that throws', (h: ReturnType<typeof harness>) => { vi.mocked(h.ports.readiness).mockRejectedValue(new Error('boom')); }]
    ])('no wrapper to take a request (%s): the tab opens with no request, the card held only until the open command settles', async (_label, setUp) => {
        const h = await ready();
        setUp(h);
        const held = heldOpen(h);
        let during: AgentCardView | undefined;
        at(h, 200, async () => {
            during = h.card.view();
            await h.card.press('Socrates');
            await h.card.plainChat();
            held.release();
        });
        await h.card.plainChat();
        expect(during).toMatchObject({ busy: true, waiting: null });
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(launchFiles(h)).toEqual([]);
        expect(h.clock.monotonic - 5000).toBeLessThan(1000);
        expect(h.last()).toMatchObject({ busy: false, waiting: null, line: null });
    });

    it('a plain chat with no request whose open command never settles: released at 15 s with a warning', async () => {
        const h = await ready();
        h.setReady(notReady);
        heldOpen(h);
        await h.card.plainChat();
        expect(h.clock.monotonic - 5000).toBe(15_000);
        expect(h.last()).toMatchObject({ busy: false, line: { kind: 'warning', text: 'Команда открытия вкладки Claude не завершилась за 15 с', log: false } });
        expect(launchFiles(h)).toEqual([]);
        await h.card.press('Socrates');
        expect(h.ports.openChat).toHaveBeenCalledTimes(1); // refused for its own reason, the wrapper not ready, not for busy
        expect(h.last().line?.text).toBe(notReady.reason);
    });

    it('a plain chat with no request whose open command fails, or throws at once: the line, the card released', async () => {
        const h = await ready({ ready: notReady });
        const held = heldOpen(h);
        at(h, 100, () => { held.fail(new Error('no such command')); });
        await h.card.plainChat();
        expect(h.last()).toMatchObject({ busy: false, line: { kind: 'error', text: 'Не удалось открыть вкладку Claude: no such command', log: false } });
        h.ports.openChat = () => { throw new Error('sync'); };
        await h.card.plainChat();
        expect(h.last()).toMatchObject({ busy: false, line: { kind: 'error', text: 'Не удалось открыть вкладку Claude: sync' } });
    });

    it('the chooser closed and opened again while the plain chat waits: the new page shows it busy and refuses a press', async () => {
        const h = await ready({ open: async () => undefined });
        const views: AgentCardView[] = [];
        let unsubscribe: () => void = () => undefined;
        at(h, 100, async () => {
            h.card.subscribe({ update: () => undefined, visible: () => true })();
            unsubscribe = h.card.subscribe({ update: view => { views.push(JSON.parse(JSON.stringify(view))); }, visible: () => true });
            await h.card.press('Socrates');
            await wrapperTakes(h.mem, 'no-agent');
        });
        await h.card.plainChat();
        expect(views[0]).toMatchObject({ busy: true, waiting: null });
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(views.at(-1)).toMatchObject({ busy: false, line: null });
        unsubscribe();
    });

    it('the only page closed while the plain chat waits: a page opened later shows it busy until the outcome, which then is a notification', async () => {
        const h = harness({ open: mem => wrapperTakes(mem, null) });
        const first = h.card.subscribe(h.listener);
        await h.card.refresh();
        const views: AgentCardView[] = [];
        let unsubscribe: () => void = () => undefined;
        at(h, 100, () => { first(); });
        at(h, 200, async () => {
            unsubscribe = h.card.subscribe({ update: view => { views.push(JSON.parse(JSON.stringify(view))); }, visible: () => false });
            await h.card.press('aristotle');
        });
        await h.card.plainChat();
        expect(views[0]).toMatchObject({ busy: true });
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(views.at(-1)).toMatchObject({ busy: false, line: { kind: 'warning', text: 'Не удалось подтвердить запуск обычного чата' } });
        expect(h.notices).toEqual([{ line: { kind: 'warning', text: 'Не удалось подтвердить запуск обычного чата', log: true }, logFile: path.join(folder, WRAPPER_LOG) }]);
        unsubscribe();
    });

    it('the chooser closed and opened again during a launch: the new page shows the wait and its plain chat starts nothing', async () => {
        const h = harness({ open: async () => undefined });
        const first = h.card.subscribe(h.listener);
        await h.card.refresh();
        const views: AgentCardView[] = [];
        let unsubscribe: () => void = () => undefined;
        h.clock.onSleep.push(async () => {
            if (h.clock.monotonic === 5100) {
                first();
                unsubscribe = h.card.subscribe({ update: view => { views.push(JSON.parse(JSON.stringify(view))); }, visible: () => true });
                await h.card.plainChat();
                await wrapperTakes(h.mem, 'agent-added');
            }
        });
        await h.card.press('Socrates');
        expect(views[0]).toMatchObject({ busy: true, waiting: 'Socrates' });
        expect(h.ports.openChat).toHaveBeenCalledOnce();
        expect(views.at(-1)).toMatchObject({ busy: false, waiting: null });
        unsubscribe();
    });

    it('a page closed during the wait: the outcome is a notification with the log, and no page keeps it', async () => {
        const h = harness({ open: mem => wrapperTakes(mem, 'error no chat arguments') });
        const unsubscribe = h.card.subscribe(h.listener);
        await h.card.refresh();
        h.clock.onSleep.push(() => { unsubscribe(); });
        h.ports.openChat = vi.fn(async () => undefined);
        // the wrapper answers only after the page has gone
        h.clock.onSleep.push(async () => { if (h.clock.monotonic === 5200) { await wrapperTakes(h.mem, 'error no chat arguments'); } });
        await h.card.press('Socrates');
        expect(h.notices).toEqual([{
            line: { kind: 'error', text: 'Чат открылся без агента Socrates: обёртка ответила ошибкой: no chat arguments', log: true },
            logFile: path.join(folder, WRAPPER_LOG)
        }]);
        expect(h.card.view().line).toBeNull();
    });

    it('a hidden page: the notification and the line both', async () => {
        const h = await ready({ open: mem => wrapperTakes(mem, null) });
        h.setVisible(false);
        await h.card.press('Socrates');
        expect(h.notices.map(notice => notice.line.kind)).toEqual(['warning']);
        expect(h.last().line?.kind).toBe('warning');
    });

    it('a confirmed launch notifies nobody, seen or not', async () => {
        const h = await ready({ open: mem => wrapperTakes(mem, 'agent-added') });
        h.setVisible(false);
        await h.card.press('Socrates');
        expect(h.notices).toEqual([]);
    });

    it('a new press clears the line of the last one', async () => {
        const h = await ready({ open: mem => wrapperTakes(mem, null) });
        await h.card.press('Socrates');
        expect(h.last().line).not.toBeNull();
        h.ports.openChat = vi.fn(async () => { await wrapperTakes(h.mem, 'agent-added'); });
        await h.card.press('aristotle');
        expect(h.last().line).toBeNull();
        expect([...h.mem.files.keys()].filter(file => path.basename(file).startsWith('_') && !path.basename(file).startsWith('_expired_'))).toHaveLength(2);
    });
});
