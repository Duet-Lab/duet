import * as path from 'path';
import { isScalar, parseDocument, Scalar, visit } from 'yaml';
import { FileSystem } from '../fs';
import { agentNameProblem } from './launches';

/**
 * The agents of a workspace (DUE069): one per agent file of
 * `<workspace>/.claude/agents/` that Claude Code loads, under the name Claude
 * Code gives it. `icon` is Duet's own field — Claude Code ignores fields it
 * does not know; no icon, no emoji.
 *
 * The file is read the way Claude Code 2.1.332 reads it: the same fence
 * regex, the frontmatter parsed by a YAML 1.2 parser (Claude Code uses
 * `Bun.YAML.parse`, Duet the `yaml` package with the core schema, see `parseYaml`), the same
 * fallback second pass when the first one fails, and the loader's own checks
 * after it. The files are every `*.md` below `.claude/agents/`, subfolders
 * included (`readAgents`). `src/test/unit/fixtures/claude-agent-loading.json` holds what the
 * real Claude Code loaded for each case, and `agents.test.ts` holds this code
 * to it.
 */
export interface Agent {
    /** Absolute path of the agent file. */
    file: string;
    /** The name Claude Code loads the agent under: the value for `--agent`. */
    name: string;
    /** The description as Claude Code reports it: a literal `\n` already turned into a line break. */
    description: string;
    /** The first character (grapheme) of the first line of `icon` when it is text; empty when there is none. */
    icon: string;
    /** Whether `initialPrompt` is text that is not blank: Claude Code sends it at every launch with `--agent`. */
    hasInitialPrompt: boolean;
}

/** `Intl.Segmenter` (ES2022), typed here because the package compiles against the ES2020 library. */
interface GraphemeSegmenter {
    segment(text: string): Iterable<{ segment: string }>;
}
type GraphemeSegmenterClass = new (locale: undefined, options: { granularity: 'grapheme' }) => GraphemeSegmenter;
const graphemes = new ((Intl as unknown as Record<string, GraphemeSegmenterClass>)['Segmenter'])(undefined, { granularity: 'grapheme' });

/**
 * The icon box of a tile holds one emoji: an `icon` of more text (a word,
 * a shortcode such as `:owl:`) keeps only its first user-perceived character,
 * so an emoji of several code points (ZWJ sequence, flag, keycap) stays whole.
 */
export function firstGrapheme(text: string): string {
    for (const { segment } of graphemes.segment(text)) {
        return segment;
    }
    return '';
}

/** A file of `.claude/agents/` that is not shown, and why. */
export interface SkippedAgent {
    file: string;
    reason: string;
}

/**
 * The field with which Duet marks an agent that a renamed or withdrawn prompt
 * left behind (backend, `services/deploy_instructions.py`). The file stays for
 * the chats that already run the agent, so no new chat is offered with it.
 */
const RETIRED_FIELD = 'duet-retired';

/** The largest agent file Claude Code reads; a larger one it skips. It reads the file whole. */
export const AGENT_FILE_MAX_BYTES = 1024 * 1024;

/** The longest name Claude Code takes. */
export const AGENT_NAME_MAX = 256;

/** `<workspace>/.claude/agents`. */
export function agentsFolder(workspacePath: string): string {
    return path.join(workspacePath, '.claude', 'agents');
}

/**
 * Claude Code's frontmatter fence, copied from its code: `---` at the very
 * start, then the shortest text up to the next `---`. The closing `---` need
 * not start a line, so `description: a---b` ends the frontmatter after `a`,
 * and a body line `---` can close a frontmatter that has no fence of its own.
 */
const CLAUDE_FENCE_RE = /^---\s*\n([\s\S]*?)---\s*\n?/;

/** The value characters for which Claude Code's second pass quotes a line, copied from its code. */
const CLAUDE_QUOTE_RE = /[{}[\]*&#!|>%@`]|: /;

/** The error `yaml` throws from `toJS()` when a `<<` value is not a map, an alias of one, or a list of those. */
const BAD_MERGE_SOURCE = 'Merge sources must be maps or map aliases';

/** The merge key: `<<`, plain or quoted. */
const MERGE_KEY = '<<';

/**
 * A YAML 1.2 document as `Bun.YAML.parse` reads it, or a throw on an error:
 *
 * - the core schema with the tags left as text: `!!binary aGk=` and
 *   `!!timestamp 2001-12-14` stay the strings they are written as
 *   (`resolveKnownTags: false`), as for Claude Code;
 * - the last of two equal keys wins;
 * - `<<` merges, quoted too: Bun treats `"<<"` and `'<<'` as a merge key, the
 *   `yaml` package only a plain one, so a quoted key is made plain first;
 * - a `<<` whose value is no map (`<<: hello`, `<<: [hello]`, an empty `<<:`)
 *   does not fail the document: Claude Code loads the agent without it. Then
 *   the document is read again with merging off and the top-level `<<` key
 *   dropped (known difference: the valid merges of such a document are lost
 *   too, see the extension spec, «Agents»).
 */
function parseYaml(text: string): unknown {
    const options = { version: '1.2', schema: 'core', uniqueKeys: false, resolveKnownTags: false, prettyErrors: false } as const;
    const doc = parseDocument(text, { ...options, merge: true });
    if (doc.errors.length > 0) {
        throw doc.errors[0];
    }
    visit(doc, {
        // eslint-disable-next-line @typescript-eslint/naming-convention -- the visitor key `yaml` names
        Pair(_, pair) {
            if (isScalar(pair.key) && pair.key.value === MERGE_KEY && pair.key.type !== Scalar.PLAIN) {
                pair.key.type = Scalar.PLAIN;
            }
        }
    });
    try {
        return doc.toJS();
    } catch (error) {
        if (!(error instanceof Error) || !error.message.includes(BAD_MERGE_SOURCE)) {
            throw error;
        }
    }
    const value: unknown = parseDocument(text, { ...options, merge: false }).toJS();
    if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
        delete (value as Record<string, unknown>)[MERGE_KEY];
    }
    return value;
}

/**
 * Claude Code's second pass, copied from its code: every top-level
 * `key: value` line whose value is not already quoted (or a `[…]` list) and
 * contains one of ``{}[]*&#!|>%@` `` or `: ` gets the value double-quoted,
 * backslashes and quotes escaped; then leading tabs become two spaces each.
 * A comment on such a line becomes part of the value.
 */
function quoteForSecondPass(text: string): string {
    return text.split('\n').map(line => {
        const match = /^([a-zA-Z_-]+):\s+(\S.*)$/.exec(line);
        if (!match) {
            return line;
        }
        const [, key, value] = match;
        if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
            return line;
        }
        if (value.startsWith('[') && value.endsWith(']')) {
            try {
                if (Array.isArray(parseYaml(value))) {
                    return line;
                }
            } catch {
                // not a list: it may be quoted below
            }
        }
        if (CLAUDE_QUOTE_RE.test(value)) {
            return `${key}: "${value.replace(/\\/g, '\\\\').replace(/"/g, '\\"')}"`;
        }
        return line;
    }).join('\n').replace(/^\t+/gm, tabs => '  '.repeat(tabs.length));
}

/** The frontmatter of an agent file as Claude Code reads it, or why it has none. */
export type AgentFrontmatter =
    | { kind: 'fields'; fields: Record<string, unknown> }
    | { kind: 'none'; problem: string };

/**
 * The frontmatter of an agent file, read as Claude Code reads it: BOM dropped,
 * the text between the fences (`CLAUDE_FENCE_RE`) parsed as YAML; when that
 * fails, parsed again after `quoteForSecondPass`. A document that is not a
 * map has no fields.
 */
export function readAgentFrontmatter(text: string): AgentFrontmatter {
    const body = text.charCodeAt(0) === 0xfeff ? text.slice(1) : text;
    const fence = CLAUDE_FENCE_RE.exec(body);
    if (!fence) {
        return { kind: 'none', problem: 'no frontmatter: the file does not start with --- followed later by another ---' };
    }
    const yaml = fence[1] ?? '';
    let value: unknown;
    try {
        value = parseYaml(yaml);
    } catch {
        try {
            value = parseYaml(quoteForSecondPass(yaml));
        } catch (error) {
            const message = error instanceof Error ? error.message.split('\n')[0] : String(error);
            return { kind: 'none', problem: `the frontmatter is not YAML: ${message}` };
        }
    }
    if (value === null || typeof value !== 'object' || Array.isArray(value)) {
        return { kind: 'fields', fields: {} };
    }
    return { kind: 'fields', fields: value as Record<string, unknown> };
}

/** What a YAML value is, for a reason: «a map» only for a plain object, any other object by what it is. */
export function kindOf(value: unknown): string {
    if (value === null || value === undefined) {
        return 'empty';
    }
    if (Array.isArray(value)) {
        return 'a list';
    }
    if (typeof value === 'object') {
        const proto: unknown = Object.getPrototypeOf(value);
        if (proto === Object.prototype || proto === null) {
            return 'a map';
        }
        if (value instanceof Date) {
            return 'a date';
        }
        if (value instanceof Uint8Array) {
            return 'binary data';
        }
        if (value instanceof Map) {
            return 'a map';
        }
        if (value instanceof Set) {
            return 'a set';
        }
        const name = (value as { constructor?: { name?: unknown } }).constructor?.name;
        return typeof name === 'string' && name !== '' ? `an object (${name})` : 'an object';
    }
    if (typeof value === 'boolean') {
        return 'true or false';
    }
    return typeof value === 'number' ? 'a number' : typeof value;
}

/** The hook events Claude Code refuses to find outside `hooks` or in a wrong form there. */
const GUARDED_HOOK_EVENTS = ['PreToolUse', 'PermissionRequest', 'PreSkillShellCommand'];

/**
 * Why Claude Code drops an agent for its hooks, or null — the part of its
 * checks the ground truth shows: a guarded event at the top level that holds
 * anything but an empty list, and a `hooks` that is set but not a map.
 */
function hooksProblem(fields: Record<string, unknown>): string | null {
    for (const event of GUARDED_HOOK_EVENTS) {
        const value = fields[event];
        if (value !== null && value !== undefined && !(Array.isArray(value) && value.length === 0)) {
            return `${event} is declared at the top level of the frontmatter, outside hooks`;
        }
    }
    const hooks = fields.hooks;
    if (hooks && kindOf(hooks) !== 'a map') {
        return `hooks is ${kindOf(hooks)}, not a map of hook events`;
    }
    return null;
}

/**
 * Why Claude Code does not load an agent with these fields, or null: its own
 * checks, in its order — `name` a non-empty string, not starting with `-`, at
 * most 256 characters, no `:` after NFKC (reserved for plugin agents);
 * `description` a non-empty string; the hooks.
 */
export function claudeAgentProblem(fields: Record<string, unknown>): string | null {
    const { name, description } = fields;
    if (!name || typeof name !== 'string') {
        return name === undefined || name === null || name === '' ? 'no name in the frontmatter' : `the name is ${kindOf(name)}, not text`;
    }
    if (name.startsWith('-')) {
        return 'the name starts with -';
    }
    if (name.length > AGENT_NAME_MAX) {
        return `the name is longer than ${AGENT_NAME_MAX} characters`;
    }
    if (name.normalize('NFKC').includes(':')) {
        return 'the name has a colon, reserved for plugin agents';
    }
    if (!description || typeof description !== 'string') {
        return description === undefined || description === null || description === ''
            ? 'no description in the frontmatter'
            : `the description is ${kindOf(description)}, not text`;
    }
    return hooksProblem(fields);
}

/** An agent from the text of one file, or why the file is not shown. */
export function agentOf(file: string, text: string): Agent | SkippedAgent {
    const front = readAgentFrontmatter(text);
    if (front.kind === 'none') {
        return { file, reason: `Claude Code does not load it: ${front.problem}` };
    }
    const { fields } = front;
    const claude = claudeAgentProblem(fields);
    if (claude) {
        return { file, reason: `Claude Code does not load it: ${claude}` };
    }
    if (RETIRED_FIELD in fields) {
        return { file, reason: `Duet retired it: ${RETIRED_FIELD} is in its frontmatter` };
    }
    const name = fields.name as string;
    const problem = agentNameProblem(name);
    if (problem) {
        return { file, reason: `the name ${JSON.stringify(name)} cannot be passed to the wrapper: ${problem}` };
    }
    const { icon, initialPrompt } = fields;
    return {
        file,
        name,
        // Claude Code turns a literal `\n` into a line break after YAML, quoted or not
        description: (fields.description as string).split('\\n').join('\n'),
        icon: typeof icon === 'string' ? firstGrapheme(icon.split('\n')[0].trim()) : '',
        hasInitialPrompt: typeof initialPrompt === 'string' && initialPrompt.trim() !== ''
    };
}

/**
 * Files with the same name: Claude Code loads one of them (the path that sorts
 * last), but the request carries only the name, so neither is shown — a row
 * would promise a file the button cannot choose.
 */
export function withoutDuplicates(agents: readonly Agent[], folder: string): AgentsRead {
    const byName = new Map<string, Agent[]>();
    for (const agent of agents) {
        byName.set(agent.name, [...(byName.get(agent.name) ?? []), agent]);
    }
    const kept: Agent[] = [];
    const skipped: SkippedAgent[] = [];
    for (const group of byName.values()) {
        if (group.length === 1) {
            kept.push(group[0]);
            continue;
        }
        for (const agent of group) {
            const others = group.filter(other => other !== agent).map(other => path.relative(folder, other.file)).sort();
            skipped.push({
                file: agent.file,
                reason: `the name ${agent.name} is also the name of ${others.join(', ')}: Claude Code loads only one of them, the button cannot choose`
            });
        }
    }
    return { agents: kept, skipped };
}

/** Rows in the order of their names, case-insensitively; names that differ only in case by the name, then by file. */
export function sortAgents(agents: readonly Agent[]): Agent[] {
    const key = (agent: Agent) => agent.name.toLowerCase();
    return [...agents].sort((a, b) =>
        key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : a.name < b.name ? -1 : a.name > b.name ? 1 : a.file < b.file ? -1 : a.file > b.file ? 1 : 0);
}

export interface AgentsRead {
    agents: Agent[];
    skipped: SkippedAgent[];
}

const errorText = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** A file of the scan: the path it was reached by, and its real path, which tells two paths of one file apart. */
interface FoundFile {
    file: string;
    real: string;
}

/**
 * The agent files below `folder`, as Claude Code finds them: every `*.md`
 * (the extension in lower case, hidden files too) in the folder and its
 * subfolders, symbolic links followed to files and to folders. Each real
 * folder is read once — the first path to it, `visited` holding the real
 * paths — so a link back up ends there and two links to one folder read it
 * once. The entries of a folder go in the order of their names, a folder's
 * with a separator after it, so the files come in the order of their full
 * paths.
 */
async function findAgentFiles(fs: FileSystem, folder: string, root: boolean, visited: Set<string>,
    files: FoundFile[], skipped: SkippedAgent[]): Promise<void> {
    const unreadable = (error: unknown) => {
        if (!root) {
            skipped.push({ file: folder, reason: `the folder cannot be read: ${errorText(error)}` });
        }
    };
    let entries;
    try {
        const real = await fs.realpath(folder);
        if (visited.has(real)) {
            return;
        }
        visited.add(real);
        entries = await fs.readdir(folder, { withFileTypes: true });
    } catch (error) {
        unreadable(error);
        return;
    }
    const kinds: Array<{ name: string; full: string; isDirectory: boolean; isFile: boolean }> = [];
    for (const entry of entries) {
        const full = path.join(folder, entry.name);
        let isDirectory = entry.isDirectory();
        let isFile = entry.isFile();
        if (typeof entry.isSymbolicLink === 'function' && entry.isSymbolicLink()) {
            try {
                isDirectory = (await fs.stat(full)).isDirectory;
                isFile = !isDirectory;
            } catch (error) {
                if (entry.name.endsWith('.md')) {
                    skipped.push({ file: full, reason: `cannot be read: ${errorText(error)}` });
                }
                continue;
            }
        }
        kinds.push({ name: isDirectory ? entry.name + path.sep : entry.name, full, isDirectory, isFile });
    }
    kinds.sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0));
    for (const { full, isDirectory, isFile } of kinds) {
        if (isDirectory) {
            await findAgentFiles(fs, full, false, visited, files, skipped);
        } else if (isFile && full.endsWith('.md')) {
            try {
                files.push({ file: full, real: await fs.realpath(full) });
            } catch (error) {
                skipped.push({ file: full, reason: `cannot be read: ${errorText(error)}` });
            }
        }
    }
}

/** The files in the order found, each real file once: under the first path that reaches it. */
function eachFileOnce(found: readonly FoundFile[]): string[] {
    const seen = new Set<string>();
    const files: string[] = [];
    for (const { file, real } of found) {
        if (!seen.has(real)) {
            seen.add(real);
            files.push(file);
        }
    }
    return files;
}

/**
 * Read the agents of `<workspace>/.claude/agents/`: every `*.md` in it and its
 * subfolders, each real file once (under the first of its paths), each file
 * whole up to 1 MiB (a larger one Claude Code skips), the rows sorted by name,
 * files that share a name skipped. No folder means no agents.
 */
export async function readAgents(fs: FileSystem, workspacePath: string): Promise<AgentsRead> {
    const folder = agentsFolder(workspacePath);
    const found: FoundFile[] = [];
    const skipped: SkippedAgent[] = [];
    await findAgentFiles(fs, folder, true, new Set<string>(), found, skipped);
    const agents: Agent[] = [];
    for (const file of eachFileOnce(found)) {
        let text: string;
        try {
            const size = (await fs.stat(file)).size;
            if (size > AGENT_FILE_MAX_BYTES) {
                skipped.push({ file, reason: `Claude Code does not load it: the file is larger than ${AGENT_FILE_MAX_BYTES} bytes` });
                continue;
            }
            text = await fs.readFile(file, 'utf8');
        } catch (error) {
            skipped.push({ file, reason: `cannot be read: ${errorText(error)}` });
            continue;
        }
        const read = agentOf(file, text);
        if ('reason' in read) {
            skipped.push(read);
        } else {
            agents.push(read);
        }
    }
    const unique = withoutDuplicates(agents, folder);
    skipped.push(...unique.skipped);
    skipped.sort((a, b) => (a.file < b.file ? -1 : a.file > b.file ? 1 : 0));
    return { agents: sortAgents(unique.agents), skipped };
}
