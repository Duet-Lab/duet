/**
 * Bump version and build release with version in filename.
 * Usage: npm run release [-- --mac|--win|--linux]
 *        node build-release.cjs [--mac|--win|--linux]
 *
 * Creates:
 * - macOS: dist/Duet-{version}.dmg
 * - Windows: dist/Duet-{version}-setup.exe
 * - Linux: dist/Duet-{version}.AppImage
 *
 * On macOS the built DMG is then launched outside the checkout (e2e/packaged-preload.cjs).
 */
const { execSync, execFileSync } = require('child_process');
const fs = require('fs');
const path = require('path');
const { syncLockfileVersion } = require('../../scripts/sync-lockfile-version.cjs');

const packagePath = path.join(__dirname, 'package.json');
const pkg = JSON.parse(fs.readFileSync(packagePath, 'utf8'));

// Bump patch version
const [major, minor, patch] = pkg.version.split('.').map(Number);
const newVersion = `${major}.${minor}.${patch + 1}`;
pkg.version = newVersion;

fs.writeFileSync(packagePath, JSON.stringify(pkg, null, 2) + '\n', 'utf8');
syncLockfileVersion(__dirname, newVersion);
console.log(`Version bumped to ${newVersion} (package.json + root package-lock.json)`);

// Determine platform from args (default: mac)
const args = process.argv.slice(2);
let platform = 'mac';
if (args.includes('--win')) platform = 'win';
else if (args.includes('--linux')) platform = 'linux';

console.log(`Building release for ${platform}...`);
execSync(`npm run build:${platform}`, { stdio: 'inherit', cwd: __dirname });

// Output expected artifact path
const artifacts = {
    mac: `dist/Duet-${newVersion}.dmg`,
    win: `dist/Duet-${newVersion}-setup.exe`,
    linux: `dist/Duet-${newVersion}.AppImage`
};

if (platform === 'mac') {
    execFileSync(process.execPath, [
        path.join(__dirname, 'e2e', 'packaged-preload.cjs'),
        path.join(__dirname, artifacts.mac)
    ], { stdio: 'inherit' });
}

console.log(`\n✅ Release built: ${artifacts[platform]}`);
