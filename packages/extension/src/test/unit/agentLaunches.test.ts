import { describe, it, expect, afterEach } from 'vitest';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import { createMemFs, MemFs } from './helpers/memFs';
import { nodeFs } from '../../core/fs';
import {
    awaitLaunch, classifyLaunchFile, deadlineOf, expireRequest, isExpired, LaunchClock, launchesFolder, launchFolderNameProblem,
    LAUNCH_PROTOCOL, parseRequestLines, pendingName, pressNewChat, publishRequest, readResult, requestId, requestText,
    staleLaunchFiles, takenName, expiredName, tempName, OPEN_CHAT_ARGS, OPEN_CHAT_COMMAND
} from '../../core/agents/launches';

const folder = launchesFolder('/data', 'DuetDev');
const click = Date.parse('2026-11-28T15:30:00.123Z');

/** Two clocks that move only when the button sleeps; the wall clock can be set apart, as a change of the system time does. */
function fakeClock(utc = click, monotonic = 5000): LaunchClock & { utc: number; monotonic: number; onSleep: Array<() => void | Promise<void>> } {
    const c = {
        utc, monotonic,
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

/** What a wrapper does with a pending request: the rename that takes it, then the lines it appends. */
async function take(mem: MemFs, id: string): Promise<void> {
    await mem.fs.rename(path.join(folder, pendingName(id)), path.join(folder, takenName(id)));
}
async function append(mem: MemFs, id: string, text: string): Promise<void> {
    const file = path.join(folder, takenName(id));
    mem.files.set(file, mem.files.get(file)! + text);
}
const taken = (pid = 81808) => `--- taken 2026-11-28T15:30:00.912Z pid ${pid}\n`;

function published(mem: MemFs, id: string) {
    mem.dirs.add(folder);
    mem.files.set(path.join(folder, pendingName(id)), requestText({ agent: 'Socrates', createdUtcMs: click, workspace: 'DuetDev' }));
}

describe('request ids', () => {
    it('the deadline is the click plus 15 s in UTC, then 8 hex characters', () => {
        expect(requestId(click, '7f3a91c2')).toBe('20261128153015_7f3a91c2');
        expect(requestId(Date.parse('2026-12-31T23:59:50.999Z'), '00000000')).toBe('20270101000005_00000000');
        expect(() => requestId(click, '7F3A91C2')).toThrow();
        expect(() => requestId(click, '7f3a91')).toThrow();
    });

    it('the deadline is read back; a text that is not an id has none', () => {
        expect(deadlineOf('20261128153015_7f3a91c2')).toBe(Date.parse('2026-11-28T15:30:15Z'));
        expect(deadlineOf('20261328153015_7f3a91c2')).toBeNull();
        expect(deadlineOf('20261128153015_7f3a91c')).toBeNull();
        expect(deadlineOf('20261128153015-7f3a91c2')).toBeNull();
    });

    it('names sort as deadlines do', () => {
        const ids = [requestId(click + 3_600_000, 'aaaaaaaa'), requestId(click, 'ffffffff'), requestId(click + 1000, '00000000')];
        expect([...ids].sort()).toEqual([ids[1], ids[2], ids[0]]);
    });

    it('a request is valid through the whole second of its deadline, expired after it', () => {
        const id = '20261128153015_7f3a91c2';
        expect(isExpired(id, Date.parse('2026-11-28T15:30:15.999Z'))).toBe(false);
        expect(isExpired(id, Date.parse('2026-11-28T15:30:16.000Z'))).toBe(true);
        expect(isExpired('garbage', click)).toBe(true);
    });

    it('file names and their states; the log is no request', () => {
        const id = '20261128153015_7f3a91c2';
        expect([tempName(id), pendingName(id), takenName(id), expiredName(id)]).toEqual(
            ['.20261128153015_7f3a91c2.tmp', '20261128153015_7f3a91c2.txt', '_20261128153015_7f3a91c2.txt', '_expired_20261128153015_7f3a91c2.txt']);
        expect(classifyLaunchFile(tempName(id))).toEqual({ kind: 'temp', id });
        expect(classifyLaunchFile(pendingName(id))).toEqual({ kind: 'pending', id });
        expect(classifyLaunchFile(takenName(id))).toEqual({ kind: 'taken', id });
        expect(classifyLaunchFile(expiredName(id))).toEqual({ kind: 'expired', id });
        expect(classifyLaunchFile('wrapper.log')).toBeNull();
        expect(classifyLaunchFile('wrapper.log.1')).toBeNull();
        expect(classifyLaunchFile('notes.txt')).toBeNull();
    });

    it('the launches folder is DuetData/workspaces/<name>/chatLaunches; a name must be one path segment', () => {
        expect(launchesFolder('/data', 'МетаЛаб')).toBe(path.join('/data', 'workspaces', 'МетаЛаб', 'chatLaunches'));
        expect(launchFolderNameProblem('Duet Dev')).toBeNull();
        for (const bad of ['', '.', '..', 'a/b', 'a\\b', '.hidden', 'a\u0001b']) {
            expect(launchFolderNameProblem(bad)).not.toBeNull();
        }
    });
});

describe('request text', () => {
    it('four lines key: value, LF', () => {
        expect(requestText({ agent: 'Socrates', createdUtcMs: click, workspace: 'DuetDev' }))
            .toBe(`protocol: ${LAUNCH_PROTOCOL}\nagent: Socrates\ncreated: 2026-11-28T15:30:00.123Z\nworkspace: DuetDev\n`);
    });

    it('the plain chat\'s request: the same lines without the agent line', () => {
        const text = requestText({ agent: null, createdUtcMs: click, workspace: 'DuetDev' });
        expect(text).toBe(`protocol: ${LAUNCH_PROTOCOL}\ncreated: 2026-11-28T15:30:00.123Z\nworkspace: DuetDev\n`);
        expect(parseRequestLines(text).has('agent')).toBe(false);
    });

    it('a line splits at its first colon; key and value are trimmed', () => {
        const fields = parseRequestLines('protocol: 1\r\n agent :  Mr: Smith  \nno colon\ncreated:2026\n');
        expect(fields.get('protocol')).toBe('1');
        expect(fields.get('agent')).toBe('Mr: Smith');
        expect(fields.get('created')).toBe('2026');
        expect(fields.has('no colon')).toBe(false);
    });

    it('the result line of the wrapper', () => {
        expect(readResult(`protocol: 1\n${taken()}`)).toBeNull();
        expect(readResult(`${taken()}result: agent-added\n`)).toEqual({ kind: 'agent-added' });
        expect(readResult(`${taken()}result: agent-added`)).toEqual({ kind: 'agent-added' });
        expect(readResult(`${taken()}result: error protocol 2 unsupported, wrapper protocol 1\n`))
            .toEqual({ kind: 'error', reason: 'protocol 2 unsupported, wrapper protocol 1' });
        expect(readResult(`${taken()}result: agent-add`)).toBeNull();
        expect(readResult(`${taken()}result: no-agent\n`)).toEqual({ kind: 'no-agent' });
        expect(readResult(`${taken()}result: no-agent`)).toEqual({ kind: 'no-agent' });
        expect(readResult(`${taken()}result: no-age`)).toBeNull();
        expect(readResult(`${taken()}result: launched-somehow\n`)).toEqual({ kind: 'error', reason: 'launched-somehow' });
    });

    it('files of requests older than 30 days are stale in every state; recent ones, the log and other files are not', () => {
        const now = Date.parse('2026-11-28T12:00:00Z');
        const old = requestId(Date.parse('2026-10-28T11:00:00Z'), 'aaaaaaaa');
        const recent = requestId(Date.parse('2026-10-30T12:00:00Z'), 'bbbbbbbb');
        expect(staleLaunchFiles([
            takenName(old), expiredName(old), pendingName(old), tempName(old),
            takenName(recent), expiredName(recent), pendingName(recent), tempName(recent),
            'wrapper.log', 'wrapper.log.1', 'notes.txt', `_${old}.log`
        ], now)).toEqual([takenName(old), expiredName(old), pendingName(old), tempName(old)]);
    });

    it('the chat tab opens without a session and with programmatic, so the Claude extension writes no setting', () => {
        expect(OPEN_CHAT_COMMAND).toBe('claude-vscode.editor.open');
        // (sessionId, prompt, viewColumn, groupId, fullEditor, options)
        expect(OPEN_CHAT_ARGS).toEqual([undefined, undefined, undefined, undefined, undefined, { programmatic: 'pin-to-panel' }]);
        expect(OPEN_CHAT_ARGS).toHaveLength(6);
    });
});

describe('publication without overwriting', () => {
    it('the request is linked from its temporary file, which is gone; folder 700, file 600', async () => {
        const mem = createMemFs();
        const clock = fakeClock();
        const { id } = await pressNewChat(mem.fs, clock, () => '7f3a91c2',
            { folder, agent: 'Socrates', workspace: 'DuetDev', clickUtcMs: click, clickMonotonicMs: clock.monotonic },
            async () => { await take(mem, '20261128153015_7f3a91c2'); await append(mem, '20261128153015_7f3a91c2', `${taken()}result: agent-added\n`); });
        expect(id).toBe('20261128153015_7f3a91c2');
        expect(mem.modes.get(folder)).toBe(0o700);
        expect(mem.modes.get(path.join(folder, takenName(id)))).toBe(0o600);
        expect(mem.files.has(path.join(folder, tempName(id)))).toBe(false);
        expect(mem.files.get(path.join(folder, takenName(id)))).toBe(
            `protocol: 1\nagent: Socrates\ncreated: 2026-11-28T15:30:00.123Z\nworkspace: DuetDev\n${taken()}result: agent-added\n`);
    });

    it('the plain chat\'s press publishes a request without the agent line and waits for result: no-agent', async () => {
        const mem = createMemFs();
        const clock = fakeClock();
        let body = '';
        const { id, outcome } = await pressNewChat(mem.fs, clock, () => '7f3a91c2',
            { folder, agent: null, workspace: 'DuetDev', clickUtcMs: click, clickMonotonicMs: clock.monotonic },
            async () => {
                const pending = path.join(folder, pendingName('20261128153015_7f3a91c2'));
                body = mem.files.get(pending)!;
                await take(mem, '20261128153015_7f3a91c2');
                await append(mem, '20261128153015_7f3a91c2', `${taken()}result: no-agent\n`);
            });
        expect(id).toBe('20261128153015_7f3a91c2');
        expect(body).toBe('protocol: 1\ncreated: 2026-11-28T15:30:00.123Z\nworkspace: DuetDev\n');
        expect(outcome).toEqual({ kind: 'confirmed' });
    });

    it('two windows publish at once: both requests whole, each through its own temporary file', async () => {
        const mem = createMemFs();
        const temps: string[] = [];
        const watching = { ...mem.fs, writeFile: async (p: string, d: string, e: 'utf8') => { temps.push(path.basename(p)); await mem.fs.writeFile(p, d, e); } };
        await mem.fs.mkdir(folder, { recursive: true });
        const a = requestId(click, 'aaaaaaaa');
        const b = requestId(click, 'bbbbbbbb');
        await Promise.all([
            publishRequest(watching, folder, a, { agent: 'Socrates', createdUtcMs: click, workspace: 'DuetDev' }),
            publishRequest(watching, folder, b, { agent: 'Plato', createdUtcMs: click, workspace: 'DuetDev' })
        ]);
        expect(temps).toEqual([tempName(a), tempName(b)]);
        expect(parseRequestLines(mem.files.get(path.join(folder, pendingName(a)))!).get('agent')).toBe('Socrates');
        expect(parseRequestLines(mem.files.get(path.join(folder, pendingName(b)))!).get('agent')).toBe('Plato');
        expect([...mem.files.keys()].filter(f => f.endsWith('.tmp'))).toEqual([]);
    });

    it('a published request never changes: a publication under a taken name fails and leaves it alone', async () => {
        const mem = createMemFs();
        await mem.fs.mkdir(folder, { recursive: true });
        const id = requestId(click, 'aaaaaaaa');
        await publishRequest(mem.fs, folder, id, { agent: 'Socrates', createdUtcMs: click, workspace: 'DuetDev' });
        const before = mem.files.get(path.join(folder, pendingName(id)));
        await expect(publishRequest(mem.fs, folder, id, { agent: 'Plato', createdUtcMs: click, workspace: 'DuetDev' })).rejects.toMatchObject({ code: 'EEXIST' });
        expect(mem.files.get(path.join(folder, pendingName(id)))).toBe(before);
        expect(mem.files.has(path.join(folder, tempName(id)))).toBe(false);
    });

    it('a window publishes while another publishes and a wrapper takes a request: no id repeats, nothing is overwritten', async () => {
        const mem = createMemFs();
        const clock = fakeClock();
        const random = ['11111111', '22222222'];
        const ids: string[] = [];
        // The ids are learned from the links: a press names its request before it opens the chat
        const disk = { ...mem.fs, link: async (from: string, to: string) => { ids.push(path.basename(to, '.txt')); await mem.fs.link(from, to); } };
        const press = (agent: string, onOpen: (id: string) => Promise<void>) => pressNewChat(disk, clock, () => random.shift()!,
            { folder, agent, workspace: 'DuetDev', clickUtcMs: click, clickMonotonicMs: clock.monotonic },
            async () => { await onOpen(ids[ids.length - 1]); });
        const first = press('Socrates', async id => {
            await take(mem, id);
            // the second window publishes while the wrapper of the first has taken but not yet answered
            const second = await press('Plato', async id2 => { await take(mem, id2); await append(mem, id2, `${taken(2)}result: agent-added\n`); });
            expect(second.outcome).toEqual({ kind: 'confirmed' });
            await append(mem, id, `${taken(1)}result: agent-added\n`);
        });
        expect((await first).outcome).toEqual({ kind: 'confirmed' });
        expect(new Set(ids).size).toBe(2);
        expect(ids.every(id => id.startsWith('20261128153015_'))).toBe(true);
        expect(parseRequestLines(mem.files.get(path.join(folder, takenName(ids[0])))!).get('agent')).toBe('Socrates');
        expect(parseRequestLines(mem.files.get(path.join(folder, takenName(ids[1])))!).get('agent')).toBe('Plato');
    });

    it('each press removes the stale files of requests in every state, and keeps the log', async () => {
        const mem = createMemFs();
        const old = requestId(click - 40 * 24 * 3600 * 1000, 'aaaaaaaa');
        const recent = requestId(click - 10 * 24 * 3600 * 1000, 'bbbbbbbb');
        for (const name of [takenName(old), expiredName(old), pendingName(old), tempName(old), takenName(recent), 'wrapper.log', 'wrapper.log.1']) {
            mem.files.set(path.join(folder, name), 'x');
        }
        mem.dirs.add(folder);
        const clock = fakeClock();
        await pressNewChat(mem.fs, clock, () => 'cccccccc',
            { folder, agent: 'Socrates', workspace: 'DuetDev', clickUtcMs: click, clickMonotonicMs: clock.monotonic }, async () => undefined);
        const names = [...mem.files.keys()].filter(f => path.dirname(f) === folder).map(f => path.basename(f)).sort();
        expect(names).toEqual([takenName(recent), expiredName(requestId(click, 'cccccccc')), 'wrapper.log', 'wrapper.log.1'].sort());
    });
});

describe('the three outcomes of the button', () => {
    const id = requestId(click, '7f3a91c2');
    const start = () => {
        const mem = createMemFs();
        published(mem, id);
        const clock = fakeClock();
        return { mem, clock, input: { folder, id, expect: 'agent-added' as const, clickMonotonicMs: clock.monotonic } };
    };

    it('confirmed: the taken request says result: agent-added', async () => {
        const { mem, clock, input } = start();
        clock.onSleep.push(async () => {
            if (clock.monotonic - input.clickMonotonicMs === 3000) {
                await take(mem, id);
                await append(mem, id, `${taken()}result: agent-added\n`);
            }
        });
        expect(await awaitLaunch(mem.fs, clock, input, async () => undefined)).toEqual({ kind: 'confirmed' });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(3000);
    });

    it('not launched: the wrapper answers result: error, and its reason is shown', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => {
            await take(mem, id);
            await append(mem, id, `${taken()}result: error agent empty\n`);
        });
        expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'wrapper-error', reason: 'agent empty' } });
    });

    it('not launched: nobody took the request by the deadline, and the button expired it', async () => {
        const { mem, clock, input } = start();
        expect(await awaitLaunch(mem.fs, clock, input, async () => undefined)).toEqual({ kind: 'not-launched', reason: { kind: 'timeout' } });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(15_000);
        expect(mem.files.has(path.join(folder, expiredName(id)))).toBe(true);
        expect(mem.files.has(path.join(folder, pendingName(id)))).toBe(false);
    });

    it('unconfirmed: the wrapper stopped between the rename and its answer; the button waits 2 s more and gives up', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => { await take(mem, id); await append(mem, id, taken()); });
        expect(outcome).toEqual({ kind: 'unconfirmed' });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(17_000);
        expect(mem.files.has(path.join(folder, expiredName(id)))).toBe(false);
    });

    it('the wrapper takes the request in the last moment: its answer during the extra 2 s counts', async () => {
        const { mem, clock, input } = start();
        let renamed = false;
        const racing = {
            ...mem.fs,
            // the wrapper renames right before the button tries to expire the request
            rename: async (from: string, to: string) => {
                if (!renamed && to.endsWith(expiredName(id))) {
                    renamed = true;
                    await take(mem, id);
                }
                await mem.fs.rename(from, to);
            }
        };
        clock.onSleep.push(async () => {
            if (renamed && clock.monotonic - input.clickMonotonicMs === 16_000) {
                await append(mem, id, `${taken()}result: agent-added\n`);
            }
        });
        expect(await awaitLaunch(racing, clock, input, async () => undefined)).toEqual({ kind: 'confirmed' });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(16_000);
    });

    it('the open command fails: the same settling at once, without waiting for the deadline', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => { throw new Error('command not found'); });
        expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'open-failed', message: 'command not found' } });
        expect(clock.monotonic).toBe(input.clickMonotonicMs);
        expect(mem.files.has(path.join(folder, expiredName(id)))).toBe(true);
    });

    it('the open command never returns and no wrapper acts: the deadline still ends the wait', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, () => new Promise<void>(() => undefined));
        expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'timeout' } });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(15_000);
    });

    it('the open command never returns but the wrapper confirms: confirmed when it does', async () => {
        const { mem, clock, input } = start();
        clock.onSleep.push(async () => {
            if (clock.monotonic - input.clickMonotonicMs === 3000) {
                await take(mem, id);
                await append(mem, id, `${taken()}result: agent-added\n`);
            }
        });
        expect(await awaitLaunch(mem.fs, clock, input, () => new Promise<void>(() => undefined))).toEqual({ kind: 'confirmed' });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(3000);
    });

    it('the open command fails after a wrapper took the request: its answer decides', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => {
            await take(mem, id);
            await append(mem, id, `${taken()}result: agent-added\n`);
            throw new Error('late failure');
        });
        expect(outcome).toEqual({ kind: 'confirmed' });
    });

    it('the wait counts from the click on the monotonic clock: the open command takes its share, a change of the system time does not', async () => {
        const { mem, clock, input } = start();
        clock.onSleep.push(() => { clock.utc -= 3_600_000; }); // the system clock goes back an hour at every step
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => { clock.monotonic += 4000; clock.utc += 4000; });
        expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'timeout' } });
        expect(clock.monotonic - input.clickMonotonicMs).toBe(15_000);
    });

    it('a request that vanished — neither pending nor taken — is not launched, with the reason', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => { await mem.fs.unlink(path.join(folder, pendingName(id))); });
        expect(outcome).toMatchObject({ kind: 'not-launched', reason: { kind: 'request-lost' } });
    });

    it('the wrapper set changes between the check and the publication: the wrapper refuses by protocol, the button shows why', async () => {
        const { mem, clock, input } = start();
        // a wrapper of another protocol reads the request and refuses it
        const outcome = await awaitLaunch(mem.fs, clock, input, async () => {
            await take(mem, id);
            const request = parseRequestLines(mem.files.get(path.join(folder, takenName(id)))!);
            await append(mem, id, `${taken()}result: error protocol ${request.get('protocol')} unsupported, wrapper protocol 2\n`);
        });
        expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'wrapper-error', reason: 'protocol 1 unsupported, wrapper protocol 2' } });
    });

    it('a plain chat\'s request is confirmed by result: no-agent', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, { ...input, expect: 'no-agent' }, async () => {
            await take(mem, id);
            await append(mem, id, `${taken()}result: no-agent\n`);
        });
        expect(outcome).toEqual({ kind: 'confirmed' });
    });

    it('the other success is an answer to a request the button did not make: a wrapper error', async () => {
        for (const [wanted, answer] of [['agent-added', 'no-agent'], ['no-agent', 'agent-added']] as const) {
            const { mem, clock, input } = start();
            const outcome = await awaitLaunch(mem.fs, clock, { ...input, expect: wanted }, async () => {
                await take(mem, id);
                await append(mem, id, `${taken()}result: ${answer}\n`);
            });
            expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'wrapper-error', reason: answer } });
        }
    });

    it('an open command that throws at once is a failed open, not a rejection of the wait', async () => {
        const { mem, clock, input } = start();
        const outcome = await awaitLaunch(mem.fs, clock, input, () => { throw new Error('sync'); });
        expect(outcome).toEqual({ kind: 'not-launched', reason: { kind: 'open-failed', message: 'sync' } });
        expect(mem.files.has(path.join(folder, expiredName(id)))).toBe(true);
    });

    it('expiring fails once a wrapper has taken the request', async () => {
        const { mem } = start();
        await take(mem, id);
        expect((await expireRequest(mem.fs, folder, id)).expired).toBe(false);
        expect(mem.files.has(path.join(folder, expiredName(id)))).toBe(false);
    });
});

describe('on a real disk', () => {
    let dir: string | null = null;
    afterEach(() => {
        if (dir) {
            fs.rmSync(dir, { recursive: true, force: true });
            dir = null;
        }
    });

    it('link never overwrites; the request and its folder are the owner\'s alone', async () => {
        dir = fs.mkdtempSync(path.join(os.tmpdir(), 'duet-launches-'));
        const launches = path.join(dir, 'workspaces', 'DuetDev', 'chatLaunches');
        fs.writeFileSync(path.join(dir, 'a'), 'first');
        fs.writeFileSync(path.join(dir, 'b'), 'second');
        await expect(nodeFs.link(path.join(dir, 'a'), path.join(dir, 'b'))).rejects.toMatchObject({ code: 'EEXIST' });
        expect(fs.readFileSync(path.join(dir, 'b'), 'utf8')).toBe('second');

        const clock = fakeClock();
        const { id } = await pressNewChat(nodeFs, clock, () => '7f3a91c2',
            { folder: launches, agent: 'Socrates', workspace: 'DuetDev', clickUtcMs: click, clickMonotonicMs: clock.monotonic },
            async () => { throw new Error('no editor'); });
        expect(fs.readdirSync(launches)).toEqual([expiredName(id)]);
        if (process.platform !== 'win32') {
            expect(fs.statSync(launches).mode & 0o777).toBe(0o700);
            expect(fs.statSync(path.join(launches, expiredName(id))).mode & 0o777).toBe(0o600);
        }
    });
});
