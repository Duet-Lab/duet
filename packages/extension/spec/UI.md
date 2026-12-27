# UI

> Surface, providers, command behavior, decorations: [COMPONENT.md](COMPONENT.md). This file covers per-view rendering rules and behavioral contracts the user sees.

## Views

Seven sidebar views, top to bottom, each with its own visibility gate:

| View | ID | Purpose | Provider | Data source |
|------|-----|---------|----------|-------------|
| Активная Работа | `duet.intents` | The windows Duet opened in this program, in one list: workspace windows and the active intents of every project — tickets that have a window open. One click switches to the window | `IntentsProvider.ts` | window markers in `DuetData/intents/<program>/` — no Backend |
| Корзина | `duet.bin` | All tickets of one workspace from `work/` and `backlog/` — the owner in a ticket window, the tickets workspace of the first folder in any other; opens an intent, moves a ticket between the two, keeps their order. Never switches windows | `BinProvider.ts` | ticket folders of that workspace on disk + window markers |
| Рабочая папка | `duet.work` | The files of one ticket, as Explorer shows the folder of a project: the ticket of the window, or another ticket of any workspace picked in Корзина. Rows by the alphabet with pinned ones first, what is expanded remembered per ticket, files hidden as Explorer hides them | `work/WorkView.ts` | the ticket folder on disk + the files of the view — no Backend |
| DUET (status) | `duet.status` | Shown when backend not ready — welcome message or spinner | Stub `TreeDataProvider` (empty array) | — |
| ПРОЕКТ | `duet.context` | **Deprecated, hidden by default** (`"visibility": "hidden"`; shown again from the «…» menu of the panel). Show where the window stands: the root project, the project of the window (its first folder), the projects directly under it | `WorkspacePanelProvider.ts` | `GET /projects` (`GET /workspaces`, `WorkspaceEntity[]`, the list «Все проекты» already holds) |
| Все проекты | `duet.contexts` | Full forest of root projects and descendants for navigation | `WorkspaceTreeProvider.ts` | `GET /projects` (`GET /workspaces`, `WorkspaceEntity[]`) |

### Visibility

| View | Condition (`when` in package.json) |
|------|-----------------------------------|
| Активная Работа, Рабочая папка | `duet.hasPointer` — as soon as the DuetData path is known, Backend or not |
| DUET (status) | `!duet.ready` |
| Корзина, ПРОЕКТ, Все проекты | `duet.hasPointer && duet.ready` |

Context keys:

| Key | Type | Set by |
|-----|------|--------|
| `duet.ready` | boolean | `SidebarStateManager.setFromHealthCheck()` — true after providers registered |
| `duet.hasPointer` | boolean | `extension.ts` activation — true if `~/.org.ve68.duet` exists |
| `duet.initializing` | boolean | `SidebarStateManager.setInitializing()` — true during backend connection |

**How it works:** Extension reads pointer → sets `duet.hasPointer`. Tries to connect to backend → on success, registers providers, sets `duet.ready=true`. On failure, `duet.ready` stays false → status view shows "Установите и запустите Duet Host".

`viewsWelcome` content:

| View | When | Content |
|------|------|---------|
| DUET (status) | `duet.initializing` | `$(sync~spin) Подключение к backend…` |
| DUET (status) | default | "Установите и запустите Duet Host" + reload button |
| ПРОЕКТ | default (no folder open) | "Нет открытой папки" + open folder button |

«Активная Работа», Корзина and «Рабочая папка» have no welcome content: an empty one is empty, without text.

## Активная Работа — active intents

An *intent* is a ticket of a project; it is *active* while a window of this program is open on it. «Intent» is the Extension's code name for a ticket's workspace window; in Duet's ontology an Intent is only the замысел of a work, kept in `Intent.md`. Closing the window pauses the intent; nothing is written into the ticket. The view also lists the windows of workspaces, so it is the one place to switch between everything Duet opened. How the windows find each other: [COMPONENT.md → Intents](COMPONENT.md#intents).

### Row

Both intent views build a row the same way (`core/intents/naming.ts:rowText`, `vscode/providers/rowLook.ts`):

```
АКТИВНАЯ РАБОТА
🚀  1: DuetLab  ws
🧰  2: Intent Switcher  DUE017 🔴
🚀  3: Core Protocols  DUE008
```

| Part | Where | Rule |
|------|-------|------|
| Icon | the row's icon place, at the left edge | The emoji drawn as a small picture. In «Активная Работа», by three steps: the ticket's own emoji — `icon` in the frontmatter of its `INDEX.md`; else the emoji of its parent ticket, the nearest one up the `parent` chain that has an icon; else the emoji of the project that owns it, from its `INDEX.md`. For a workspace row, the emoji of the workspace. In Корзина: the ticket's own emoji or nothing — no inheritance there. A row without an emoji gets an empty picture, so all names start in one column |
| Name | label | The intent name, or the workspace name |
| Number | in front of the name, «Активная Работа» only: `2: Intent Switcher` | The first nine rows, counted from 1 in shown order — windows of workspaces and of intents alike, the way the editor numbers its tabs. It is the digit of the shortcut that switches to the row: Cmd+1 … Cmd+9. The number is the place of the row, not a property of the window: after a drag, or when a window opens or closes, the rows take new numbers, in every window. Rows past the ninth carry none. In the row of the current window the backdrop lies under the number too |
| Tag | description — the tree draws it smaller, after the name | The ticket number; `ws` for a workspace row. A ticket number in front, of uneven width, would push the names out of line and leave the icon no place |
| Colour | the whole text of the row | The colour of the row's window, the one in force now — only rows that have a window open. A row whose window has no colour, or one outside the palette, keeps the colour of the theme. In dark themes a lighter shade of the same colour is used: the palette is dark, chosen to carry white text |
| «🔴» | end of the row, «Активная Работа» only | Stands at the row of the window you are in |

The tab of the intent's notepad carries the same emoji as its row in «Активная Работа», by the same three steps, and in the intent's own window the name on that tab takes the colour of the window.

What the stock tree can and cannot colour:

| | Font colour | Background colour |
|---|---|---|
| The whole name | yes, each row its own — from the eight declared colours | only as a backdrop, one colour for the whole window |
| A part of the name | no | yes, as a backdrop, one colour for the whole window |
| The tag after the name | only the same as the name: it cannot get another, nor stay uncoloured | no |

The rules that follow from it. Font colour: every row of «Активная Работа», and in Корзина only the rows of tickets that have a window open — an intent is active whenever a window is open on it, not only in the window one looks at; the colour is the one in force in that window now. Backdrop: only under the name of the current window's row — its row in «Активная Работа» and, in Корзина, the row of the ticket the window is opened on — in the light version of this window's colour. The selection of a row is a state of the list, not paint; its colour is set apart (see the contracts below).

### Behavioral contracts

| Behavior | Why it matters |
|----------|----------------|
| At the very top of the Duet side bar; the title holds the name «Активная Работа» and three buttons — «новый тикет», refresh and the title bar tabs (`○` off, `●` on, `⚠` to finish an operation cut short; shown where the program can be patched) — nothing else | The switcher is the first thing in the bar; the tabs are another view of its rows, so their switch is here |
| «Новый тикет» (`+`, shown once Backend has answered) asks one thing — the name, in an input box — then makes the next ticket in the home of Корзина — the tickets project of the first folder, the owner in a ticket window — in `work/` and opens its window, where the notepad is waiting. The button sends the server only the name and the window's project; the server takes the code of the tickets project and, when the first folder is an ordinary desk of that project, writes the desk address as the only item in `additional-projects`, so the desk joins the window of the ticket. The number is never asked for: it is the next task number of that project. The typed name becomes the folder name after the number in strict PascalCase — `ui research` and `UI research` both give `DUE023_UiResearch`; Cyrillic stays Cyrillic. Enter on an empty box makes a ticket with the bare number; Escape makes nothing. Parent, a move, a rename are not asked — an agent does them later | Adding a ticket is starting active work on it, so the button is here and not in Корзина. One question keeps it one gesture; one strict rule gives the same name however carelessly it was typed |
| Flat list from the markers of this program's windows: workspace windows and the active intents of all projects, in the order set by dragging. A new window, of a workspace or of an intent, always takes the last place, and the place is remembered; dragging changes it — as tabs in a browser. A window closed and opened again comes back to the place it had | One list to switch between everything that is open. Decided by the user: a workspace window is a tab like any other — the view shows open windows |
| A workspace window is listed whether it was opened by its workspace file or as a plain folder; it is not mentioned in Корзина — it is opened from «Все воркспейсы» | The bin is the work of a workspace, not the workspace |
| One click switches to the window of the row. Only this view switches | Switching is the purpose of the view |
| Cmd+1 … Cmd+9 switch to the row that shows this number now — a workspace window or an intent; the same switch as the click, from wherever the focus is: an editor, the terminal, a web panel. A digit no row carries, and the digit of the current window, do nothing. Declared by the extension (macOS), active wherever Duet is set up (`duet.hasPointer`); they take these keys from the editor's «focus editor group N» | Going to an intent without the mouse and without looking for its row. The number in the row and the key are one number, counted anew from the shown rows each time (`intents/active.ts:numberedRows`), so they cannot disagree |
| The name in the row of the current window stands on a backdrop — the light version of the window colour — and the row ends with «🔴»; the row keeps its place. The backdrop covers the whole name and nothing else: the tag after the name cannot have one. No other row of this view has a backdrop | The user sees where they are without the list jumping. The backdrop is the highlight of a search match, whose colour is one for the whole window — so it can be this window's own colour |
| The saturated selection of a row — the fill of the selected row while the list has the focus — and the outline of the focused row take the colour of the window, in every list of that window. The pale selection of a list without focus stays the theme's | The window colour is set in the workspace file, so it cannot be limited to one view |
| After a switch the selection in the window left behind returns to that window's own row — only while the view is visible | The clicked row stays selected and would outshine the highlighted one |
| Order of rows is set by dragging, a workspace window like an intent: a row dragged up lands before the target, a row dragged down — after it, a drop past the rows — at the end | The tree reports only the row a drop landed on, not the place between rows |
| The order is remembered, the same in every window of the program, and changes in the others at once; an intent it does not hold stands after the listed ones, by number | One order per program, kept in `intents/<program>/active.json` |
| Refresh re-reads the window markers | A manual way out if a marker went stale |
| Works without Backend | An intent window marks itself and reads markers from DuetData alone |
| Only rows of this view can be dropped here | Each view accepts only the drag data of its own tree |

## Корзина — the tickets of the window's workspace

A separate collapsible view under «Активная Работа». At startup it shows its home (`core/workspaces.ts:binHome`): in a ticket window, the project that owns the ticket, as its workspace file names it; in any other window, the tickets workspace of the first folder when that folder is the folder of a registered workspace — the window of DuetDev (`ticket-code: inherit`) shows the tickets of DuetLab. A first folder that is not a workspace folder gives no home: the bin is empty under the bare title «Корзина». Selecting a workspace in «Все воркспейсы» previews its tickets without changing the window and empties «Рабочая папка» until a ticket is selected. The title names the shown project — «Корзина DuetLab» (`intents/naming.ts:binTitle`) — and the muted description «другой воркспейс» appears when it differs from the home. Preview is not kept between restarts; a repeated click on the selected workspace previews it again after a return. A first folder without `ticket-code` has no tickets, and the initial bin is empty; a first folder with `inherit` and no ancestor with a code of its own shows that message in the bin instead of rows. Another workspace may still be previewed.

Both refresh buttons, in Корзина and «Рабочая папка», restore the same binding: Корзина shows its home; Work is empty in a workspace window and shows the window's own ticket in a ticket window. The selection left in «Все воркспейсы» does not undo this return. Files, editor tabs, pins and remembered expansion are not deleted or reset. The rows follow the shown project's folder through file events, including a folder outside the workspace; changing the preview replaces its watchers. A hidden bin stays hidden and does not read merely because a workspace is selected.

All existing ticket actions remain available; opening, moving, copying and reordering act on the shown ticket's workspace. «Новый тикет» in «Активная Работа» still creates in the home of the bin. Neither a late read nor a drag begun in an earlier preview can replace or modify the new preview.

The bin is for managing the backlog and the order of work. It never switches windows: that is the job of «Активная Работа» alone, and every feature of the bin is measured by this.

### Tree shape

Built by `core/intents/binTree.ts:buildBinTree`. A *container* is a routine or an initiative. A number with a letter types the ticket (`DUEA01` a routine, `DUEX01` an initiative), as on the Backend; `ticket-type` in `INDEX.md` decides only for a number without one.

```
КОРЗИНА
        Duet Lab Curation  DUEA01
  ⌄ 🐚  Shell Prototype  DUEX01
          Shell Kick Start  DUE004
          UI Research  DUE007
  ⌄ 📜  Work Doctrine  DUEX02
          Prompt Analysis  DUE006
          Core Protocols  DUE008        ← in the colour of its window
          Duet Work2  DUE011
          Duet Orientation  DUE013
    ›     Backlog
  ⌄     Unsorted
          Intent Switcher  DUE017       ← in the colour of its window
```

| Rule | Detail |
|------|--------|
| Root order | containers, «Unsorted», root «Backlog». Containers stand in the remembered order, routines and initiatives mixed as the user put them; those the order does not hold come after — routines, then initiatives, each by number |
| Under a container | its tickets from `work/`, then a «Backlog» node with its tickets from `backlog/` |
| Container of a ticket | the nearest routine or initiative up the `parent` chain of `INDEX.md`; an empty value and `null` mean «no parent» |
| «Unsorted» | tickets whose parent is not in `work/` or `backlog/` of this project, or whose chain has no container, or whose `INDEX.md` cannot be read; the same shape as a container group |
| Containers stand flat | a container's own `parent` is ignored |
| Where a container group stands | in the root while the container lies in `work/` or at least one of its tickets does — an initiative does not hide in the backlog while its ticket is in work; otherwise the whole group, in the same shape, goes under the root «Backlog» |
| A container from `work/` | always in the root, even when empty |
| Empty «Backlog», empty «Unsorted» | not shown |
| Order inside a group | the remembered order; tickets it does not hold come after, by number |
| Every row appears once | two folders with one number are two rows |

### Behavioral contracts

| Behavior | Why it matters |
|----------|----------------|
| Collapsed by default (`"visibility": "collapsed"`) | It should take the least room. The default applies where VS Code has no saved state for the view; after that the view stays as the user left it — an extension cannot collapse a view |
| Each time the view becomes visible: containers and «Unsorted» expanded, every «Backlog» collapsed | A known starting shape. VS Code has no «collapse this node»; the shape is restored by giving the rows new ids, on becoming visible or changing the shown project — never on a data refresh, or a «Backlog» opened to pull a ticket out would shut in mid-gesture |
| Becoming visible is all the extension learns: it cannot tell expanding the view from coming back to the Duet side bar | So the shape is restored on both |
| A ticket with an open window stays in its place and its text takes the colour of that window; there is no other mark | The bin is the full list of the project's work; being open is told by the colour, the same colour the row has in «Активная Работа» |
| The name of the ticket the current window is opened on stands on a backdrop — the same one as in its row of «Активная Работа»; without «🔴». In a workspace window no row has it | The colour tells which tickets are open, the backdrop tells which of them is this window. One sign for the current window wherever its row is shown (`rowLook.ts:rowLabel`) |
| A click on any row only selects it; nodes are toggled by the arrow, as in «Все воркспейсы» | A click is the start of managing a row — selecting, dragging; a jump to another window would break it. Opening is a deliberate act with a button |
| A click on a ticket row — also a click on the row already selected, Enter and the space bar — shows that ticket in «Рабочая папка»; so do the keys that move the focus: the arrows, Home, End, PageUp, PageDown, on macOS Ctrl+N and Ctrl+P. Rows of groups, a right click, a drag and a vanished selection show nothing | The row carries the command `duet.bin.select`; the keys are bound to «move the focus, then run that command for the focused row» (`runCommands`). The selection event is not the signal: it is silent on a second click and comes empty every time the bin is shown |
| The context menu of a ticket row has «Копировать @-путь» — the short ticket reference, `` `@DUE018` ``; rows of groups have no menu | The same reference Copy @-Path gives for the ticket folder |
| A ticket without an open window shows two buttons on hover — «open in the current window», «open in a new window» — the same as a workspace in «Все воркспейсы» | One habit for both |
| Opening a ticket from the backlog first moves its folder to `work/` | An open intent is work in progress |
| A ticket with a branch opens with its worktrees beside the main clones: `Duet (DUE054_TicketBranches)` right after `Duet.git`. An open window adds a worktree when the server makes one and drops it when the ticket is closed or shelved; when the server can't be asked, one line says the worktrees weren't added or updated. Rules: [COMPONENT.md → Worktrees of a ticket window](COMPONENT.md#worktrees-of-a-ticket-window) | The person works on the branch in the same window, in the explorer and in the git panel |
| A ticket from `work/` without an open window has a third button — «to the backlog». A ticket with an open window has no buttons | An empty «Backlog» is not shown, so a drop target may be missing |
| A container row is a ticket with the same buttons; moving a container to the backlog does not touch its tickets | Containers are tickets too |
| A ticket is dragged only inside its group: between its «Backlog» and its work (the folder moves) and to reorder its tickets. Up — before the target, down — after it. A drop on the header puts the ticket first in work; on «Backlog» from work — first in the backlog, from the backlog — last in work | The tree reports only the row a drop landed on |
| A routine or an initiative is dragged to change its place among the containers of its level — those of the root, or those under the root «Backlog»; its folder never moves. A drop on a row inside another container counts as a drop on that container; on «Unsorted» or past the rows — last; on the root «Backlog» from inside it — first | The order of programs and routines is the top level of the order of work. One sequence for both kinds: a program may stand before a routine |
| Not dragged: tickets between initiatives, a container between the root and the root «Backlog», a ticket with an open window into «Backlog», the rows «Unsorted» and «Backlog», rows between the two views | Each would change more than an order: a ticket in another program means another `parent` in its `INDEX.md`, which the extension only reads |
| A refused drop is told in one line | The tree cannot forbid a drop in advance: a forbidden target is highlighted like an allowed one |
| Before any action the disk is read; the tree never shows a result ahead of the disk | The folders may have been moved by an agent or by sync |

## Рабочая папка — the files of a ticket

The third view of the Duet side bar, right under Корзина. It shows the folder of one ticket and nothing above it: no row for the ticket itself — its files and folders come first, and the title names the ticket.

```
РАБОЧАЯ ПАПКА DUE018                 [eye] [↻] [−/+] [⋯]
› 01_Дизайн
⌄ 02_Замысел
    задание.md
    Замысел.md
  INDEX.md
  AGENDA.md
  Notepad.md
```

What the view must do is set by the accepted model of behaviour of ticket DUE018 and its list of decisions; this section states the contracts the code holds. Wiring: [COMPONENT.md → Work view](COMPONENT.md#work-view).

### Which ticket is shown

| Behavior | Why it matters |
|----------|----------------|
| At the start of a window: the ticket the window is opened on. A workspace window and a window Duet did not open start empty — a bare title «Рабочая папка», no text. The folder is never guessed from the editor | The view is «the files of the window's ticket, always in place» |
| A ticket row of Корзина shows that ticket (see the bin's contracts); the title then reads «Рабочая папка DUE017» with the muted note «другой тикет». It is shown in full: rows are reordered, files acted on, all of it kept | Looking into another ticket is a full view, only a temporary one |
| A click on the ticket already shown does not start its view again | A double click runs the row's command twice |
| Either refresh button restores both views to the window binding: Корзина to its home, Work to its own ticket or empty in a workspace window. The return does not reset pins, expansion or settings | The views stay linked |
| A ticket of any workspace selected in Корзина is shown with all existing file actions. «другой тикет» means it is not the window’s own ticket | Preview changes the shown folder, not the identity of the window |
| The title changes the moment a ticket is chosen; until its folder is read the body shows only «Загрузка…», never the rows of the ticket before. A reading that ends after another ticket was chosen is dropped | An old tree must not pass for the new one |
| The shown folder moved between `work/`, `backlog/` and the archive: the view follows it by the ticket number, with the same order and expansion. Gone altogether: for the window's ticket — an empty body with the reason; for another ticket — one line and a single return to the window's ticket. Several folders carry the number: no rows, the number and the reason in the header; the row of Корзина names the folder to show | The state of a ticket is kept by its number, so a move loses nothing; an ambiguity is never resolved by a guess |
| The same ticket read again keeps its rows on the screen while the disk answers. When that reading fails, the rows stay under the line «Данные не обновлены: …» and nothing that changes files is available until a reading succeeds. A folder inside that cannot be read shows one row with the reason instead of content | An error is told as an error, never shown as an empty folder |

### Rows

| Behavior | Why it matters |
|----------|----------------|
| A file row carries its address — the icon and the name come from the icon theme — and the command `vscode.open` with exactly one argument | Only then does the tree add its opening event: one click a preview tab with the focus left in the tree, a double click a kept tab — as in Explorer, and under the same user settings |
| A folder row has no command: a click on its name toggles it. Every folder has the twistie | The twistie is how a folder is told from a file |
| An expanded folder with no shown rows shows one empty row — also when hidden files lie in it. It is a place to drop on and nothing else: no menu, and every command drops it from its targets. The root of an empty ticket has no such row | Inside a folder one gets by dropping on a row in it; an empty folder needs a row to drop on |
| Folder chains are not folded into one row, related files are not nested, git marks are not built | Decided for this view |
| The tree follows the disk by itself: file events of the ticket folder are answered 250 ms after the first one — the count is not restarted, or an agent that keeps writing would hold the tree back — by reading the folders they name; a folder whose listing did not change is not redrawn. A file that comes or goes expands and collapses nothing | Agents change the folder past the view |

### Hidden files and the eye

| Behavior | Why it matters |
|----------|----------------|
| With the eye closed a row is hidden exactly when Explorer of the same window hides it: by `files.exclude` (the path judged from the workspace folder, sibling conditions included), by `.gitignore` when `explorer.excludeGitIgnore` is on, and whenever a folder above it — above the ticket too — is hidden | The user keeps a long exclude list and wants one rule in both trees. No exception of the view's own: not for service names, not for temporary files of agents |
| A hidden file shown in a visible editor is let through with the folders above it, as in Explorer; they stay collapsed. Closing the tab takes the row away | Part of «exactly as Explorer» |
| The eye button shows everything and hides again. Its state belongs to the view of this window and is remembered for it; the editor's settings are not written | A function of Duet's own, to be used in other views later |
| Hiding changes only which rows are shown: what is expanded and what is pinned stay as they are | Hiding is not collapsing |

### Order and pins

Decided by Andrei, 2026-10-06, in place of the free arrangement of rows the view had before: the order is the alphabet, and the only thing a person adds to it is pins.

| Behavior | Why it matters |
|----------|----------------|
| Folders first, then files — always, and the two are never mixed. Each by the alphabet: by stem, then by extension; digits as numbers (`2_x` before `10_x`), of two equal numbers the shorter first (`2` before `02`); letters without case by Unicode code point, not by the dictionary of the interface language; the exact name settles a tie | One order in every window and program, whatever the language; nothing to remember and nothing that goes stale |
| A folder or a file can be *pinned*: «Закрепить» in the menu of the row. Pinned folders stand before the other folders, pinned files before the other files. The pins of folders and of files are separate lists. «Открепить» returns the row to its place by the alphabet | — |
| Only pinned rows have an order of their own: a pinned row is dragged next to another pinned row of its kind. Everything else stands by the alphabet and cannot be put anywhere | The order a person sets is small and deliberate; a file an agent makes always lands where the alphabet puts it |
| The root of a ticket starts with three pinned files: `INDEX.md`, `AGENDA.md`, `Notepad.md`, in that sequence. No other folder starts with pins. The three can be unpinned and reordered like any pin | The files a ticket is entered through stand first |
| A pin is a name in a folder. It follows a rename made through the view; a rename made past the view leaves the new name unpinned. A pinned name that is not on the disk is not shown and stays pinned: a file that comes back under it is pinned again | The view does not guess that two names are one file |
| The pins belong to the ticket and lie in the folder of the project that owns it, so they are the same in every window, program and machine. A change written elsewhere moves the rows here and touches nothing expanded | — |
| «Сбросить закрепления папки» — on a folder whose pins were changed — returns it to the pins it starts with and leaves the folders below alone; «Сбросить закрепления верхнего уровня» under «…» does the same for the root. No question asked | The root has no row to click |
| A pins file that cannot be read, or was written by a newer Duet, is never replaced: the rows are shown by the last pins read well (else by default, with a warning), and whatever would change them is refused with the reason | Lost pins are not shown as none |
| A file of the earlier model — a free arrangement, a list of names per folder — is read as «no pins»: the folder stands by the alphabet with the pins it starts with, and the file is replaced by the first change of pins | The free arrangement no longer exists; nothing is migrated and nothing is deleted |

### Dragging

| Behavior | Why it matters |
|----------|----------------|
| A drop means one of two things, told apart by what a person sees before dropping — the same folder or another one. The folder of a drop is the folder of the row under the pointer: a file, a collapsed folder and an expanded folder mean the same | The tree reports the row under the pointer, never a place between rows; a drop on a folder must not turn into a move into it |
| **The same folder — pins.** A pinned row dropped on a pinned row of its kind takes the place next to it: dragged up — before it, dragged down — after it. A row that is not pinned, dropped on a pinned row of its kind, is pinned there. Anything else changes nothing and says why in one line: a drop on a row that is not pinned, on a row of the other kind, below the rows; folders and files dragged together. Nothing is ever unpinned by a drag | One gesture pins and places; a pin cannot be lost by a slip of the hand |
| **Another folder — a move.** The row goes into that folder and stands there by the alphabet, never pinned, whatever row of the folder it was dropped on. Inside a folder one gets by expanding it and dropping on a row in it, or on its empty row; below all rows — into the root | A folder whose files are all pinned takes a file as simply as any other |
| Several rows go as one block in screen order; the direction is measured from the top row. A row whose folder is dragged too rides in the folder. A drop on a row of the block does nothing; a folder into itself refuses the whole set | — |
| A row that changes its folder is a real move of the file, told in one informational line per drop: what went where. A change of pins says nothing. When rows of several folders are dropped together, those already in the target folder stay as they are | A move must never go unnoticed |
| A name taken in the target folder — hidden names counted — or two rows of one name refuse the whole drop in one line before anything is touched. Nothing is ever replaced and nothing is asked | — |
| A folder the platform opens under a dragged row stays expanded and is remembered. With «одна папка за раз» on, nothing is collapsed and nothing is redrawn while the drag lasts; when it ends, the folder of the target stays as the one branch after a drop, the folder of the source after a cancel | The row under the hand must not move away |
| A file dragged into the editor opens as a kept tab; folders are left out | — |
| Files dropped from the system are copied into the folder of the target row and stand there by the alphabet — never moved; the original stays. Enabled per operating system (`workCommands.ts:IMPORT_CONFIRMED`) | A tree view of an extension always tells the source «move»; what a file manager does on that word is checked by hand before the system is switched on |
| Rows of Explorer, editor tabs, rows of another window's view and rows of Корзина are refused in one line | Only the view's own rows and files of the system are taken |

### Expanding

| Behavior | Why it matters |
|----------|----------------|
| What is expanded is remembered per ticket and comes back exactly as left — after a restart of the window, after looking into another ticket. On a machine that has not seen the ticket everything is collapsed | Stated as very important |
| Collapsing a folder by hand keeps what is expanded below it; «Свернуть всё» clears that too | — |
| The minus-plus button: while any folder is seen expanded it collapses all; otherwise it expands to the depth chosen under «…» — one level, two, all | One of the most used tools |
| Under «…»: collapse all, expand all, expand to exactly one level, to exactly two, collapse the deepest level seen expanded in the whole tree | Levels count from the root of the ticket |
| «Одна папка за раз» with «Начиная с уровня» 1, 2 or 3 (2 at first): expanding a folder collapses every other expanded folder of that level and deeper, but the folder itself and those above it. It acts for every source — the hand, a key, the open file. Switching it on, or changing the level, brings the view to the rule at once. It is kept with the ticket, together with what is expanded | Each tool works as stated, always, in any combination |
| While the rule is on, mass expansions that would reach its level are unavailable — «expand all» always; the depth of the plus button stays as chosen, and when it is incompatible the button is unavailable and says why. The platform's own recursive expansion then opens only the folder pointed at | The result must not depend on the order of inner events |
| «Показывать открытый файл», off at first, kept for the window: when on, the file of the active editor is shown — the way to it expanded, its row selected, the editor keeping the focus — on switching it on, on a change of the active editor, on coming back to the ticket, and when the view becomes visible. A hidden view is never raised. It is stronger than the remembered expansion and obeys «одна папка за раз». «Свернуть всё» works with it on: a tab that did not move is not a command to expand again | Following the editor is a tool switched on deliberately |

### Acting on files

Everything is in the context menu of a row; the title has no create buttons. The menu has no «open to the side», no terminal, no cut, copy or paste, no relative path, no undo of file operations.

| Behavior | Why it matters |
|----------|----------------|
| «Новый файл…», «Новая папка…»: on a file — in its folder; on an expanded folder — inside it. The new row stands by the alphabet. On a collapsed folder the item is unavailable and says «сначала раскройте папку». For the root: two items under «…». The new file opens and is selected; a new folder is collapsed and selected | Creating never expands a folder by itself |
| A file that is there is never written over by a new one: a name taken by the moment of creation is a refusal in one line. Nothing is created, moved or copied into a folder that could not be read, that is gone, or that is a link leading out of the ticket | A person's file must not be emptied because a folder did not answer |
| The name is typed in the box at the top of the window and judged while typed: empty, taken (hidden names counted), `/` and `\`, the limits of the disk. A name that would stay hidden is explained, not called an error: the eye is opened first | — |
| «Переименовать…» — also Enter and F2 on the focused row, on all three systems: the box holds the old name with the stem selected. A pinned row stays pinned under its new name | — |
| «Дублировать» — pressed and done, no box and no question: `name copy01.md`, then `copy02`, `copy03` — the first free number up to 99, the suffix before the extension; a folder is copied whole. The selection stays on the source. The copy stands by the alphabet — right under its source in most cases — and is not pinned | The most used action |
| «Удалить…» — also Delete, Cmd+Backspace on macOS: one confirmation for the whole set, into the system trash only. When the trash refuses, the object stays and the reason is told — permanent deletion is never offered. The focus goes to the next row left | — |
| Rename, move and copy are the ordinary operations of the editor's file service, as in Explorer: the tab of a renamed file follows it, the tab of a deleted one closes. Nothing stricter than Explorer is built. Links in other files are never rewritten | Decided: Explorer is the ceiling of caution |
| A file with unsaved changes — or a folder holding one — is not renamed, moved or deleted: one line says to save or revert first. This is judged at the moment of the change, not when the name box or the question was opened. A copy is made from the disk and says so | Confirmed, although Explorer acts otherwise |
| An act on several rows that stops half-way says in one line why it stopped, what was done and what was not begun | — |
| «Открыть с помощью…» for one file; «Показать в Finder» / «Показать в Проводнике» / «Открыть содержащую папку» for one file or folder | — |
| «Копировать абсолютный путь» and «Копировать @-путь» (Cmd+Shift+C, Alt+Shift+C) for any set: one path per line, top to bottom | — |
| «Выбрать для сравнения», «Сравнить с выбранным», and «Сравнить выделенные» for exactly two files; the chosen file is shared with Explorer | A file outside the ticket is chosen in Explorer |
| A right click inside the selection acts on all of it, outside it — on the clicked row alone. A key acts on the focused row by the same rule; renaming takes the focused row only | The rule of Explorer |
| One operation at a time; while one runs another is refused, not queued. An operation ends in the ticket it began in, and what it says then starts with that ticket's number | — |

### What the platform does not allow

| The model asks | What VS Code gives | What is built |
|----------------|--------------------|---------------|
| «Рабочая папка» stands right after Корзина, before «Все воркспейсы»; ВОРКСПЕЙС is hidden by default | The manifest gives only the starting place and the starting visibility. Once a person has dragged a view of the panel, VS Code keeps a number for every view it knew then, and a view added later is placed by its number in the manifest among those kept numbers — it may land below «Все воркспейсы». A view a person has already seen keeps the visibility they left it with (`viewContainerModel.ts`, VS Code 1.104: `getViewOrder`, `add`). An extension can set neither | The manifest declares the order and `"visibility": "hidden"`; they hold in a panel nobody has rearranged. In a rearranged one the view is dragged into place once, and the place is kept from then on. The manifest test proves the declaration, not the place on the screen |
| Selection, focus and scroll come back with the ticket | An extension reads only the selection and can set one row; the focus and the scroll are closed to it | The top surviving row of the remembered selection is selected, without taking the focus |
| A right click outside the selection gives the menu of that one row | A `when` clause sees the selection of the tree, not the clicked row | Items for one row are absent whenever several rows are selected, wherever the click lands; keys follow the model exactly |
| An unavailable item explains itself | A greyed menu item has no tooltip; a submenu cannot be disabled | The explanation is the title of a greyed twin of the item, and the tooltip of the plus button |
| Any move of the focus onto a ticket in Корзина shows it | The focus event is a proposed API | The keys named above; type-to-find shows the ticket on Enter or the space bar |
| Hidden exactly as Explorer of the same installation | Explorer's filter is not exposed | Its matcher and `.gitignore` reading of VS Code 1.104 are written out in `core/folderView/`; every `.gitignore` on the way to the ticket is read, where Explorer reads those it has walked |
| The file chosen for comparison is known | The editor keeps the choice and does not tell it | Known when chosen through this view |
| «Рабочая папка DUE018», the reason in the header | Titles of the side bar are drawn in capitals; a header holds a title and a description | A short reason in the description, the full line above the tree |
| The rule waits for the end of a drag | The start of a drag from the system and a drop taken outside the tree are not reported | For a drag from the system the rule acts at once; a drop outside counts as a cancel at the next event |

## Все воркспейсы — forest navigation

Selecting a real project previews its Корзина and clears Work; an arrow only expands or collapses the tree. The two explicit open buttons first look for the project's Curator among the immediate `work/` and `backlog/` tickets of its own shelves — never through `inherit`, so DuetDev opens its own window and not the curation of DuetLab: both `ticket-type: routine` and `routine-type: project-curation` in INDEX.md are required, and the ticket's own `additional-projects` must be empty or absent: a Curator that lists a desk there is the desk's, and the button of the business passes over it. Of several the first by number in `work/` opens, else the first by number in `backlog/`. A found Curator opens through the normal ticket path (including backlog → work and focusing an already open window); with none, the project opens in its own window — itself, its tickets project when it inherits one, its repos, and the roots for a meta project. An unreadable shelf or header, or a damaged `additional-projects` of a Curator, is an error, not "none". Merely selecting a project never launches its Curator; switching an existing «Активная Работа» row is unchanged.

Full forest of root projects and descendants, accordion pattern, alias-based highlighting.

### Behavioral contracts

| Behavior | Why it matters |
|----------|----------------|
| **Accordion**: one root workspace expanded at a time | Reduces visual noise, focus on active work |
| Expand root workspace → expands to leaves | User sees full hierarchy without extra clicks |
| Auto-expand active root workspace on startup | Opens the root the user is working in |
| Solid `────` line between root workspaces; blank spacer between first-level children of a root | Visual separation between roots and inside an expanded root, no dotted clutter |
| No header row: the list starts with the first root workspace | The window over all roots is the window of the meta workspace (`meta: true`), an ordinary row of the tree — not a separate entity |
| Only the first folder of the window is marked — in the window of a meta workspace the other roots, in the window of a desk its tickets workspace, in a desk ticket window the owner are open but not marked | The first folder gives a session its prompt and skills; the window belongs to it, the other folders are shown, not worked in (DUE063: the old rule «a meta workspace among the folders wins» is gone) |
| Placeholder when empty: "Добавьте корневой воркспейс в Duet Host" | User pointed to Host (which owns root-workspace configuration), not to a non-existent Extension button |
| Icons: emoji from manifest in label (e.g. `🔬 МетаЛаб`) | Custom icons from manifests, no ThemeIcon |
| Description: `[git]` marker for workspaces with git products (non-empty `git_repos`); otherwise empty | Show role at a glance, no «мета-воркспейс» / «воркспейс» decoration |
| **Chain highlighting**: 🟠 for active node + all ancestors | User sees path to current work |
| A workspace is current only when its folder is the first folder of the window; a first folder that is a ticket folder or a subfolder of a project marks nobody, not even its root; a repo folder marks nobody | One repo may be declared by several workspaces, so a repo cannot say which of them the window belongs to; the first folder is what identifies the window |
| Toggle button (fold icon) | Single button to expand/collapse all |
| Click = select, arrow = toggle | User can select without collapsing |

### Accordion state machine

```
[All collapsed] --click root--> [Root expanded to leaves]
[Root A expanded] --click root B--> [A collapsed, B expanded to leaves]
[Root expanded] --click collapse arrow--> [All collapsed]
```

### Status indicators

Root workspace status circles encode two dimensions:

| Circle | Expanded | Active |
|--------|----------|--------|
| 🔹 | No | No |
| 🔸 | No | Yes |
| 🟦 | Yes | No |
| 🟧 | Yes | Yes |

Non-root nodes:
- 🟠 — in active chain (current OR has active descendant)
- ◻️ — inactive

### Implementation

- `AccordionController.ts` — expand/collapse orchestration
- `WorkspaceTreeProvider.ts` — state tracking, label generation
- `workspaceTree.ts` — `getDescendants()` for expand-to-leaves

## ВОРКСПЕЙС — the workspace of the window

Shows where the window stands in the tree of workspaces: the root workspace, the workspace of the window and the workspaces directly under it. Built from the `/workspaces` list.

### Behavioral contracts

| Behavior | Why |
|----------|-----|
| Welcome view when no folder open | User knows how to open folder |
| Settings via submenu (not QuickPick) — «Настройки воркспейса» | Faster access, no intermediate dialog |
| Nodes always expanded | The panel should show the whole path at a glance |
| The workspace of the window = the workspace of its first folder (`core/workspaces.ts:windowWorkspace`) | Same rule as the 🟠 marker in «Все воркспейсы» and the deploy of instructions: the first folder gives a session its prompt and skills. A repo folder, the tickets workspace of a desk, the owner in a desk ticket window, the roots in a meta window never choose |
| Single info node «Первая папка окна — не воркспейс» when the first folder is not the folder of a registered workspace (its path equal to one in the registry) | A window opened on a repo, on a ticket folder or on any other folder inside a project has no Duet project: the nearest project up the tree is never taken for it |
| Labels: emoji prefix from the workspace icon (e.g. `🎭 DuetLab`) | Visual parity with «Все воркспейсы» — same `icon` field of `/workspaces` |
| Tooltip: description (manifest `description`, else README first sentence), then the folder path | The panel names the workspace; the meaning is one hover away |

### Tree shape

Built by `core/tree/workspacePanel.ts:buildWorkspacePanel` from `WorkspaceEntity[]` and the window's folders:

| Node | Role | Children |
|------|------|----------|
| root | root of the parent chain of the window's workspace | the window's workspace |
| current | the workspace of the first folder | the workspaces directly under it |
| child | `parent_id` = the current project | none (deeper levels are in «Все воркспейсы») |
| `info` | fallback when the first folder is not a workspace | none |

Intermediate parents between the root and the current project are not shown. When the current project is itself a root, it is the root and its children hang directly under it.

## Новый чат — the Claude card of the chat chooser (DUE051, DUE069)

The chooser (`duet.chats.open`, a webview tab «Новый чат») has one card per chat extension. The Claude card starts new chats with an agent of the window's workspace — its first folder — that Duet did not generate, or a plain one, which runs `GeneralPurpose` once the project folder is deployed; below them, its recent sessions. Contracts: [COMPONENT.md → Local chat chooser](COMPONENT.md#local-chat-chooser-due051), [→ Agent chats](COMPONENT.md#agent-chats-due069). The agents had a tree view of their own, «Agents»; it is gone (decision Р9).

```
Claude
НОВЫЙ ЧАТ С АГЕНТОМ
┌──────────────────────────┐ ┌──────────────────────────┐
│ 🦉  Socrates              │ │ aristotle                 │
│     Asks questions until… │ │ Sorts things into kinds   │
└──────────────────────────┘ └──────────────────────────┘
Обычный чат

ПОСЛЕДНИЕ СЕССИИ
Открытие чатов Claude из истории пока не подключено.
/duet-work DUE069                              20 минут назад
```

| Part | Rule |
|------|------|
| Heading | «Новый чат с агентом» under «Claude», in the style of «Последние сессии» |
| Tile | One per agent file of `.claude/agents/` (subfolders too) that Claude Code loads, under the name Claude Code loads it by — its frontmatter read with a YAML parser as Claude Code reads it ([COMPONENT.md → Agents](COMPONENT.md#agents)). A file reached by two paths through symbolic links is one tile. A file Claude Code does not load gives no tile; nor does a file Duet generated (an agent of Duet, chosen in BB: a project folder runs `GeneralPurpose`), a file Duet retired, two different files with one name, or a name the launch request cannot carry unchanged (more than one line, a control character, whitespace at its ends). A file that is not shown is named, with the reason, in the output channel «Duet Agents», once per file and reason |
| Look of a tile | A `button`: the `icon` emoji large on the left — no icon, no emoji, and the tile starts with the name; an `icon` of more text shows only its first character, in a box that clips it, never over the name; the `name` bold; under it the `description` in one muted line ending in «…» when it does not fit (a long name ends in «…» too). The whole description is the tooltip. Theme colours only: the background of a secondary button, the secondary button hover background and a focus-colored border under the pointer (the list hover color is too faint on Dark Modern), the focus ring of the theme on keyboard focus |
| Grid | Two columns; one when the card is narrower than two tiles of 180 px (the grid follows the card's own width, not the window's) |
| Order | By name, without regard to case; names that differ only in case by the name |
| Keyboard | Tiles and links are buttons: Tab reaches them, Enter and Space press them; the focus stays where it was when the card is redrawn |
| «Обычный чат» | A link under the grid: a new Claude chat tab with the default agent. Shown in every state of the card, the empty ones too. Disabled while a tile waits — a new tab then would take that tile's agent. When the wrapper is ready it is a launch like a tile's, with a request that names no agent ([A press of the plain chat](#a-press-of-the-plain-chat)); when it is not, the tab just opens. Either way, while its own tab opens the tiles are disabled and the link keeps focus but does nothing, and shows a spinner and «Открываю…» after its text. A chooser closed and opened again meanwhile shows the same |
| Empty | One line instead of the grid, first match wins: the window problem («Расширение Claude Code не установлено или выключено — без него Duet не откроет чат с агентом», «Окно удалённое — обёртка Duet работает только в локальном окне»), «Окно не открыто на проекте Duet», «Нет своих агентов Claude Code», or why the wrapper is not ready («Обёртка Duet не установлена — разверните бэкенд в Duet Host», «Обёртка Duet другой версии: …», «Настройка claudeCode.claudeProcessWrapper пуста, а записать в неё путь к обёртке Duet не удалось», «В claudeCode.claudeProcessWrapper указана другая программа — Duet не может выбрать агента», «Не удалось проверить обёртку Duet: …»). The problems are in the warning colour, the two others muted. Before the first read: «Загружаем агентов…» |
| Follows the disk | The card is read again when a file below `.claude/agents/` changes, when the window's folders, the extensions or the wrapper's readiness change, and on «Обновить». The readiness is checked again when `claudeCode.claudeProcessWrapper` changes and on «Обновить»: a fixed setting brings the tiles back, a broken one hides them with its reason, with no reload |
| Disabled | While a Codex action runs, like every other action of the page |
| History | The recent sessions stay as they were; a note under «Последние сессии» says that opening them is not connected yet |

### A press of a tile

| Behavior | Why it matters |
|----------|----------------|
| A condition not met is the card's line, in the error style, and nothing else happens: the window problem, «Окно не открыто на проекте Duet», «Имя проекта «…» не может быть именем папки запусков чатов», the wrapper not ready (the reasons above), the request cannot be put into the launches folder («Не удалось положить запрос на запуск чата с агентом X: …», and no tab opens) | Without the wrapper the tab would open with the default agent and look as if it worked |
| Then a new chat tab opens; the pressed tile shows a spinner and «Открываю…» in place of its description until the wrapper answers: at most 15 s from the click, plus 2 s when a wrapper took the request at the deadline. The other tiles and the plain-chat link are disabled; the pressed tile keeps the focus. The spinner stands still when the system asks for reduced motion | The chat starts when the tab mounts; the answer comes within seconds |
| Confirmed: the spinner goes, nothing else is shown | The open tab is the result |
| Not launched: a line in the error style «Чат открылся без агента X: <reason>» with the link «Открыть журнал». The reason is «обёртка ответила ошибкой: <the wrapper's reason>», «обёртка не забрала запрос за 15 с», «команда открытия вкладки Claude завершилась ошибкой: <message>» or «запрос на запуск пропал из папки запусков: <message>» | The tab may be open, but with the default agent |
| Unconfirmed: a line in the warning style «Не удалось подтвердить запуск с агентом X» with «Открыть журнал» | The wrapper took the request and did not say how it ended |
| «Открыть журнал» opens `wrapper.log` of the workspace in an editor, or says in a notification that there is none yet | Every launch of Claude in the workspace is logged there |
| The line stays until the next press, the plain chat, or the chooser is closed | One result at a time |
| An outcome while no chooser page is in sight — closed, or hidden behind the new chat tab — is also a notification with the same text and «Открыть журнал» | The outcome is never lost |
| A press while another one waits, or while the plain chat waits, starts nothing, in this page or in a chooser opened during the wait, which shows the same wait | One request at a time per window, and no plain tab opening at the same time |

### A press of the plain chat

| Behavior | Why it matters |
|----------|----------------|
| With the wrapper ready (a local window on a Duet workspace, the setting the Duet launcher), the plain chat puts a request with no agent into the launches folder, opens a new chat tab and waits for the wrapper as a tile does: at most 15 s from the click, plus 2 s when a wrapper took the request at the deadline. The link shows a spinner and «Открываю…»; the tiles are disabled | The Claude extension starts the tab's Claude only after the open command has ended; until that Claude has taken the plain request, a tile pressed would give its agent to the plain tab and leave its own tab without one |
| Confirmed (the wrapper took the request and launched Claude unchanged): the spinner goes, nothing else is shown | The open tab is the result |
| Not launched: a line in the error style «Обычный чат открылся без подтверждения обёртки: <reason>» with «Открыть журнал», the reasons as for a tile; when the open command failed, «Не удалось открыть вкладку Claude: <message>» | The tab may be open, but nothing proves that no other request was taken by it |
| Unconfirmed: a line in the warning style «Не удалось подтвердить запуск обычного чата» with «Открыть журнал» | The wrapper took the request and did not say how it ended |
| The request cannot be put into the launches folder: «Не удалось положить запрос на запуск обычного чата: …», and no tab opens | As for a tile |
| With the wrapper not ready (not installed, another program in the setting, a remote window, not a Duet project), no request: the tab opens, and the link waits only until the open command of the Claude extension ends, at most 15 s. A failure is «Не удалось открыть вкладку Claude: <message>»; a command still running at 15 s is the warning «Команда открытия вкладки Claude не завершилась за 15 с», and the card is free again | No wrapper takes requests then, and a command that never returns must not block the card until a reload |

## Вкладки в заголовке — the title bar (DUE070)

Shown only while the patch stands and the window has a folder; otherwise the title bar is the stock one. Contracts of the patch and the channel: [COMPONENT.md → Title Bar tabs](COMPONENT.md#title-bar-tabs-due070).

| Behavior | Why it matters |
|----------|----------------|
| The bar is neutral grey; on the left only the system buttons, in the middle the tabs, on the right one Layout button with a free strip of about three buttons after it. Everything else of the stock bar is hidden — title, command center, chat and Sign In, navigation, the four layout buttons | The requirement: the bar is the tabs and the Layout button, nothing else |
| One tab per row of «Активная Работа», in its order, with its number: `🤖 1: New Claude Chat`; the own window's tab saturated with white text, the others pastel with dark text; a 3 px line of the active colour under the bar, into which the active tab runs | The windows lie on top of each other with one frame, so a switch of windows looks like a switch of tabs; the colour identity stays, only the saturation changes |
| A click on a tab switches to its window, as a click on the row; a click on the own tab does nothing | One switch, the same in both places |
| A drag reorders, as in Chrome, and the order changes in «Активная Работа» and in the tabs of every window; the numbers follow once it is written | One order per program |
| Too many tabs: they shrink alike, then the end of the order is cut off; the own tab always stays | No scrolling, as in Chrome (D3) |
| The first click on Layout opens a dark popup around the button: left panel on its left, right panel on its right, bottom panel under it; a panel that is on is light on a lit background, one that is off is grey. The three buttons toggle and leave the popup open; the second click on Layout opens the stock Customize Layout; a click outside or Escape closes it. The button never moves, the popup moves nothing | The requirement and the mockup `@DUE070/mockup.png` |

## Future

- Worktree support in ВОРКСПЕЙС
