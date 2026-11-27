/**
 * Addresses of files under the `vscode-file` protocol, through which a VS Code
 * window loads its own files. The window may load from the program folder,
 * the extensions folder, the global storage of the default profile and the
 * workspace storage; for its CSP all of them are `'self'`.
 *
 * Used on both sides of the title bar: the extension builds the `<script>`
 * line of `workbench.html` with it, and the page builds the address of the
 * handshake file. No Node or VS Code imports: the page bundle includes this file.
 */

/** Origin of every page of a VS Code window; the channel accepts no other. */
export const VSCODE_FILE_ORIGIN = 'vscode-file://vscode-app';

/**
 * `vscode-file` address of an absolute path.
 *
 * - Backslashes become forward slashes.
 * - A Windows drive letter becomes `/c:/…`, lower case, the way VS Code writes it.
 * - Every segment is percent-encoded, so a space, `#`, `%` or a non-Latin
 *   letter cannot change the meaning of the address.
 */
export function vscodeFileUrl(absolutePath: string): string {
    let path = absolutePath.replace(/\\/g, '/');
    const drive = /^([a-zA-Z]):(\/|$)/.exec(path);
    if (drive) {
        path = `/${drive[1].toLowerCase()}:${path.slice(2)}`;
    }
    if (!path.startsWith('/')) {
        path = `/${path}`;
    }
    const segments = path.split('/').map((segment, index) =>
        // The drive segment keeps its colon: `c:`
        index === 1 && drive ? segment : encodeURIComponent(segment)
    );
    return VSCODE_FILE_ORIGIN + segments.join('/');
}

/** Join path parts with `/`, whichever separator the first one uses; `vscodeFileUrl` normalizes the rest. */
export function joinPath(base: string, ...parts: string[]): string {
    return [base.replace(/[\\/]+$/, ''), ...parts].join('/');
}
