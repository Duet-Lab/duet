/* eslint-disable @typescript-eslint/naming-convention */
import { describe, it, expect } from 'vitest';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';
import type { Dirent } from 'fs';
import { createMemFs } from './helpers/memFs';
import { FileSystem, nodeFs } from '../../core/fs';
import {
    agentOf, firstGrapheme, claudeAgentProblem, kindOf, readAgentFrontmatter, readAgents, sortAgents, Agent, AGENT_FILE_MAX_BYTES,
    AGENT_NAME_MAX
} from '../../core/agents/agents';
import { agentNameProblem, parseRequestLines, requestText } from '../../core/agents/launches';
import { parseWorkspaceFrontmatter, readWorkspaceManifest } from '../../core/intents/tickets';

const ws = '/drive/DuetDev';
const agentsDir = path.join(ws, '.claude', 'agents');
const file = (name: string) => path.join(agentsDir, name);
const agentText = (front: string[], body = 'You are a careful reviewer.\n') => ['---', ...front, '---', '', body].join('\n');

/** What the real Claude Code loaded for each case (`_comment` of the file says how it was produced). */
interface LoadingCase {
    label: string;
    /** The text of the case's file. */
    file: string;
    loaded: boolean;
    name: string | null;
    description: string | null;
    /** The file's path in the project: `.claude/agents/…`. */
    path: string;
    cause: string;
    /** Files of the same run, by their path below `.claude/agents/`. */
    otherFiles?: Record<string, string>;
}

const fixture: { cases: LoadingCase[] } = JSON.parse(fs.readFileSync(path.join(__dirname, 'fixtures', 'claude-agent-loading.json'), 'utf8'));

/**
 * The cases Claude Code loads and the view does not show, on purpose, each
 * with the start of its skip reason. Two rules make them, and nothing else may:
 * the request line carries a name only when it reads back the same, and no
 * row is shown for a name that two files share.
 */
const NOT_SHOWN_ON_PURPOSE: Record<string, string> = {
    'double-quoted name with \\t escape': 'the name "rev\\tiewer" cannot be passed to the wrapper: the name contains a control character',
    'double-quoted name with spaces inside the quotes': 'the name "  reviewer  " cannot be passed to the wrapper: the name starts or ends with whitespace',
    'quoted name that is a single space': 'the name " " cannot be passed to the wrapper: the name is empty',
    'name block |': 'the name "reviewer\\n" cannot be passed to the wrapper: the name is not one line',
    'name block >': 'the name "reviewer\\n" cannot be passed to the wrapper: the name is not one line',
    'name with no-break space at the end': 'the name "reviewer\u00a0" cannot be passed to the wrapper: the name starts or ends with whitespace',
    'duplicate name, contents order 1: b.md': 'the name reviewer is also the name of a.md',
    'duplicate name, contents swapped: b.md': 'the name reviewer is also the name of a.md',
    'duplicate name, upper-case B.md vs a.md: a.md': 'the name reviewer is also the name of B.md',
    'duplicate name, sub/a.md vs b.md: sub/a.md': 'the name reviewer is also the name of b.md'
};

describe('the view shows what Claude Code loads (fixtures/claude-agent-loading.json)', () => {
    it('the fixture has its cases, and every case not shown on purpose is one of them and is loaded by Claude Code', () => {
        expect(fixture.cases.length).toBeGreaterThan(100);
        const labels = new Map(fixture.cases.map(c => [c.label, c]));
        expect(labels.size).toBe(fixture.cases.length);
        for (const label of Object.keys(NOT_SHOWN_ON_PURPOSE)) {
            expect(labels.get(label)?.loaded, label).toBe(true);
        }
    });

    for (const c of fixture.cases) {
        const expected = NOT_SHOWN_ON_PURPOSE[c.label] !== undefined ? 'not shown on purpose' : c.loaded ? `shown as ${JSON.stringify(c.name)}` : 'not shown';
        it(`${c.label}: ${expected}`, async () => {
            const below = (rel: string) => path.join(agentsDir, ...rel.split('/'));
            const own = path.join(ws, ...c.path.split('/'));
            const mem = createMemFs({
                [own]: c.file,
                ...Object.fromEntries(Object.entries(c.otherFiles ?? {}).map(([rel, text]) => [below(rel), text]))
            });
            const read = await readAgents(mem.fs, ws);
            const row = read.agents.find(agent => agent.file === own);
            const onPurpose = NOT_SHOWN_ON_PURPOSE[c.label];
            if (onPurpose !== undefined) {
                expect(row).toBeUndefined();
                expect(read.skipped.find(skip => skip.file === own)?.reason).toEqual(expect.stringContaining(onPurpose));
            } else if (c.loaded) {
                expect(row && { name: row.name, description: row.description }).toEqual({ name: c.name, description: c.description });
                // The request line carries the name unchanged
                expect(parseRequestLines(requestText({ agent: row!.name, createdUtcMs: 0, workspace: 'DuetDev' })).get('agent')).toBe(c.name);
            } else {
                expect(row).toBeUndefined();
            }
        });
    }
});

describe('agents of a workspace (DUE069)', () => {
    it('a valid file is a row: name, description, no icon, no initialPrompt', async () => {
        const mem = createMemFs({ [file('socrates.md')]: agentText(['name: Socrates', 'description: Asks questions', 'model: opus']) });
        const read = await readAgents(mem.fs, ws);
        expect(read.skipped).toEqual([]);
        expect(read.agents).toEqual([{ file: file('socrates.md'), name: 'Socrates', description: 'Asks questions', icon: '', hasInitialPrompt: false }]);
    });

    it('icon is kept; initialPrompt counts when it is text that is not blank', () => {
        const agent = agentOf('/a.md', agentText(['name: Socrates', 'icon: 🦉', 'description: Asks', 'initialPrompt: Hello']));
        expect(agent).toMatchObject({ icon: '🦉', hasInitialPrompt: true });
        expect(agentOf('/b.md', agentText(['name: B', 'icon: "#️⃣"', 'description: d', 'initialPrompt: "  "']))).toMatchObject({ icon: '#️⃣', hasInitialPrompt: false });
        expect(agentOf('/c.md', agentText(['name: C', 'icon: 5', 'description: d', 'initialPrompt: 5']))).toMatchObject({ icon: '', hasInitialPrompt: false });
    });

    it('an agent Duet retired is not shown, whatever the field holds', () => {
        for (const value of ['2026-11-30', '"2026-11-30"', 'soon', '']) {
            expect(agentOf('/r.md', agentText(['name: R', 'description: d', `duet-retired: ${value}`]))).toEqual(
                { file: '/r.md', reason: 'Duet retired it: duet-retired is in its frontmatter' });
        }
    });

    it('an agent Duet generated into the project folder is not shown; the banner elsewhere in the body does not count', () => {
        const banner = '<!-- AUTO-GENERATED by Duet from @Lab/instructions/core/agents/Midas.md — edit the source, not this file -->';
        const reason = { file: '/g.md', reason: 'Duet generated it from an instruction bundle: agents of Duet are chosen in BB' };
        expect(agentOf('/g.md', ['---', 'name: "Midas"', 'description: "d"', '---', banner, '', '# Duet Core', ''].join('\n'))).toEqual(reason);
        expect(agentOf('/g.md', ['---\r', 'name: Midas\r', 'description: d\r', '---\r', banner, ''].join('\n'))).toEqual(reason);
        expect(agentOf('/h.md', agentText(['name: Hand', 'description: d'], `Quote it: ${banner}\n`))).toMatchObject({ name: 'Hand' });
        expect(agentOf('/h.md', agentText(['name: Hand', 'description: d'], `${banner}\n`))).toMatchObject({ name: 'Hand' });
    });

    it('an icon of more than one character keeps its first one, an emoji of several code points whole', () => {
        const icon = (value: string) => (agentOf('/i.md', agentText(['name: I', `icon: ${value}`, 'description: d'])) as Agent).icon;
        expect(icon('robot-helper')).toBe('r');
        expect(icon('":owl:"')).toBe(':');
        expect(icon('"🦉 Owl"')).toBe('🦉');
        expect(icon('"  🦉"')).toBe('🦉');
        expect(icon('👩‍💻')).toBe('👩‍💻');
        expect(icon('🇧🇾🇺🇸')).toBe('🇧🇾');
        expect(icon('"#️⃣x"')).toBe('#️⃣');
        expect(icon('"👍🏽ok"')).toBe('👍🏽');
        expect((agentOf('/m.md', agentText(['name: M', 'icon: |', '  🦉 Owl', '  second line', 'description: d'])) as Agent).icon).toBe('🦉');
        expect(firstGrapheme('')).toBe('');
    });

    it('a file Claude Code does not load is skipped, with the reason', async () => {
        const mem = createMemFs({
            [file('noname.md')]: agentText(['description: Asks']),
            [file('nodesc.md')]: agentText(['name: Plato']),
            [file('number.md')]: agentText(['name: 42', 'description: Asks']),
            [file('nofront.md')]: '# Just a prompt\n',
            [file('broken.md')]: agentText(['name: Plato', 'description: Asks', '  nested: more'])
        });
        const read = await readAgents(mem.fs, ws);
        expect(read.agents).toEqual([]);
        expect(read.skipped).toEqual([
            { file: file('broken.md'), reason: expect.stringMatching(/^Claude Code does not load it: the frontmatter is not YAML: /) },
            { file: file('nodesc.md'), reason: 'Claude Code does not load it: no description in the frontmatter' },
            { file: file('nofront.md'), reason: 'Claude Code does not load it: no frontmatter: the file does not start with --- followed later by another ---' },
            { file: file('noname.md'), reason: 'Claude Code does not load it: no name in the frontmatter' },
            { file: file('number.md'), reason: 'Claude Code does not load it: the name is a number, not text' }
        ]);
    });

    it('the frontmatter is the text up to the first --- that follows, as Claude Code reads it, BOM and CRLF too', () => {
        expect(readAgentFrontmatter('\uFEFF---\r\nname: A\r\n---\r\nbody')).toEqual({ kind: 'fields', fields: { name: 'A' } });
        expect(readAgentFrontmatter('---\nname: a---b\n---\n')).toEqual({ kind: 'fields', fields: { name: 'a' } });
        expect(readAgentFrontmatter('---\n- a\n- b\n---\n')).toEqual({ kind: 'fields', fields: {} });
        expect(readAgentFrontmatter('---\nname: open\n')).toMatchObject({ kind: 'none' });
        expect(readAgentFrontmatter('\n---\nname: A\n---\n')).toMatchObject({ kind: 'none' });
    });

    it("Claude Code's second pass: a line that breaks YAML makes every value with a YAML indicator plain text", () => {
        expect(readAgentFrontmatter('---\nname: reviewer # c\ndescription: Reviews code\n---\n')).toEqual({ kind: 'fields', fields: { name: 'reviewer', description: 'Reviews code' } });
        expect(readAgentFrontmatter('---\nname: reviewer # c\ndescription: Use when: reviewing\n---\n')).toEqual(
            { kind: 'fields', fields: { name: 'reviewer # c', description: 'Use when: reviewing' } });
        expect(readAgentFrontmatter('---\nname: x\ndescription: Paths: C:\\temp "a"\n---\n')).toEqual(
            { kind: 'fields', fields: { name: 'x', description: 'Paths: C:\\temp "a"' } });
        // A [list] is left as it is; leading tabs become spaces
        expect(readAgentFrontmatter('---\nname: x\ndescription: Use when: y\ntools: [Read, Grep]\nmeta:\n\tk: v\n---\n')).toEqual(
            { kind: 'fields', fields: { name: 'x', description: 'Use when: y', tools: ['Read', 'Grep'], meta: { k: 'v' } } });
    });

    // Probed on the real Claude Code 2.1.332 the way the fixture was made: one isolated `initialize` per case (DUE069)
    it('probed: merge keys, a blank description, the hooks Claude Code keeps or drops', () => {
        const nameOf = (front: string[]) => {
            const read = agentOf('/a.md', agentText(front));
            return 'reason' in read ? null : read.name;
        };
        expect(nameOf(['base: &b', '  name: merged', 'name: reviewer', '<<: *b', 'description: Reviews code'])).toBe('reviewer');
        expect(nameOf(['<<: {name: merged}', 'description: Reviews code'])).toBe('merged');
        expect(agentOf('/a.md', agentText(['name: reviewer', 'description: " "']))).toMatchObject({ description: ' ' });
        expect(nameOf(['name: reviewer', 'description: d', 'hooks:', '  NotAnEvent:', '    - matcher: x'])).toBe('reviewer');
        expect(nameOf(['name: reviewer', 'description: d', 'hooks:', '  PostToolUse: 5'])).toBe('reviewer');
        expect(nameOf(['name: reviewer', 'description: d', 'hooks:', '  PostToolUse:', '    - 5'])).toBe('reviewer');
        expect(agentOf('/a.md', agentText(['name: reviewer', 'description: d', 'hooks: []']))).toEqual(
            { file: '/a.md', reason: 'Claude Code does not load it: hooks is a list, not a map of hook events' });
        expect(agentOf('/a.md', agentText(['name: reviewer', 'description: d', 'PermissionRequest: x']))).toEqual(
            { file: '/a.md', reason: 'Claude Code does not load it: PermissionRequest is declared at the top level of the frontmatter, outside hooks' });
    });

    it("Claude Code's name rules: -, more than 256 characters, a colon after NFKC", () => {
        const reason = (name: string) => {
            const read = agentOf('/a.md', agentText([`name: ${name}`, 'description: Asks']));
            return 'reason' in read ? read.reason : read.name;
        };
        expect(reason('-x')).toBe('Claude Code does not load it: the name starts with -');
        expect(reason('"Ratio: 1"')).toBe('Claude Code does not load it: the name has a colon, reserved for plugin agents');
        expect(reason('x'.repeat(AGENT_NAME_MAX))).toBe('x'.repeat(AGENT_NAME_MAX));
        expect(reason('x'.repeat(AGENT_NAME_MAX + 1))).toBe('Claude Code does not load it: the name is longer than 256 characters');
        expect(reason('[a]')).toBe('Claude Code does not load it: the name is a list, not text');
    });

    it('the request line carries a name only when it reads back the same', () => {
        expect(agentNameProblem('Socrates')).toBeNull();
        expect(agentNameProblem(' Socrates')).toEqual(expect.stringContaining('whitespace'));
        expect(agentNameProblem('Socrates﻿')).toEqual(expect.stringContaining('whitespace'));
        expect(agentOf('/a.md', agentText(['name: "Soc\\arates"', 'description: Asks']))).toEqual(
            { file: '/a.md', reason: 'the name "Soc\\u0007rates" cannot be passed to the wrapper: the name contains a control character' });
    });

    it('rows are sorted by name, case-insensitively', async () => {
        const mem = createMemFs({
            [file('1.md')]: agentText(['name: beta', 'description: b']),
            [file('2.md')]: agentText(['name: Alpha', 'description: a']),
            [file('3.md')]: agentText(['name: Сократ', 'description: c']),
            [file('4.md')]: agentText(['name: Gamma', 'description: g'])
        });
        expect((await readAgents(mem.fs, ws)).agents.map(a => a.name)).toEqual(['Alpha', 'beta', 'Gamma', 'Сократ']);
        const same = sortAgents([
            { file: '/b.md', name: 'X', description: '', icon: '', hasInitialPrompt: false },
            { file: '/a.md', name: 'X', description: '', icon: '', hasInitialPrompt: false }
        ]);
        expect(same.map(a => a.file)).toEqual(['/a.md', '/b.md']);
    });

    it('files with the same name are all skipped, each naming the others by path; a broken one does not count', async () => {
        const mem = createMemFs({
            [file('a.md')]: agentText(['name: Socrates', 'description: one']),
            [file('sub/a.md')]: agentText(['name: Socrates', 'description: two']),
            [file('c.md')]: agentText(['name: Plato', 'description: p']),
            [file('d.md')]: agentText(['name: Plato']),
            [file('e.md')]: agentText(['name: socrates', 'description: lower case is another name'])
        });
        const read = await readAgents(mem.fs, ws);
        expect(read.agents.map(a => a.file)).toEqual([file('c.md'), file('e.md')]);
        expect(read.skipped).toEqual([
            { file: file('a.md'), reason: 'the name Socrates is also the name of sub/a.md: Claude Code loads only one of them, the button cannot choose' },
            { file: file('d.md'), reason: 'Claude Code does not load it: no description in the frontmatter' },
            { file: file('sub/a.md'), reason: 'the name Socrates is also the name of a.md: Claude Code loads only one of them, the button cannot choose' }
        ]);
    });

    it('a file is read whole up to 1 MiB; a larger one Claude Code skips (probed)', async () => {
        const mem = createMemFs({
            [file('long.md')]: agentText(['name: Long', `description: ${'x'.repeat(70_000)}`], 'y'.repeat(AGENT_FILE_MAX_BYTES - 80_000)),
            [file('huge.md')]: agentText(['name: Huge', 'description: d'], 'z'.repeat(AGENT_FILE_MAX_BYTES))
        });
        const read = await readAgents(mem.fs, ws);
        expect(read.agents.map(a => a.name)).toEqual(['Long']);
        expect(read.skipped).toEqual([{ file: file('huge.md'), reason: `Claude Code does not load it: the file is larger than ${AGENT_FILE_MAX_BYTES} bytes` }]);
    });

    it('subfolders are read; only *.md files are agents, hidden ones too; a folder named x.md is a folder', async () => {
        const mem = createMemFs({
            [file('notes.txt')]: agentText(['name: Txt', 'description: d']),
            [file('upper.MD')]: agentText(['name: Upper', 'description: d']),
            [file('.hidden.md')]: agentText(['name: Hidden', 'description: d']),
            [file('sub/deep/deep.md')]: agentText(['name: Deep', 'description: d']),
            [file('x.md/in.md')]: agentText(['name: InDir', 'description: d'])
        });
        expect((await readAgents(mem.fs, ws)).agents.map(a => a.name)).toEqual(['Deep', 'Hidden', 'InDir']);
    });

    /** A memory disk with symbolic links: `links` maps a link path to its target. */
    const withLinks = (files: Record<string, string>, links: Record<string, string>): FileSystem => {
        const mem = createMemFs(files, [agentsDir]);
        const resolve = (target: string): string => {
            for (const [link, to] of Object.entries(links)) {
                if (target === link || target.startsWith(link + path.sep)) {
                    return resolve(to + target.slice(link.length));
                }
            }
            return target;
        };
        const linkEntry = (name: string) => ({ name, isFile: () => false, isDirectory: () => false, isSymbolicLink: () => true } as unknown as Dirent);
        return {
            ...mem.fs,
            readdir: async (target, options) => {
                const real = resolve(target);
                const entries = mem.dirs.has(real) ? await mem.fs.readdir(real, options) : [];
                const own = Object.keys(links).filter(link => path.dirname(link) === real).map(link => linkEntry(path.basename(link)));
                if (!mem.dirs.has(real) && own.length === 0) {
                    return mem.fs.readdir(real, options);
                }
                return [...entries, ...own];
            },
            stat: async target => mem.fs.stat(resolve(target)),
            realpath: async target => mem.fs.realpath(resolve(target)),
            readFile: async (target, encoding) => mem.fs.readFile(resolve(target), encoding)
        };
    };

    it('symbolic links are followed to files and to folders (probed)', async () => {
        const linked = withLinks(
            { [path.join(ws, 'real', 'r.txt')]: agentText(['name: LinkedFile', 'description: d']), [path.join(ws, 'shared', 's.md')]: agentText(['name: ViaFolder', 'description: d']) },
            { [file('l.md')]: path.join(ws, 'real', 'r.txt'), [file('folder')]: path.join(ws, 'shared'), [file('gone.md')]: path.join(ws, 'nowhere.md') }
        );
        const read = await readAgents(linked, ws);
        expect(read.agents.map(a => a.name)).toEqual(['LinkedFile', 'ViaFolder']);
        expect(read.skipped).toEqual([{ file: file('gone.md'), reason: expect.stringMatching(/^cannot be read: ENOENT/) }]);
    });

    it('a link back up is read once: the agent stays, with no duplicate and no skip', async () => {
        const looped = withLinks({ [file('a.md')]: agentText(['name: A', 'description: d']) }, { [file('loop')]: agentsDir });
        const read = await readAgents(looped, ws);
        expect(read.agents.map(a => [a.name, a.file])).toEqual([['A', file('a.md')]]);
        expect(read.skipped).toEqual([]);
    });

    it('two links to one folder: one agent, under the link that sorts first', async () => {
        const shared = path.join(ws, 'shared');
        // `zeta` is listed first; `alpha` sorts first
        const linked = withLinks({ [path.join(shared, 'a.md')]: agentText(['name: reviewer', 'description: d']) },
            { [file('zeta')]: shared, [file('alpha')]: shared });
        const read = await readAgents(linked, ws);
        expect(read.agents.map(a => [a.name, a.file])).toEqual([['reviewer', file('alpha/a.md')]]);
        expect(read.skipped).toEqual([]);
    });

    it('one file reached by two paths counts once: two links to it, or the file and a link beside it', async () => {
        const real = path.join(ws, 'real', 'r.md');
        const twoLinks = await readAgents(withLinks({ [real]: agentText(['name: reviewer', 'description: d']) },
            { [file('y.md')]: real, [file('x.md')]: real }), ws);
        expect(twoLinks.agents.map(a => a.file)).toEqual([file('x.md')]);
        expect(twoLinks.skipped).toEqual([]);
        const beside = await readAgents(withLinks({ [file('b.md')]: agentText(['name: reviewer', 'description: d']) },
            { [file('a.md')]: file('b.md') }), ws);
        expect(beside.agents.map(a => a.file)).toEqual([file('a.md')]);
        expect(beside.skipped).toEqual([]);
    });

    it('two different files with one name are still both skipped, through links too', async () => {
        const linked = withLinks({
            [path.join(ws, 'one', 'a.md')]: agentText(['name: reviewer', 'description: d']),
            [path.join(ws, 'two', 'a.md')]: agentText(['name: reviewer', 'description: e'])
        }, { [file('one')]: path.join(ws, 'one'), [file('two')]: path.join(ws, 'two') });
        const read = await readAgents(linked, ws);
        expect(read.agents).toEqual([]);
        expect(read.skipped.map(skip => skip.file)).toEqual([file('one/a.md'), file('two/a.md')]);
    });

    it('on a real disk: two symbolic links to one folder and a cycle give one agent (nodeFs.realpath)', async () => {
        const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'duet-agents-'));
        try {
            const agents = path.join(dir, '.claude', 'agents');
            const shared = path.join(dir, 'shared');
            fs.mkdirSync(agents, { recursive: true });
            fs.mkdirSync(shared);
            fs.writeFileSync(path.join(shared, 'a.md'), agentText(['name: reviewer', 'description: d']));
            fs.symlinkSync(shared, path.join(agents, 'one'), 'dir');
            fs.symlinkSync(shared, path.join(agents, 'two'), 'dir');
            fs.symlinkSync(agents, path.join(shared, 'back'), 'dir');
            const read = await readAgents(nodeFs, dir);
            expect(read.agents.map(a => [a.name, a.file])).toEqual([['reviewer', path.join(agents, 'one', 'a.md')]]);
            expect(read.skipped).toEqual([]);
        } finally {
            fs.rmSync(dir, { recursive: true, force: true });
        }
    });

    it('no agents folder — no rows; an unreadable file is skipped with the reason', async () => {
        expect(await readAgents(createMemFs().fs, ws)).toEqual({ agents: [], skipped: [] });
        const mem = createMemFs({ [file('a.md')]: 'x' });
        const read = await readAgents({ ...mem.fs, readFile: async () => { throw new Error('EACCES: permission denied'); } }, ws);
        expect(read.skipped).toEqual([{ file: file('a.md'), reason: 'cannot be read: EACCES: permission denied' }]);
    });
});

describe('YAML the way Claude Code reads it: tags, merge keys, kinds (independent check of agents.ts)', () => {
    const fields = (front: string[]) => {
        const read = readAgentFrontmatter(['---', ...front, '---', ''].join('\n'));
        return read.kind === 'fields' ? read.fields : read;
    };

    it('!!binary and !!timestamp stay the text they are written as', () => {
        expect(fields(['name: !!binary aGVsbG8=', 'description: !!timestamp 2001-12-14'])).toEqual({ name: 'aGVsbG8=', description: '2001-12-14' });
        expect(agentOf('/a.md', agentText(['name: !!binary aGVsbG8=', 'description: d']))).toMatchObject({ name: 'aGVsbG8=' });
    });

    it.each([
        ['<<: hello'],
        ['<<: [hello]'],
        ['<<:'],
        ['<<: [{x: 1}, hello]']
    ])('a merge key whose value is no map (%s) is dropped, and the agent loads', line => {
        expect(fields(['name: reviewer', line, 'description: Reviews code'])).toEqual({ name: 'reviewer', description: 'Reviews code' });
        expect(agentOf('/a.md', agentText(['name: reviewer', line, 'description: Reviews code']))).toMatchObject({ name: 'reviewer' });
    });

    it('valid merges still merge, and an explicit key wins over a merged one', () => {
        expect(fields(['base: &b', '  name: merged', '  model: opus', 'name: reviewer', '<<: *b', 'description: d']))
            .toEqual({ base: { name: 'merged', model: 'opus' }, name: 'reviewer', model: 'opus', description: 'd' });
    });

    it('a quoted << key merges, as in Claude Code', () => {
        expect(fields(['"<<": {name: merged}', 'description: d'])).toEqual({ name: 'merged', description: 'd' });
        expect(fields(["'<<': {name: merged}", 'name: reviewer', 'description: d'])).toEqual({ name: 'reviewer', description: 'd' });
        expect(fields(['meta:', '  "<<": {k: v}', 'name: reviewer', 'description: d'])).toEqual({ meta: { k: 'v' }, name: 'reviewer', description: 'd' });
        expect(fields(['name: reviewer', '"<<": hello', 'description: d'])).toEqual({ name: 'reviewer', description: 'd' });
    });

    it('other YAML errors still go to the second pass and fail as before', () => {
        expect(readAgentFrontmatter('---\nname: a\n  bad: indent\n---\n')).toMatchObject({ kind: 'none' });
    });

    it('kindOf names a map only for a plain object, and other objects by what they are', () => {
        expect(kindOf({})).toBe('a map');
        expect(kindOf(Object.create(null))).toBe('a map');
        expect(kindOf(new Map())).toBe('a map');
        expect(kindOf(new Date(0))).toBe('a date');
        expect(kindOf(new Uint8Array(2))).toBe('binary data');
        expect(kindOf(new Set())).toBe('a set');
        class Custom {}
        expect(kindOf(new Custom())).toBe('an object (Custom)');
        expect(kindOf([1])).toBe('a list');
        expect(kindOf(null)).toBe('empty');
        expect(kindOf(true)).toBe('true or false');
        expect(kindOf(5)).toBe('a number');
        expect(claudeAgentProblem({ name: new Date(0), description: 'd' })).toBe('the name is a date, not text');
        expect(claudeAgentProblem({ name: 'n', description: new Uint8Array(1) })).toBe('the description is binary data, not text');
        expect(claudeAgentProblem({ name: 'n', description: 'd', hooks: new Date(0) })).toBe('hooks is a date, not a map of hook events');
        expect(claudeAgentProblem({ name: 'n', description: 'd', hooks: {} })).toBeNull();
    });
});

describe('the workspace name rule shared with the wrapper (tests/shared/workspace-name-cases.json)', () => {
    const casesFile = path.join(__dirname, '../../../../../tests/shared/workspace-name-cases.json');
    const cases: Array<{ label: string; head: string; name: string | null }> = JSON.parse(fs.readFileSync(casesFile, 'utf8')).cases;

    it('the file has cases', () => {
        expect(cases.length).toBeGreaterThan(10);
    });

    for (const c of cases) {
        it(`${c.label}: parseWorkspaceFrontmatter and readWorkspaceManifest give ${JSON.stringify(c.name)}`, async () => {
            const parsed = parseWorkspaceFrontmatter(c.head).name;
            expect(parsed?.trim() ? parsed.trim() : null).toBe(c.name);
            const mem = createMemFs({ '/w/context.json': JSON.stringify({ version: 1 }), '/w/INDEX.md': c.head });
            expect((await readWorkspaceManifest('/w', mem.fs)).name).toBe(c.name);
        });
    }

    it('a folder is a workspace only when context.json has a numeric version', async () => {
        const head = '---\nname: DuetDev\n---\n';
        for (const [context, name] of [['{"version": 4}', 'DuetDev'], ['{"version": true}', null], ['{"version": "4"}', null], ['[4]', null], ['not json', null]] as const) {
            const mem = createMemFs({ '/w/context.json': context, '/w/INDEX.md': head });
            expect((await readWorkspaceManifest('/w', mem.fs)).name).toBe(name);
        }
        expect((await readWorkspaceManifest('/w', createMemFs({ '/w/INDEX.md': head }).fs)).name).toBeNull();
    });
});
