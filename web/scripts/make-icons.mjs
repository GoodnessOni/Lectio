// Draws the app icons from favicon.svg. Needs Node, puppeteer-core and a Chrome binary:
//   CHROME=/usr/bin/google-chrome node web/scripts/make-icons.mjs
// The PNG files it writes are committed, so this only has to run when the mark changes.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import puppeteer from 'puppeteer-core';

const here = path.dirname(fileURLToPath(import.meta.url));
const web = path.join(here, '..');
const svg = fs.readFileSync(path.join(web, 'favicon.svg'), 'utf8');
// The mark without its rounded square, so each icon can place it on its own full-bleed background.
const mark = svg.match(/<g[\s\S]*<\/g>/)[0];
const BG = '#11110f';

// scale is how much of the square the mark may use. Maskable icons keep to the centre 82 percent.
const jobs = [
  { file: 'icon-192.png', size: 192, scale: 1.0, radius: 0.22 },
  { file: 'icon-512.png', size: 512, scale: 1.0, radius: 0.22 },
  { file: 'icon-maskable-512.png', size: 512, scale: 0.82, radius: 0 },
  { file: 'apple-touch-icon.png', size: 180, scale: 0.96, radius: 0 },
];

const browser = await puppeteer.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', headless: 'new', args: ['--no-sandbox'] });
for (const job of jobs) {
  const page = await browser.newPage();
  await page.setViewport({ width: job.size, height: job.size, deviceScaleFactor: 1 });
  const inner = job.size * job.scale;
  const offset = (job.size - inner) / 2;
  await page.setContent(`<!doctype html><body style="margin:0;background:transparent">
    <svg xmlns="http://www.w3.org/2000/svg" width="${job.size}" height="${job.size}" viewBox="0 0 ${job.size} ${job.size}">
      <rect width="${job.size}" height="${job.size}" rx="${job.size * job.radius}" fill="${BG}"/>
      <svg x="${offset}" y="${offset}" width="${inner}" height="${inner}" viewBox="0 0 64 64">${mark}</svg>
    </svg></body>`);
  await page.screenshot({ path: path.join(web, 'icons', job.file), omitBackground: true });
  await page.close();
}
await browser.close();
console.log('icons written to web/icons');
