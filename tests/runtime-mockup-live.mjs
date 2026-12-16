// Criterion: mockups#acceptance-agent-edit
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// A drawn mockup page follows the agent's edits to its mockup as a spec page does (mockups #review-banner, review-state
// #live-text): at the step the page shows, both frames show the edited screen within 2 seconds, with no notice and no
// Reload button. The QA fixture's mockup-live-step collection (tests/fixtures/qa reset.sh + spools.py WALKTHROUGHS), whose
// Team panel walks three steps, on the fixture service (serve.py), in headless Chromium; this test edits the mockup file
// as the agent does, while the page is open. Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'mockup-live-'));
// Removed on exit (AGENTS.md, Run all tests), after the server's stop below, which is prepended.
process.on('exit', () => rmSync(qaRoot, { recursive: true, force: true, maxRetries: 5 }));
for (const [signal, code] of [['SIGINT', 130], ['SIGTERM', 143]]) process.on(signal, () => process.exit(code));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'ignore' });
const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
const service = `http://127.0.0.1:${port}`;
const server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
  stdio: 'ignore', detached: true,
  env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
});
process.prependListener('exit', () => { try { process.kill(-server.pid); } catch {} });
const MOCKUP = 'docs/specs/mockups/report-page/04-team-panel.mockup.html';
const address = `${service}/mockup-live-step/${MOCKUP}`;
const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
for (;;) {
  try { if ((await fetch(address)).ok) break; } catch {}
  if (Date.now() > deadline) throw new Error('fixture service did not start');
  await new Promise(r => setTimeout(r, 100));
}

const browser = await chromium.launch();
process.prependListener('exit', () => { try { browser.process()?.kill(); } catch {} });
const errors = [];
try {
  // mockups #acceptance-agent-edit: Team panel at its second step, Team open; the agent edits the mockup; within 2 s both
  // frames show the edited screen at the second step, the step bar showing it pressed, with no notice and no Reload button.
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(String(e)));
  await page.goto(address);
  await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
  await page.click('#hx-steps .hx-step[data-step="team-open"]');
  // Each frame as it shows: the steps it is at, whether its team panel shows, and that panel's first week.
  const frames = () => page.evaluate(() => [...document.querySelectorAll('.hx-mockup-slot')].map(slot => {
    const frame = slot.querySelector('[data-mockup-frame]');
    const panel = frame?.querySelector('.panel');
    return [slot.dataset.viewport, frame?.getAttribute('data-at'), panel && getComputedStyle(panel).visibility, panel?.querySelector('td')?.textContent];
  }));
  const pressed = () => page.evaluate(() => [...document.querySelectorAll('#hx-steps .hx-step[aria-pressed="true"]')].map(b => b.dataset.step));
  await page.waitForFunction(() => [...document.querySelectorAll('.hx-mockup-slot .panel')].every(p => getComputedStyle(p).visibility === 'visible'));
  assert.deepEqual(await frames(), [['desktop', 'totals team-open', 'visible', '2025-W51'], ['phone', 'totals team-open', 'visible', '2025-W51']]);
  assert.deepEqual(await pressed(), ['team-open']);

  // The agent's edit: the mockup file rewritten in place, as an agent's editor writes it.
  const file = join(qaRoot, 'site', 'mockup-live-step', MOCKUP);
  const text = readFileSync(file, 'utf8');
  const edited = text.replaceAll('<td>2025-W51</td>', '<td>Week 51</td>');
  assert.notEqual(edited, text, 'the edit changes the mockup');
  writeFileSync(file, edited);
  const since = Date.now();
  await page.waitForFunction(() => [...document.querySelectorAll('.hx-mockup-slot .panel td')].filter(td => td.textContent === 'Week 51').length === 2,
    null, { timeout: 4000 });
  const took = Date.now() - since;
  console.log(`edited mockup shown ${took} ms after the edit`);
  assert.ok(took <= 2000, `shown ${took} ms after the edit, within 2000 ms`);
  await page.waitForFunction(() => [...document.querySelectorAll('.hx-mockup-slot .panel')].every(p => getComputedStyle(p).visibility === 'visible'));
  assert.deepEqual(await frames(), [['desktop', 'totals team-open', 'visible', 'Week 51'], ['phone', 'totals team-open', 'visible', 'Week 51']],
    'both frames show the edit at the second step');
  assert.deepEqual(await pressed(), ['team-open'], 'the step bar shows the second step pressed');
  assert.equal(new URL(page.url()).searchParams.get('step'), 'team-open');
  assert.deepEqual(await page.evaluate(() => ({
    banner: document.querySelectorAll('.hx-banner, #hx-banner').length,
    reload: [...document.querySelectorAll('button, a, [role=button]')].filter(b => b.checkVisibility() && /reload/i.test(b.textContent)).length,
    notice: /updated by agent/i.test(document.body.innerText),
    frames: document.querySelectorAll('[data-mockup-frame]:not([data-direction])').length,
  })), { banner: 0, reload: 0, notice: false, frames: 2 }, 'no notice, no Reload button, the two frames once');
  await context.close();
  assert.deepEqual(errors, [], 'no page errors');
} finally {
  await browser.close();
  try { process.kill(-server.pid); } catch {}
}

console.log('runtime mockup live tests passed');
