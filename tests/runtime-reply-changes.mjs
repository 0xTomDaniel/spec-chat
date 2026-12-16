// Criterion: review-state#acceptance-reply-changes
// Criterion: review-state#acceptance-reply-changes-go
// Criterion: review-state#acceptance-live-reply
// Criterion: review-state#acceptance-live-done
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// An agent's reply on the spec page (review-state #reply-changes, #reply-changes-shown, #live-agent): opening a thread
// the agent answered after rewriting a paragraph in another section lists that paragraph under the reply, named by its
// section, and highlights it; pressing it brings it into view with the thread open; a later edit removing it leaves it
// listed as removed, leading nowhere. A reply and a done mark the agent writes while the thread is open show within
// 2 seconds. The QA fixture's reply-changes, live-reply, and live-done collections (tests/fixtures/qa reset.sh +
// spools.py) on the fixture service (serve.py), in headless Chromium; the agent's replies are written by its own
// writer, emit-reply.sh, as the review skill says. Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'reply-changes-'));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
const serviceEnv = { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' };
let server = null;
let browser = null;
// Stop the server on any exit, also when a step throws before the finally below.
process.on('exit', () => { try { if (server) process.kill(-server.pid); } catch {} });

const spec = collection => join(qaRoot, 'site', collection, 'docs/specs/report.spec.html');
// The agent's answer, by its own writer, as the review skill says; the time it was written.
const reply = (collection, id, anchor, status, text) => {
  execFileSync('sh', [join(root, 'skill/review-spec/scripts/emit-reply.sh'), spec(collection) + '.review', id, anchor, 'null',
    status, 'no spec change', text], { env: serviceEnv, stdio: 'ignore' });
  return Date.now();
};
// Waits for `shown` to hold in the page, at most `ms` after `since`; the ms it took.
const within = async (page, since, ms, shown, arg) => {
  await page.waitForFunction(shown, arg, { timeout: ms + 2000 });
  const took = Date.now() - since;
  assert.ok(took <= ms, `shown ${took} ms after the reply, within ${ms} ms`);
  return took;
};

try {
  execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
  const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
  const service = `http://127.0.0.1:${port}`;
  server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
    stdio: 'ignore', detached: true, env: serviceEnv });
  const address = collection => `${service}/${collection}/docs/specs/report.spec.html`;
  const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
  for (;;) {
    try { if ((await fetch(address('reply-changes'))).ok) break; } catch {}
    if (Date.now() > deadline) throw new Error('fixture service did not start');
    await new Promise(r => setTimeout(r, 100));
  }

  browser = await chromium.launch();
  const errors = [];
  // The spec page, its first read of the review in, then its one thread opened by its pin.
  const openThread = async (collection, viewport) => {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(collection + ': ' + e));
    await page.goto(address(collection));
    await page.waitForFunction(() => /connected · .* · \d+ threads/.test(document.getElementById('hx-status')?.textContent || ''), null, { timeout: 15000 });
    await page.click('.hx-pin');
    await page.waitForSelector('.hx-panel.open .hx-focused[data-thread]');
    return { page, close: () => context.close() };
  };
  const focused = page => page.evaluate(() => {
    const card = document.querySelector('.hx-focused[data-thread]');
    return card && { thread: card.dataset.thread, bubbles: [...card.querySelectorAll('.hx-bubble .hx-text')].map(t => t.textContent),
      changes: [...card.querySelectorAll('.hx-changes .hx-change')].map(c => ({ text: c.textContent, link: c.matches('a[href]') })),
      receipt: card.querySelector('.hx-receipt')?.textContent ?? null };
  });
  // A block's look: highlighted when its background differs from an unchanged block's, and where it is on screen.
  const SCHEDULE = 'p[data-anchor="export-schedule"]';
  const block = (page, selector) => page.evaluate(([sel, plain]) => {
    const el = document.querySelector(sel);
    const r = el.getBoundingClientRect();
    const top = document.querySelector('.hx-top-line')?.getBoundingClientRect().bottom || 0;
    return { highlighted: getComputedStyle(el).backgroundColor !== getComputedStyle(document.querySelector(plain)).backgroundColor,
      inView: r.top >= top && r.bottom <= innerHeight };
  }, [selector, 'p[data-anchor="story-totals"]']);

  // review-state #acceptance-reply-changes: opening the thread, the reply lists the rewritten paragraph by its section,
  // and the page shows it highlighted. #acceptance-reply-changes-go: on a short screen the paragraph is far below the
  // commented text; pressing it brings it into view, highlighted, with the thread still open.
  {
    const { page, close } = await openThread('reply-changes', { width: 1280, height: 300 });
    const thread = await focused(page);
    assert.deepEqual(thread.bubbles, ['Say how often exports run.', 'Done: exports run weekly or monthly.']);
    assert.deepEqual(thread.changes, [{ text: 'Behavior', link: true }], 'the reply lists the paragraph by its section');
    assert.deepEqual(await block(page, SCHEDULE), { highlighted: true, inView: false }, 'highlighted, far below');
    await page.click('.hx-focused .hx-changes a.hx-change');
    await page.waitForFunction(sel => { const r = document.querySelector(sel).getBoundingClientRect(); return r.top >= 0 && r.bottom <= innerHeight; }, SCHEDULE);
    await page.waitForFunction(sel => { // the smooth scroll settled
      const at = document.querySelector(sel).getBoundingClientRect().top;
      return new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(document.querySelector(sel).getBoundingClientRect().top === at))));
    }, SCHEDULE);
    assert.deepEqual(await block(page, SCHEDULE), { highlighted: true, inView: true }, 'in view, highlighted');
    assert.equal((await focused(page))?.thread, thread.thread, 'the thread still open');
    assert.equal(new URL(page.url()).hash, '', 'the address unchanged');

    // #reply-changes-shown: a later edit removing the passage leaves it listed, as removed, leading nowhere.
    const file = spec('reply-changes');
    const text = readFileSync(file, 'utf8');
    const line = /<p data-anchor="export-schedule"[^\n]*\n/.exec(text)[0];
    writeFileSync(file, text.replace(line, ''));
    await page.waitForFunction(() => document.querySelector('.hx-focused .hx-changes .hx-change')?.textContent === 'Behavior · removed', null, { timeout: 10000 });
    assert.deepEqual((await focused(page)).changes, [{ text: 'Behavior · removed', link: false }]);
    await close();
  }

  // review-state #acceptance-live-reply: thread open; the agent replies; within 2 s the thread shows the reply.
  {
    const { page, close } = await openThread('live-reply', { width: 1280, height: 800 });
    assert.deepEqual((await focused(page)).bubbles, ['Round totals to whole units?']);
    const since = reply('live-reply', 'qa-live', 'report-totals', 'acknowledged', 'Yes: totals round to whole units.');
    const took = await within(page, since, 2000, () => [...document.querySelectorAll('.hx-focused .hx-bubble .hx-text')]
      .some(t => t.textContent === 'Yes: totals round to whole units.'));
    console.log(`reply shown ${took} ms after it was written`);
    await close();
  }

  // review-state #acceptance-live-done: thread open; the agent answers it as done; within 2 s its receipt reads Done.
  {
    const { page, close } = await openThread('live-done', { width: 1280, height: 800 });
    assert.equal((await focused(page)).receipt, 'Sent');
    const since = reply('live-done', 'qa-live', 'report-totals', 'done', 'Done: totals round to whole units.');
    const took = await within(page, since, 2000, () => /^Done\b/.test(document.querySelector('.hx-focused .hx-receipt')?.textContent || ''));
    console.log(`done shown ${took} ms after it was written`);
    await close();
  }

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  try {
    if (browser) await browser.close();
  } finally { // a close that rejects still stops the server and removes the fixture
    try { if (server) process.kill(-server.pid); } catch {}
    rmSync(qaRoot, { recursive: true, force: true });
  }
}

console.log('runtime reply changes tests passed');
