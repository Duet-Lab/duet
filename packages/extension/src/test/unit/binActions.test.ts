/* eslint-disable @typescript-eslint/naming-convention */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import * as vscode from 'vscode';
import { WorkspaceEntity } from '../../core/api-client';
import { Paths } from '../../core/paths';
import { WORKSPACE_CURATION, Shelf, TicketReader } from '../../core/intents/tickets';
import { TicketService } from '../../core/intents/ticketService';
import { TicketBoard } from '../../core/intents/board';
import { binTickets } from '../../core/intents/binTree';
import { BinProvider } from '../../vscode/providers/BinProvider';
import { BinActions } from '../../vscode/commands/intents';
import { TicketOpener } from '../../vscode/commands/openTicket';
import { prepareWorkspaceRepos } from '../../vscode/commands/workspaceRepos';
import { MemFs, createMemFs, workspaceFiles } from './helpers/memFs';

vi.mock('vscode', () => ({
    workspace: {
        workspaceFolders: [{ uri: { fsPath: '/drive/Home' } }],
        onDidChangeWorkspaceFolders: () => ({ dispose: () => undefined })
    },
    window: {
        showWarningMessage: vi.fn(), showErrorMessage: vi.fn(),
        showInputBox: vi.fn(async () => 'New Ticket')
    },
    commands: { executeCommand: vi.fn() },
    Uri: { file: (fsPath: string) => ({ fsPath }) },
    EventEmitter: class {
        event = () => ({ dispose: () => undefined });
        fire = () => undefined;
        dispose = () => undefined;
    }
}));
vi.mock('../../vscode/commands/workspaceRepos', () => ({
    prepareWorkspaceRepos: vi.fn(async () => true), isSafeRepoName: () => true
}));

const H = '/drive/Home';
const F = '/drive/Foreign';
const C = `${F}/backlog/OTHA01_Curator`;
const workspace = (id: string, name: string, absolute_path: string, ticket_code: string | null = null): WorkspaceEntity => ({
    id, name, absolute_path, path: name, type: 'workspace', icon: null, parent_id: null, meta: false, git_repos: null, ticket_code
});
const curator = '---\nticket-type: routine\nroutine-type: workspace-curation\n---\n';
const deskCurator = '---\nticket-type: routine\nroutine-type: workspace-curation\nadditional-workspaces:\n  - "@Desk"\n---\n';

/**
 * Stands in for the Duet server: makes and moves ticket folders in the same
 * in-memory disk the views read, the way `POST /tickets/{action}` does on the
 * real one. The rules of numbers and names are the server's and are tested there.
 */
function fakeTicketService(mem: MemFs, owners: Record<string, string>): TicketService {
    const find = async (ticketNumber: string) => {
        const reader = new TicketReader(mem.fs);
        const ownerPath = owners[ticketNumber.slice(0, 3)];
        return { ownerPath, place: (await reader.locate(ownerPath, ticketNumber))[0] };
    };
    // The server finds the code of a workspace by its name; here a workspace keeps its own tickets
    const codes: Record<string, string> = { Home: 'HOM', Foreign: 'OTH' };
    return {
        create: async (workspace, name) => {
            const code = codes[workspace];
            const ownerPath = owners[code];
            const taken = (await new TicketReader(mem.fs).readShelves(ownerPath)).map(t => Number(t.number.slice(3)));
            const ticketNumber = `${code}${String(Math.max(0, ...taken.filter(n => !Number.isNaN(n))) + 1).padStart(3, '0')}`;
            const slug = name.split(/\s+/).filter(Boolean).join('');
            const folder = slug ? `${ticketNumber}_${slug}` : ticketNumber;
            await mem.fs.mkdir(`${ownerPath}/work/${folder}`, { recursive: true });
            await mem.fs.writeFile(`${ownerPath}/work/${folder}/INDEX.md`, '---\nticket-type: project\n---\n', 'utf8');
            return { number: ticketNumber, shelf: 'work', folder, path: `${ownerPath}/work/${folder}` };
        },
        move: async (ticketNumber, to: Shelf) => {
            const { ownerPath, place } = await find(ticketNumber);
            const target = `${ownerPath}/${to}/${place.folder}`;
            await mem.fs.mkdir(`${ownerPath}/${to}`, { recursive: true });
            await mem.fs.rename(place.path, target);
            return target;
        }
    };
}

function setup() {
    const mem = createMemFs({
        ...workspaceFiles(H, { name: 'Home', ticketCode: 'HOM' }),
        [`${H}/work/HOM001_Own/INDEX.md`]: '',
        ...workspaceFiles(F, { name: 'Foreign', ticketCode: 'OTH' }),
        [`${F}/work/OTH001_First/INDEX.md`]: '',
        [`${F}/work/OTH002_Second/INDEX.md`]: '',
        [`${C}/INDEX.md`]: curator
    });
    const tickets = new TicketReader(mem.fs);
    const runtime = {
        tickets,
        refresh: vi.fn(async () => undefined), getActive: vi.fn(() => [] as { ticket: string; workspaceFile: string }[]),
        isOpen: () => false, onDidChange: () => ({ dispose: () => undefined }),
        occupiedColors: () => [], reserve: vi.fn(async () => undefined), hasFileOpen: () => false, own: null
    };
    const board = new TicketBoard(tickets, mem.fs);
    const bin = new BinProvider([workspace('1', 'Home', H, 'HOM'), workspace('2', 'Foreign', F, 'OTH')], runtime as never, board);
    const service = fakeTicketService(mem, { HOM: H, OTH: F });
    const actions = new BinActions(new Paths('/data'), runtime as never, bin, board, service, mem.fs);
    return { mem, tickets, runtime, board, bin, actions, service };
}

beforeEach(() => { vi.clearAllMocks(); });

describe('DUE019: explicit ownership of bin actions and shared ticket opening', () => {
    it('a queued move keeps the shown workspace even if preview changes before execution', async () => {
        const { bin, board, actions, mem } = setup();
        bin.showWorkspace(2); await board.reload();
        const row = binTickets(board.getTree()).find(n => n.ticket.number === 'OTH001')!;
        const moving = actions.toBacklog(row);
        await bin.goHome();
        await moving;
        expect(mem.dirs.has(`${F}/backlog/OTH001_First`)).toBe(true);
        expect(mem.dirs.has(`${H}/backlog/OTH001_First`)).toBe(false);
        // Invoking an old row after switching is ignored, not resolved in Home.
        await actions.toBacklog(row);
        expect(board.getWorkspacePath()).toBe(H);
        bin.dispose(); board.dispose();
    });

    it('reorder writes only the shown workspace; a stale queued drop writes nothing', async () => {
        const { bin, board, actions, mem } = setup();
        bin.showWorkspace(2); await board.reload();
        let rows = binTickets(board.getTree());
        await actions.drop(rows.find(n => n.ticket.number === 'OTH002')!.key, rows.find(n => n.ticket.number === 'OTH001')!.key);
        expect(mem.files.has(`${F}/.vscode/duet-intents.json`)).toBe(true);
        expect(mem.files.has(`${H}/.vscode/duet-intents.json`)).toBe(false);
        rows = binTickets(board.getTree());
        const before = mem.calls.writeFile;
        const dropping = actions.drop(rows[0].key, rows[1].key);
        await bin.goHome();
        await dropping;
        expect(mem.calls.writeFile).toBe(before);
        bin.dispose(); board.dispose();
    });

    it('new ticket belongs to the window, not the preview, and opens through the same service', async () => {
        const { bin, board, actions, mem, runtime } = setup();
        bin.showWorkspace(2); await board.reload();
        await actions.create();
        expect(mem.dirs.has(`${H}/work/HOM002_NewTicket`)).toBe(true);
        expect(mem.dirs.has(`${F}/work/OTH003_NewTicket`)).toBe(false);
        expect(runtime.reserve).toHaveBeenCalledWith(expect.objectContaining({ workspace: 'Home', ticket: 'HOM002' }));
        expect(vscode.commands.executeCommand).toHaveBeenCalledWith('vscode.openFolder', expect.objectContaining({ fsPath: '/data/workspaces/Home/HOM002_NewTicket.code-workspace' }), { forceNewWindow: true });
        expect(bin.shownWorkspace()?.name).toBe('Foreign');
        bin.dispose(); board.dispose();
    });

    it('curator from backlog is opened as a normal ticket with the correct workspace and moved into work', async () => {
        const { bin, board, tickets, runtime, mem, service } = setup();
        const row = await tickets.findRoutine(F, WORKSPACE_CURATION);
        const changed = vi.fn(async () => undefined);
        const opener = new TicketOpener(new Paths('/data'), runtime as never, service, changed, mem.fs);
        expect(await opener.open(row!, workspace('2', 'Foreign', F, 'OTH'), false, true)).toBe(true);
        expect(mem.dirs.has(`${F}/work/OTHA01_Curator`)).toBe(true);
        expect(mem.dirs.has(C)).toBe(false);
        expect(changed).toHaveBeenCalled();
        expect(runtime.reserve).toHaveBeenCalledWith(expect.objectContaining({ subject: 'intent', workspacePath: F, ticket: 'OTHA01' }));
        expect(vscode.commands.executeCommand).toHaveBeenCalledWith('vscode.openFolder', expect.objectContaining({ fsPath: '/data/workspaces/Foreign/OTHA01_Curator.code-workspace' }), { forceNewWindow: false });
        bin.dispose(); board.dispose();
    });

    it('existing curator window is focused without rewriting its workspace or moving its folder', async () => {
        const { bin, board, tickets, runtime, mem, service } = setup();
        runtime.getActive.mockReturnValue([{ ticket: 'OTHA01', workspaceFile: '/existing.code-workspace' }]);
        const row = await tickets.findRoutine(F, WORKSPACE_CURATION);
        const before = mem.calls.atomicWriteFile;
        await new TicketOpener(new Paths('/data'), runtime as never, service, undefined, mem.fs)
            .open(row!, workspace('2', 'Foreign', F, 'OTH'), false, true);
        expect(mem.calls.atomicWriteFile).toBe(before);
        expect(mem.dirs.has(C)).toBe(true);
        expect(vscode.commands.executeCommand).toHaveBeenCalledWith('vscode.openFolder', expect.objectContaining({ fsPath: '/existing.code-workspace' }), { forceNewWindow: true });
        bin.dispose(); board.dispose();
    });

    it('changed criterion is revalidated before moving or opening the selected curator', async () => {
        const { bin, board, tickets, runtime, mem, service } = setup();
        const row = await tickets.findRoutine(F, WORKSPACE_CURATION);
        await mem.fs.writeFile(`${C}/INDEX.md`, '', 'utf8');
        await expect(new TicketOpener(new Paths('/data'), runtime as never, service, undefined, mem.fs)
            .open(row!, workspace('2', 'Foreign', F, 'OTH'), true, true)).rejects.toThrow('изменился');
        expect(mem.dirs.has(C)).toBe(true);
        expect(vscode.commands.executeCommand).not.toHaveBeenCalled();
        bin.dispose(); board.dispose();
    });

    it('DUE102: a Curator that gains an additional workspace after the choice is neither moved nor focused', async () => {
        const { bin, board, tickets, runtime, mem, service } = setup();
        runtime.getActive.mockReturnValue([{ ticket: 'OTHA01', workspaceFile: '/existing.code-workspace' }]);
        const row = await tickets.findRoutine(F, WORKSPACE_CURATION);
        await mem.fs.writeFile(`${C}/INDEX.md`, deskCurator, 'utf8');
        await expect(new TicketOpener(new Paths('/data'), runtime as never, service, undefined, mem.fs)
            .open(row!, workspace('2', 'Foreign', F, 'OTH'), true, true)).rejects.toThrow('изменился');
        expect(mem.dirs.has(C)).toBe(true);
        expect(vscode.commands.executeCommand).not.toHaveBeenCalled();
        bin.dispose(); board.dispose();
    });

    it('DUE102: a Curator that gains an additional workspace while the window is prepared is not opened', async () => {
        const { bin, board, tickets, runtime, mem, service } = setup();
        const row = await tickets.findRoutine(F, WORKSPACE_CURATION);
        vi.mocked(prepareWorkspaceRepos).mockImplementationOnce(async () => {
            await mem.fs.writeFile(`${F}/work/OTHA01_Curator/INDEX.md`, deskCurator, 'utf8');
            return true;
        });
        const before = mem.calls.atomicWriteFile;
        await expect(new TicketOpener(new Paths('/data'), runtime as never, service, undefined, mem.fs)
            .open(row!, workspace('2', 'Foreign', F, 'OTH'), true, true)).rejects.toThrow('изменился');
        expect(prepareWorkspaceRepos).toHaveBeenCalled();
        expect(mem.calls.atomicWriteFile).toBe(before);
        expect(runtime.reserve).not.toHaveBeenCalled();
        expect(vscode.commands.executeCommand).not.toHaveBeenCalled();
        bin.dispose(); board.dispose();
    });

    it('a refusal of the server is shown and nothing is opened', async () => {
        const { bin, board, actions, service } = setup();
        service.create = async () => { throw new Error('no project numbers left for code HOM'); };
        await actions.create();
        expect(vscode.window.showErrorMessage).toHaveBeenCalledWith('Duet: no project numbers left for code HOM');
        expect(vscode.commands.executeCommand).not.toHaveBeenCalled();
        bin.dispose(); board.dispose();
    });

    it('a refused name is offered again in the box, and forgotten once a ticket is made', async () => {
        const { bin, board, actions, service } = setup();
        const made = service.create;
        service.create = async () => { throw new Error('the name "New Ticket" has 4 words'); };
        await actions.create();
        await actions.create();
        expect(vi.mocked(vscode.window.showInputBox).mock.calls.at(-1)?.[0]).toMatchObject({ value: 'New Ticket' });
        service.create = made;
        await actions.create();
        await actions.create();
        expect(vi.mocked(vscode.window.showInputBox).mock.calls.at(-1)?.[0]?.value).toBeUndefined();
        bin.dispose(); board.dispose();
    });

    it('a refused name is offered once: after Escape the next box is empty', async () => {
        const { bin, board, actions, service } = setup();
        service.create = async () => { throw new Error('the name "New Ticket" has 4 words'); };
        await actions.create();
        vi.mocked(vscode.window.showInputBox).mockResolvedValueOnce(undefined);
        await actions.create();
        expect(vi.mocked(vscode.window.showInputBox).mock.calls.at(-1)?.[0]).toMatchObject({ value: 'New Ticket' });
        await actions.create();
        expect(vi.mocked(vscode.window.showInputBox).mock.calls.at(-1)?.[0]?.value).toBeUndefined();
        bin.dispose(); board.dispose();
    });

    it('the name goes to the server as typed: the folder name is made there', async () => {
        const { bin, board, actions, service } = setup();
        const create = vi.spyOn(service, 'create');
        await actions.create();
        expect(create).toHaveBeenCalledWith('Home', 'New Ticket');
        bin.dispose(); board.dispose();
    });
});
