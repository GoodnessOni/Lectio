// Writes the version into web/sw.js. The version is a hash of every file the service worker keeps, so
// it changes exactly when one of them changes. Run it after changing any listed file:
//   node web/scripts/stamp-sw.mjs          write the new version
//   node web/scripts/stamp-sw.mjs --check  exit 1 when the version is out of date (used by the tests)
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const web = path.join(path.dirname(fileURLToPath(import.meta.url)), '..');

export function readPrecache(source) {
  const block = source.match(/\/\/ PRECACHE-BEGIN\s*([\s\S]*?)\/\/ PRECACHE-END/);
  if (!block) throw new Error('sw.js has no PRECACHE block');
  return [...block[1].matchAll(/'(\/[^']*)'/g)].map((match) => match[1]);
}

// '/' is the page, which is the file index.html.
export const fileFor = (urlPath) => (urlPath === '/' ? '/index.html' : urlPath);

export function computeVersion(files, root = web) {
  const hash = crypto.createHash('sha256');
  for (const file of [...files].map(fileFor).sort()) {
    hash.update(file + '\0');
    hash.update(fs.readFileSync(path.join(root, file)));
    hash.update('\0');
  }
  return hash.digest('hex').slice(0, 12);
}

export function stamp({ root = web, write = true } = {}) {
  const file = path.join(root, 'sw.js');
  const source = fs.readFileSync(file, 'utf8');
  const version = computeVersion(readPrecache(source), root);
  const current = source.match(/const VERSION = '([^']*)';/)?.[1];
  if (write && current !== version) fs.writeFileSync(file, source.replace(/const VERSION = '[^']*';/, `const VERSION = '${version}';`));
  return { version, current, upToDate: current === version };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const check = process.argv.includes('--check');
  const result = stamp({ write: !check });
  if (check && !result.upToDate) { console.error(`sw.js version is ${result.current}, expected ${result.version}. Run node web/scripts/stamp-sw.mjs`); process.exit(1); }
  console.log(check ? `sw.js version ${result.version} is up to date` : `sw.js version ${result.version}`);
}
