/* eslint-disable @typescript-eslint/naming-convention -- test filesystem paths */
import * as fs from 'fs';
import * as path from 'path';
import { describe, expect, it } from 'vitest';
import { TicketReader, parseTicketFrontmatter } from '../../core/intents/tickets';
import { additionalWorkspaces } from '../../core/workspaces';
import { WorkspaceEntity } from '../../core/api-client';
import { createMemFs } from './helpers/memFs';

interface Case {
    case: string;
    child: string;
    own?: string[] | null;
    effective: string[] | null;
    source: string | null;
    error?: string;
}

const cases: Case[] = JSON.parse(fs.readFileSync(path.join(__dirname, '../../../../../tests/shared/ticket-workspaces.json'), 'utf8'));
const registry = ['O', 'A', 'B'].map(name => ({
    id: name, name, absolute_path: '/' + name, parent_id: name === 'O' ? null : 'O',
    ticket_code: name === 'O' ? 'ABC' : 'inherit'
} as WorkspaceEntity));
const index = (fields: string) => '\ufeff---  \r\n' + fields.replace(/\n/g, '\r\n') + '\r\n--- \r\n';

describe('shared ticket files and inheritance', () => {
    it.each(cases)('$case', async sample => {
        const mem = createMemFs({
            '/O/work/ABC001/INDEX.md': index(sample.child),
            '/O/work/ABCX01/INDEX.md': index('additional-workspaces: ["@A", "@B"]'),
            '/O/archive/a/b/c/ABCX02/INDEX.md': index('additional-workspaces: ["@B", "@A"]'),
            '/O/backlog/a/ABCX03/INDEX.md': index('parent: ABC001'),
            '/O/work/ABCX04/INDEX.md': index('additional-workspaces: []'),
            '/O/archive/ABCX04/INDEX.md': index('additional-workspaces: []'),
            '/O/work/ABCX06/INDEX.md': index('parent: ABCX01\nadditional-workspaces: null')
        }, ['/O/work/ABCX05']);
        const own = parseTicketFrontmatter(index(sample.child));
        if ('own' in sample) {
            expect(own.additionalWorkspaces).toEqual(sample.own);
        } else {
            expect(own.additionalWorkspacesError).toBeTruthy();
        }
        const result = await new TicketReader(mem.fs).additionalWorkspaces('/O', '/O/work/ABC001');
        expect(result.addresses).toEqual(sample.effective);
        expect(result.source).toBe(sample.source);
        const { found, unknown } = additionalWorkspaces(registry, result.addresses ?? []);
        expect([...found.map(w => '@' + w.name), ...unknown].sort()).toEqual([...sample.effective ?? []].sort());
        expect(unknown).toEqual((sample.effective ?? []).filter(a => a === '@Missing'));
        if (sample.error && sample.effective === null) {
            // The window's messages are in Russian, the server's answers in English
            expect(result.error).toContain(sample.error === 'cycle' ? 'цикл' : sample.error);
        }
    });

    it('does not cap inheritance at the depth used for icons', async () => {
        const files: Record<string, string> = {};
        for (let i = 1; i < 22; ++i) {
            const number = (n: number) => 'ABC' + String(n).padStart(3, '0');
            files['/O/work/' + number(i) + '/INDEX.md'] = index(i === 21 ? 'additional-workspaces: ["@B"]' : 'parent: ' + number(i + 1));
        }
        const reader = new TicketReader(createMemFs(files).fs);
        expect(await reader.additionalWorkspaces('/O', '/O/work/ABC001')).toEqual({ addresses: ['@B'], source: 'ABC021' });
    });

    it('never treats a failed shelf read as a missing parent', async () => {
        const mem = createMemFs({ '/O/work/ABC001/INDEX.md': index('parent: ABCX01') });
        mem.fs.readdir = async () => { throw new Error('denied'); };
        const result = await new TicketReader(mem.fs).additionalWorkspaces('/O', '/O/work/ABC001');
        expect(result.error).toContain('denied');
    });
});
