import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, readdirSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// Jev on the spec page (jev-suggestions #acceptance-neutral, #acceptance-move, #acceptance-move-all): the full runtime on
// the QA fixture's Jev collections (tests/fixtures/qa spools.py JEV_DOWN, MOVED), served by the fixture's serve.py, whose
// Jev fails one question and answers each moved passage's orphan question, in headless Chromium. Needs
// PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'jev-page-'));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
const server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
  stdio: 'ignore', detached: true,
  env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
});
// Stop the server on any exit, also when a step throws before the finally below.
process.on('exit', () => { try { process.kill(-server.pid); } catch {} });
// The service's window, from its start: the review server's own registry check (a git lookup per row) takes 2.3 s at
// most on an idle box and 7.6 s with the box's cores three times oversubscribed, measured; 60 s covers a healthy start
// under any load the box sees, and a start that never comes still fails within it.
const deadline = Date.now() + 60_000;
const base = `http://127.0.0.1:${port}`;
const REPORT = 'docs/specs/report.spec.html';
for (;;) {
  try { if ((await fetch(`${base}/jev-down/${REPORT}`)).ok) break; } catch {}
  if (Date.now() > deadline) throw new Error('qa serve did not start');
  await new Promise(r => setTimeout(r, 100));
}
const JEV = { timeout: 30000 }; // Jev answers in the background; the page reads again while any answer is pending
// The spool's human events of one collection, as stored.
const spoolEvents = collection => {
  const dir = join(qaRoot, 'site', collection, REPORT + '.review', 'human');
  return readdirSync(dir).filter(n => !n.startsWith('.') && n.endsWith('.json')).sort().map(name => JSON.parse(readFileSync(join(dir, name), 'utf8')));
};
// The spool's human events once it holds `count` status events: the page shows a move at once from its outbox, which
// sends each event in order after, so the last status event lands after the page already shows it resolved.
const storedStatuses = async (collection, count) => {
  for (let start = Date.now(); ; await new Promise(r => setTimeout(r, 50))) {
    const events = spoolEvents(collection);
    if (events.filter(e => e.event === 'status').length >= count || Date.now() - start > 10000) return events;
  }
};

const browser = await chromium.launch();
const errors = [];
const open = async collection => {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(collection + ': ' + e));
  await page.goto(`${base}/${collection}/${REPORT}`);
  await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''), null, { timeout: 15000 });
  return page;
};
// The conversation's threads: each one's first message, receipt, and resolved line.
const threads = page => page.evaluate(() => [...document.querySelectorAll('#hx-threads > .hx-entry[data-thread]')].map(entry => ({
  text: entry.querySelector('.hx-msg .hx-text')?.textContent ?? null,
  receipt: entry.querySelector('.hx-receipt')?.textContent ?? null,
  resolved: entry.querySelector(':scope > .hx-resolved-line')?.textContent ?? null,
})));
// A comment sent from comment mode on a block, its receipt Sent: the page's comment controls are available.
const sends = async (page, block, text) => {
  await page.click('#hx-mode');
  await page.click(block);
  await page.fill('.hx-compose textarea', text);
  await page.click('.hx-compose [data-act=save]');
  await page.waitForFunction(text => [...document.querySelectorAll('#hx-threads > .hx-entry[data-thread]')].some(t =>
    t.querySelector('.hx-msg .hx-text')?.textContent === text && t.querySelector('.hx-receipt')?.textContent === 'Sent'), text, { timeout: 5000 });
};
const MOVED_A = 'The totals row stays pinned under the weekly table header.';
const MOVED_B = 'The downloaded file names the week it was exported for.';

try {
  // #acceptance-neutral: Jev and the general LLM both fail jev-down's criterion's coverage question. Its marker's popover
  // shows Jev unavailable, muted, its full sentence shown on hovering the note; the page's comment controls are available.
  let page = await open('jev-down');
  const marker = '[data-anchor="report-print"] .hx-jev-marker:not([data-pending=true])';
  await page.waitForSelector(marker, JEV);
  await page.hover(marker);
  await page.waitForSelector('.hx-jev-pop:not([hidden])');
  const note = '.hx-jev-pop-note[data-group=neutral]';
  const sentence = () => page.evaluate(n => { const s = document.querySelector(n + ' .hx-jev-pop-sentence'); return s && getComputedStyle(s).display !== 'none' ? s.textContent : null; }, note);
  assert.equal(await page.textContent(note + ' .hx-jev-pop-text'), 'Jev unavailable');
  assert.equal(await sentence(), null, 'the sentence hidden until the note is hovered');
  await page.hover(note + ' .hx-jev-pop-text');
  assert.equal(await sentence(), 'Jev could not check which story this criterion verifies', 'its full sentence on hover');
  const muted = await page.evaluate(n => [getComputedStyle(document.querySelector(n + ' .hx-jev-pop-text')).color, getComputedStyle(document.body).color], note);
  assert.notEqual(muted[0], muted[1], 'muted, not the body text color');
  await page.mouse.move(5, 790);
  await sends(page, '[data-anchor="report-totals"]', 'Comment while Jev is unavailable.');
  await page.context().close();

  // #acceptance-move: Jev suggests where the passage of the comment moved; Move comment here under that thread's first
  // message resolves the orphaned thread and sends a comment at that section quoting the original, its receipt Sent.
  page = await open('jev-move');
  await page.click('#hx-dock-open');
  const move = page.locator('#hx-threads button', { hasText: 'Move comment here' });
  await move.waitFor(JEV);
  await move.click();
  await page.waitForFunction(() => [...document.querySelectorAll('#hx-threads > .hx-entry[data-thread]')].some(t => t.querySelector('.hx-receipt')?.textContent === 'Sent'
    && t.querySelector('.hx-msg .hx-text')?.textContent === 'Keep this as it reads.' && !t.querySelector(':scope > .hx-resolved-line')), null, { timeout: 5000 });
  let shown = await threads(page);
  assert.equal(shown.filter(t => t.resolved).length, 1, 'the orphaned thread shows as resolved');
  assert.deepEqual(shown.filter(t => !t.resolved).map(t => [t.text, t.receipt]), [['Keep this as it reads.', 'Sent']], 'the moved comment, sent');
  let events = await storedStatuses('jev-move', 1);
  let moved = events.filter(e => e.event === 'comment' && e.anchorId === 'totals-pinned');
  assert.deepEqual(moved.map(e => e.quote), [MOVED_A], 'at the section it moved to, quoting the original');
  assert.deepEqual(events.filter(e => e.event === 'handoff' && e.events.includes(moved[0].id)).map(e => e.events), [[moved[0].id]], 'sent with its own hand-off');
  assert.deepEqual(events.filter(e => e.event === 'status').map(e => [e.respondsTo, e.status]), [['qa-moved-0', 'resolved']]);
  await page.context().close();

  // #acceptance-move-all: Move all (2) in the conversation: each orphaned thread resolved with a sent comment at its
  // suggested section quoting its original; Mango's thread on the totals criterion unchanged.
  page = await open('jev-move-all');
  await page.click('#hx-dock-open');
  const all = page.locator('#hx-threads button', { hasText: 'Move all (2)' });
  await all.waitFor(JEV);
  await all.click();
  await page.waitForFunction(() => document.querySelectorAll('#hx-threads > .hx-entry[data-thread] > .hx-resolved-line').length === 2, null, { timeout: 5000 });
  await page.waitForFunction(() => [...document.querySelectorAll('#hx-threads .hx-receipt')].filter(r => r.textContent === 'Sent').length >= 3, null, { timeout: 5000 });
  shown = await threads(page);
  assert.deepEqual(shown.filter(t => !t.resolved).map(t => [t.text, t.receipt]).sort(),
    [['Keep this as it reads.', 'Sent'], ['Keep this as it reads.', 'Sent'], ['Round the totals to whole units.', 'Sent']], 'two moved comments sent, the other thread as it was');
  events = await storedStatuses('jev-move-all', 2);
  moved = events.filter(e => e.event === 'comment' && ['totals-pinned', 'export-week'].includes(e.anchorId));
  assert.deepEqual(moved.map(e => [e.anchorId, e.quote]).sort(), [['export-week', MOVED_B], ['totals-pinned', MOVED_A]]);
  for (const comment of moved) assert.deepEqual(events.filter(e => e.event === 'handoff' && e.events.includes(comment.id)).map(e => e.events), [[comment.id]], 'each sent with its own hand-off');
  assert.deepEqual(events.filter(e => e.event === 'status').map(e => [e.respondsTo, e.status]).sort(), [['qa-moved-0', 'resolved'], ['qa-moved-1', 'resolved']], 'no other thread changes');
  await page.context().close();

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  await browser.close();
  try { process.kill(-server.pid); } catch {}
  rmSync(qaRoot, { recursive: true, force: true });
}

console.log('runtime jev page tests passed');
