/* eslint-disable @typescript-eslint/naming-convention */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import * as fs from 'fs';
import * as os from 'os';
import * as path from 'path';

vi.mock('vscode', async () => (await import('./helpers/fakeVscode')).fakeVscode);

import { changeSetting, fake, resetFake } from './helpers/fakeVscode';
import { Paths } from '../../core/paths';
import { AgentCard } from '../../core/agents/card';
import { launcherPath, wrapperManifestPath, WRAPPER_SETTING } from '../../core/agents/wrapperSetting';
import { AgentCardView } from '../../core/chats/view';
import { registerAgentChats } from '../../vscode/agents/agentChats';

/**
 * The real `WrapperSetting` and `AgentCard`, wired by `registerAgentChats`, on
 * a real temporary folder; only the VS Code API is a stand-in. The readiness
 * the card draws must follow the setting without a reload (code review F1).
 */

const FOREIGN = '/opt/other/wrapper';
const FOREIGN_REASON = 'В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента';

let dir: string;
let data: string;
let ws: string;
let context: { subscriptions: Array<{ dispose(): unknown }> };

beforeEach(() => {
    resetFake();
    dir = fs.mkdtempSync(path.join(os.tmpdir(), 'duet-agent-chats-'));
    data = path.join(dir, 'DuetData');
    ws = path.join(dir, 'DuetDev');
    // What Host installs
    fs.mkdirSync(path.dirname(launcherPath(data, process.platform)), { recursive: true });
    fs.writeFileSync(launcherPath(data, process.platform), '#!/bin/sh\n');
    fs.writeFileSync(wrapperManifestPath(data), JSON.stringify({ protocol: 1, hostVersion: '0.1.40', release: '0123456789abcdef' }));
    // A workspace with one agent
    fs.mkdirSync(path.join(ws, '.claude', 'agents'), { recursive: true });
    fs.writeFileSync(path.join(ws, 'context.json'), JSON.stringify({ version: 1 }));
    fs.writeFileSync(path.join(ws, 'INDEX.md'), '---\nname: DuetDev\n---\n');
    fs.writeFileSync(path.join(ws, '.claude', 'agents', 'socrates.md'), '---\nname: Socrates\ndescription: Asks questions\n---\n\nYou ask.\n');
    fake.extensions = ['anthropic.claude-code'];
    fake.folders = [ws];
    fake.config[WRAPPER_SETTING] = FOREIGN;
    context = { subscriptions: [] };
});

afterEach(() => {
    context.subscriptions.forEach(d => d.dispose());
    fs.rmSync(dir, { recursive: true, force: true });
});

/** A chooser page showing the card. */
function page(card: AgentCard) {
    const views: AgentCardView[] = [];
    const unsubscribe = card.subscribe({ update: view => { views.push(view); }, visible: () => true });
    return { views, unsubscribe, last: () => views[views.length - 1] };
}

const start = () => registerAgentChats(context as never, new Paths(data));

describe('the readiness of the agent card follows the setting (WrapperSetting + AgentCard)', () => {
    it('another program, then the person fixes the setting: the tiles appear without a reload; set back, they hide with the current reason', async () => {
        const card = start();
        const shown = page(card);
        await vi.waitFor(() => expect(shown.last()).toMatchObject({ loading: false, empty: { text: FOREIGN_REASON, warning: true }, tiles: [] }));

        changeSetting(WRAPPER_SETTING, launcherPath(data, process.platform));
        await vi.waitFor(() => expect(shown.last()).toMatchObject({ empty: null, tiles: [{ name: 'Socrates' }] }));

        changeSetting(WRAPPER_SETTING, FOREIGN);
        await vi.waitFor(() => expect(shown.last()).toMatchObject({ empty: { text: FOREIGN_REASON, warning: true }, tiles: [] }));
        shown.unsubscribe();
    });

    it('the person empties the setting: the procedure writes the launcher, and the tiles appear', async () => {
        const card = start();
        const shown = page(card);
        await vi.waitFor(() => expect(shown.last()?.empty?.text).toBe(FOREIGN_REASON));
        changeSetting(WRAPPER_SETTING, '');
        await vi.waitFor(() => expect(shown.last()).toMatchObject({ empty: null, tiles: [{ name: 'Socrates' }] }));
        expect(fake.config[WRAPPER_SETTING]).toBe(launcherPath(data, process.platform));
        shown.unsubscribe();
    });

    it('a setting changed with no event: drawing keeps the last readiness, «Обновить» checks it again', async () => {
        const card = start();
        const shown = page(card);
        await vi.waitFor(() => expect(shown.last()?.empty?.text).toBe(FOREIGN_REASON));
        fake.config[WRAPPER_SETTING] = launcherPath(data, process.platform);
        await card.refresh();
        expect(shown.last()).toMatchObject({ empty: { text: FOREIGN_REASON }, tiles: [] });
        await card.refresh(true);
        expect(shown.last()).toMatchObject({ empty: null, tiles: [{ name: 'Socrates' }] });
        shown.unsubscribe();
    });

    it('a change of another setting runs nothing', async () => {
        const card = start();
        const shown = page(card);
        await vi.waitFor(() => expect(shown.last()?.empty?.text).toBe(FOREIGN_REASON));
        fake.config[WRAPPER_SETTING] = launcherPath(data, process.platform);
        changeSetting('editor.fontSize', 14);
        await new Promise(resolve => setTimeout(resolve, 250));
        expect(shown.last()).toMatchObject({ empty: { text: FOREIGN_REASON }, tiles: [] });
        shown.unsubscribe();
    });
});
