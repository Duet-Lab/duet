import { describe, it, expect } from 'vitest';
import { ActiveIntent } from '../../core/intents/active';
import { INCOGNITO_COLOR, tabColor, titleBarTabs } from '../../core/titlebar/tabs';
import { MAX_TAB_WIDTH, MIN_TAB_WIDTH, TAB_GAP, layoutTabs, shownIndexes, waterLevel } from '../../core/titlebar/layout';
import {
    DRAG_THRESHOLD_PX, TabsFeed, clampOffset, dropPlace, isDrag, placeInFull, settledOffset, shifts, targetSlot
} from '../../core/titlebar/drag';
import { TitleBarTab, tabTag } from '../../core/titlebar/protocol';

function row(ticket: string, fields: Partial<ActiveIntent> = {}): ActiveIntent {
    return {
        subject: 'intent', ticket, folder: `${ticket}_TitleBarTabs`, name: 'Title Bar Tabs', icon: '🤖',
        workspace: 'DuetLab', workspaceFile: `/w/${ticket}.code-workspace`, color: '#1f6f43', own: false, pending: false,
        ...fields
    };
}

describe('tabs from the rows of «Активная Работа»', () => {
    it('emoji, number and name, no ticket number, no red dot; the own window is active', () => {
        const tabs = titleBarTabs([
            row('DUE069', { name: 'New Claude Chat', own: true }),
            row('GEN001', { name: 'First Pipeline', icon: '⚙️', color: '#1f4f8f' })
        ]);
        expect(tabs).toEqual([
            { key: 'DUE069', label: '🤖 1: New Claude Chat', color: '#1f6f43', active: true },
            { key: 'GEN001', label: '⚙️ 2: First Pipeline', color: '#1f4f8f', active: false }
        ]);
    });

    it('the small line of the active tab: the ticket number, or «biz» for a workspace window', () => {
        expect(tabTag('DUE069')).toBe('DUE069');
        expect(tabTag('@DuetLab')).toBe('biz');
    });

    it('a workspace window is a tab like any other', () => {
        expect(titleBarTabs([row('@DuetLab', { subject: 'workspace', name: 'DuetLab', icon: '🚀' })])[0].label).toBe('🚀 1: DuetLab');
    });

    it('the tenth row has no number, as in the view', () => {
        const rows = Array.from({ length: 10 }, (_, index) => row(`DUE0${10 + index}`, { name: `Name ${index + 1}` }));
        const tabs = titleBarTabs(rows);
        expect(tabs[8].label).toBe('🤖 9: Name 9');
        expect(tabs[9].label).toBe('🤖 Name 10');
    });

    it('a row without emoji has none, a row without a name shows its ticket number', () => {
        expect(titleBarTabs([row('DUE070', { icon: '', name: '' })])[0].label).toBe('1: DUE070');
    });

    it('a window without a colour is incognito grey', () => {
        expect(titleBarTabs([row('@Other', { color: null })])[0].color).toBe(INCOGNITO_COLOR);
    });

    it('a colour reaches the page only as #rrggbb', () => {
        expect(tabColor('#1F6F43')).toBe('#1f6f43');
        expect(tabColor('#abc')).toBe('#aabbcc');
        expect(tabColor('#1f6f43cc')).toBe('#1f6f43');
        expect(tabColor('red')).toBe(INCOGNITO_COLOR);
        expect(tabColor('#12345')).toBe(INCOGNITO_COLOR);
        expect(tabColor(null)).toBe(INCOGNITO_COLOR);
    });
});

describe('layout of the tabs (D3)', () => {
    const base = { own: -1, barWidth: 1000, from: 80, to: 880 };

    it('tabs that fit keep their widths and the group is centred on the bar', () => {
        const layout = layoutTabs({ ...base, natural: [150, 100] });
        expect(layout.shown).toEqual([0, 1]);
        expect(layout.widths).toEqual([150, 100]);
        expect(layout.width).toBe(250 + TAB_GAP);
        expect(layout.left).toBe(Math.round((1000 - layout.width) / 2));
    });

    it('a centred group that would cover the system buttons moves right just enough', () => {
        const layout = layoutTabs({ ...base, barWidth: 400, from: 80, to: 380, natural: [140, 140] });
        expect(layout.left).toBe(80);
    });

    it('labels are capped and never narrower than the minimum', () => {
        expect(layoutTabs({ ...base, natural: [900, 10] }).widths).toEqual([MAX_TAB_WIDTH, MIN_TAB_WIDTH]);
    });

    it('tabs that do not fit shrink, the widest first, to fill the free space', () => {
        const layout = layoutTabs({ ...base, natural: [240, 240, 240, 240, 60] });
        expect(layout.shown).toEqual([0, 1, 2, 3, 4]);
        expect(layout.widths[4]).toBe(60);
        expect(layout.widths.slice(0, 4).every(width => width === layout.widths[0] && width < 240)).toBe(true);
        expect(layout.width).toBeLessThanOrEqual(800);
    });

    it('when even the minimum does not fit, the start of the order is shown and the rest cut off on the right', () => {
        const natural = Array.from({ length: 20 }, () => 200);
        const layout = layoutTabs({ ...base, from: 0, to: 300, natural });
        const fit = Math.floor((300 + TAB_GAP) / (MIN_TAB_WIDTH + TAB_GAP));
        expect(layout.shown).toEqual(Array.from({ length: fit }, (_, index) => index));
        expect(layout.width).toBeLessThanOrEqual(300);
    });

    it('the own tab is always shown: it takes the last place when it is beyond the start', () => {
        expect(shownIndexes(20, 5, 2)).toEqual([0, 1, 2, 3, 4]);
        expect(shownIndexes(20, 5, 19)).toEqual([0, 1, 2, 3, 19]);
        expect(shownIndexes(20, 1, 19)).toEqual([19]);
        expect(shownIndexes(3, 5, 2)).toEqual([0, 1, 2]);
        const layout = layoutTabs({ ...base, from: 0, to: 300, own: 19, natural: Array.from({ length: 20 }, () => 200) });
        expect(layout.shown[layout.shown.length - 1]).toBe(19);
    });

    it('the water level cuts only the tabs wider than it', () => {
        expect(waterLevel([50, 100, 200], 250)).toBe(100);
        expect(waterLevel([50, 100, 200], 1000)).toBe(200);
    });
});

describe('dragging a tab (D2)', () => {
    const widths = [100, 100, 100, 100];

    it('a move of four pixels or less is still a click', () => {
        expect(isDrag(DRAG_THRESHOLD_PX, 0)).toBe(false);
        expect(isDrag(3, 3)).toBe(true);
        expect(isDrag(-5, 0)).toBe(true);
    });

    it('the dragged tab never leaves the group', () => {
        expect(clampOffset(-500, 1, widths)).toBe(-102);
        expect(clampOffset(500, 1, widths)).toBe(204);
    });

    it('a neighbour gives way once the leading edge of the dragged tab passes its middle', () => {
        expect(targetSlot(0, 40, widths)).toBe(0);
        expect(targetSlot(0, 60, widths)).toBe(1);
        expect(targetSlot(0, 200, widths)).toBe(2);
        expect(targetSlot(0, 260, widths)).toBe(3);
        expect(targetSlot(3, -60, widths)).toBe(2);
        expect(targetSlot(3, -310, widths)).toBe(0);
    });

    it('the neighbours make room on the side the tab goes to', () => {
        expect(shifts(0, 2, widths)).toEqual([0, -102, -102, 0]);
        expect(shifts(3, 1, widths)).toEqual([0, 102, 102, 0]);
        expect(shifts(1, 1, widths)).toEqual([0, 0, 0, 0]);
    });

    it('the dropped tab settles exactly in its slot', () => {
        expect(settledOffset(0, 2, widths)).toBe(204);
        expect(settledOffset(3, 0, [100, 60, 80, 120])).toBe(-(100 + 60 + 80 + 3 * TAB_GAP));
    });

    it('a drop in the same place changes nothing', () => {
        expect(dropPlace(['A', 'B', 'C'], 'B', 1)).toBeNull();
    });

    it('a drop is told by a neighbour, and the hidden tabs keep their order', () => {
        // Order A,B,C,D,E; own E; shown A,B,E
        const full = ['A', 'B', 'C', 'D', 'E'];
        const shown = ['A', 'B', 'E'];
        const bAfterE = dropPlace(shown, 'B', 2);
        expect(bAfterE).toEqual({ anchor: 'E', side: 'after' });
        expect(placeInFull(full, 'B', bAfterE as NonNullable<typeof bAfterE>)).toEqual(['A', 'C', 'D', 'E', 'B']);
        const aBeforeE = dropPlace(shown, 'A', 1);
        expect(aBeforeE).toEqual({ anchor: 'E', side: 'before' });
        expect(placeInFull(full, 'A', aBeforeE as NonNullable<typeof aBeforeE>)).toEqual(['B', 'C', 'D', 'A', 'E']);
    });

    it('without hidden tabs the full order is the shown one moved', () => {
        const place = dropPlace(['A', 'B', 'C'], 'C', 0);
        expect(placeInFull(['A', 'B', 'C'], 'C', place as NonNullable<typeof place>)).toEqual(['C', 'A', 'B']);
    });
});

describe('the life of one drag', () => {
    const tab = (key: string, active = false): TitleBarTab => ({ key, label: key, color: '#1f6f43', active });
    const ab = [tab('A', true), tab('B')];

    it('tabs are drawn while nothing is dragged', () => {
        const feed = new TabsFeed();
        expect(feed.receive(ab)).toBe('draw');
        expect(feed.keys).toEqual(['A', 'B']);
    });

    it('during a drag the same windows are held; a window that comes or goes cancels it', () => {
        const feed = new TabsFeed();
        feed.receive(ab);
        expect(feed.startDrag()).toBe(true);
        expect(feed.receive([tab('A', true), { ...tab('B'), label: 'B renamed' }])).toBe('hold');
        expect(feed.receive([...ab, tab('C')])).toBe('cancel');
        expect(feed.busy).toBe(false);
        expect(feed.keys).toEqual(['A', 'B', 'C']);
    });

    it('while the order is written, tabs are held and no drag starts; only the answer ends the wait', () => {
        const feed = new TabsFeed();
        feed.receive(ab);
        feed.startDrag();
        const id = feed.drop();
        expect(feed.startDrag()).toBe(false);
        // The tabs that the write itself causes come before the answer: held, not taken for it
        expect(feed.receive([tab('B'), tab('A', true)])).toBe('hold');
        expect(feed.waiting).toBe(true);
        expect(feed.answer(id + 1, ab)).toBe(false);
        expect(feed.waiting).toBe(true);
        expect(feed.answer(id, [tab('B'), tab('A', true)])).toBe(true);
        expect(feed.waiting).toBe(false);
        // Tabs after the answer are drawn as usual
        expect(feed.receive(ab)).toBe('draw');
        expect(feed.startDrag()).toBe(true);
    });

    it('a drag cancelled by Escape or a drop outside the group leaves the feed free for the next one', () => {
        const feed = new TabsFeed();
        feed.receive(ab);
        expect(feed.startDrag()).toBe(true);
        feed.cancelDrag();
        expect(feed.busy).toBe(false);
        expect(feed.receive(ab)).toBe('draw');
        expect(feed.startDrag()).toBe(true);
    });

    it('a refusal is an answer too: the tabs it carries are drawn', () => {
        const feed = new TabsFeed();
        feed.receive(ab);
        feed.startDrag();
        const id = feed.drop();
        expect(feed.answer(id, ab)).toBe(true);
        expect(feed.keys).toEqual(['A', 'B']);
    });

    it('a lost connection ends the wait with the last tabs the extension sent', () => {
        const feed = new TabsFeed();
        feed.receive(ab);
        feed.startDrag();
        feed.drop();
        feed.receive([tab('A', true), tab('B'), tab('C')]);
        feed.disconnect();
        expect(feed.busy).toBe(false);
        expect(feed.keys).toEqual(['A', 'B', 'C']);
    });
});
