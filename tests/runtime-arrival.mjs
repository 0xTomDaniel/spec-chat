import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// Arrival at an anchor (an address naming it, a Jev link on this or another spec, or Go to, which moves the address)
// gets the open-TBD highlight beside the open TBDs, and an arrival on the open page brings the anchor into view. The QA
// fixture's report spec (two open TBDs, export-format and export-name; tests/fixtures/qa reset.sh) on the fixture
// service (serve.py), in headless Chromium. Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'arrival-'));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
let server = null;
let browser = null;
// Stop the server on any exit, also when a step throws before the finally below.
process.on('exit', () => { try { if (server) process.kill(-server.pid); } catch {} });

try {
  execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
  const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
  server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
    stdio: 'ignore', detached: true,
    env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
  });
  const address = `http://127.0.0.1:${port}/qa-fixture/docs/specs/report.spec.html`;
  const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
  for (;;) {
    try { if ((await fetch(address)).ok) break; } catch {}
    if (Date.now() > deadline) throw new Error('fixture service did not start');
    await new Promise(r => setTimeout(r, 100));
  }

  browser = await chromium.launch();
  const errors = [];
  const page = await browser.newPage({ viewport: { width: 1280, height: 400 } });
  page.on('pageerror', e => errors.push(String(e)));
  // The anchors the page shows highlighted, in page order.
  const lit = () => page.evaluate(() => [...document.querySelectorAll('.hx-tbd-open')].map(el => el.dataset.anchor));
  const litBecomes = anchors => page.waitForFunction(want => JSON.stringify([...document.querySelectorAll('.hx-tbd-open')]
    .map(el => el.dataset.anchor)) === want, JSON.stringify(anchors), { timeout: 5000 });
  const OPEN = ['export-format', 'export-name'];

  // A page opened at an address naming an anchor: that anchor highlighted beside the open TBDs.
  await page.goto(address + '#report-totals');
  await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
  await litBecomes(['report-totals', ...OPEN]);
  assert.deepEqual(await lit(), ['report-totals', ...OPEN]);

  // An arrival on the open page (Go to moves the address): the highlight moves to the new anchor, now in view.
  await page.evaluate(() => scrollTo(0, 0));
  await page.goto(address + '#behavior');
  await litBecomes(['behavior', ...OPEN]);
  await page.waitForFunction(() => {
    const r = document.querySelector('[data-anchor="behavior"]').getBoundingClientRect();
    return r.top < innerHeight && r.bottom > 0 && scrollY > 0;
  }, null, { timeout: 5000 });
  assert.deepEqual(await lit(), ['behavior', ...OPEN]);

  // An address naming no anchor: the open TBDs alone.
  await page.goto(address + '#no-such-anchor');
  await litBecomes(OPEN);
  assert.deepEqual(await lit(), OPEN);

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  try {
    if (browser) await browser.close();
  } finally {
    try { if (server) process.kill(-server.pid); } catch {}
    rmSync(qaRoot, { recursive: true, force: true });
  }
}

console.log('runtime arrival tests passed');
