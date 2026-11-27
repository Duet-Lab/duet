const esbuild = require("esbuild");

const production = process.argv.includes('--production');
const watch = process.argv.includes('--watch');

/**
 * @type {import('esbuild').Plugin}
 */
const esbuildProblemMatcherPlugin = {
    name: 'esbuild-problem-matcher',

    setup(build) {
        build.onStart(() => {
            console.log('[watch] build started');
        });
        build.onEnd((result) => {
            result.errors.forEach(({ text, location }) => {
                console.error(`✘ [ERROR] ${text}`);
                console.error(`    ${location.file}:${location.line}:${location.column}:`);
            });
            console.log('[watch] build finished');
        });
    },
};

async function main() {
    // Common build options
    const commonOptions = {
        bundle: true,
        format: 'cjs',
        minify: production,
        sourcemap: !production,
        sourcesContent: false,
        platform: 'node',
        logLevel: 'silent',
        plugins: [esbuildProblemMatcherPlugin],
    };

    // Extension build
    const extCtx = await esbuild.context({
        ...commonOptions,
        entryPoints: ['src/vscode/extension.ts'],
        outfile: 'dist/extension.js',
        // `ws` reaches for these optional native helpers and works without them
        external: ['vscode', 'bufferutil', 'utf-8-validate'],
    });

    // The title bar page runs in the window's page, not in Node: ES modules for the browser.
    // The loader needs `import.meta.url`; each entry is one self-contained file
    const pageCtx = await esbuild.context({
        ...commonOptions,
        format: 'esm',
        platform: 'browser',
        target: 'chrome120',
        sourcemap: false,
        entryPoints: { loader: 'src/page/loader.ts', titlebar: 'src/page/titlebar.ts' },
        outdir: 'dist/page',
    });

    const contexts = [extCtx, pageCtx];
    if (watch) {
        await Promise.all(contexts.map(ctx => ctx.watch()));
    } else {
        await Promise.all(contexts.map(ctx => ctx.rebuild()));
        await Promise.all(contexts.map(ctx => ctx.dispose()));
    }
}

main().catch(e => {
    console.error(e);
    process.exit(1);
});
