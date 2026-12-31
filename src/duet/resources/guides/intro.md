Duet organizes work into registered projects and numbered tickets.

- **Projects and tickets.** Standing context and agreements live in project `INDEX.md` files; units of work live in ticket folders (`work/`, `backlog/`, `archive/`), starting at `<Ticket>/INDEX.md`.
- **Permanent `@addresses`.** A ticket's folder moves when renamed, shelved, or archived, while its number never changes. Use `@addresses` in chat, notes, and links (`@ART042/Plan.md`, `@Studio`, `@Palette.git`, `@Palette.wt-ART042`), and local paths only to read or edit files on this machine.
- **Workspace vs assignment.** A workspace gives context, not orders. Do what the person asks, even when it concerns another ticket or no ticket at all.
- **Orientation.** At session start and after context compaction, run `duet orient` (passing any known `@ticket`, `@project`, or workspace directories, or no arguments for the current directory) and read the listed `INDEX.md` files in order, following their required reading.

Run `duet --help` for commands, `duet guide` for chapters, and `duet <group> <command> --help` before unfamiliar writes.
