// Criterion: review-state#acceptance-live-text-held
// Criterion: review-state#acceptance-live-text-lands
// Criterion: review-state#acceptance-live-text-thread
// Criterion: prompt-first-shaping#acceptance-accept-follows
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// The spec page following the agent's edits while a reviewer works on it (review-state #live-text-hold,
// #live-text-place; prompt-first-shaping #finish-live): edited text waits while a comment is being placed and lands
// once it is sent; an open thread whose quote the agent rewrites stays open with its change notice; Accept spec follows
// the agent's commit within 5 seconds. The QA fixture's live-text-held, live-text-lands, live-text-thread, and
// accept-follows collections (tests/fixtures/qa reset.sh + spools.py) on the fixture service (serve.py), in headless
// Chromium; this test edits and commits each collection's spec as the agent does, while the page is open.
// Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'live-hold-'));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
let server = null;
let browser = null;
// Stop the server on any exit, also when a step throws before the finally below.
process.on('exit', () => { try { if (server) process.kill(-server.pid); } catch {} });

try {
  execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
  const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
  const service = `http://127.0.0.1:${port}`;
  server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
    stdio: 'ignore', detached: true,
    env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
  });
  const address = (collection, spec) => `${service}/${collection}/docs/specs/${spec}.spec.html`;
  const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
  for (;;) {
    try { if ((await fetch(address('live-text-held', 'report'))).ok) break; } catch {}
    if (Date.now() > deadline) throw new Error('fixture service did not start');
    await new Promise(r => setTimeout(r, 100));
  }

  browser = await chromium.launch();
  const errors = [];
  const DESKTOP = { width: 1280, height: 800 };
  const open = async (collection, spec) => {
    const context = await browser.newContext({ viewport: DESKTOP });
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto(address(collection, spec));
    await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
    await page.waitForFunction(() => /^Changes from /.test(document.getElementById('hx-range-copy')?.textContent || ''));
    return { page, close: () => context.close() };
  };
  const specFile = (collection, spec) => join(qaRoot, 'site', collection, `docs/specs/${spec}.spec.html`);
  // The agent's edit: the spec file rewritten in place, as an agent's editor writes it.
  const edit = (collection, spec, change) => {
    const file = specFile(collection, spec);
    const before = readFileSync(file, 'utf8');
    const after = change(before);
    assert.notEqual(after, before, 'the edit changes the spec');
    writeFileSync(file, after);
    return Date.now();
  };
  // Waits for `shown` to hold in the page, at most `ms` after `since`; the ms it took.
  const within = async (page, since, ms, shown, arg) => {
    await page.waitForFunction(shown, arg, { timeout: ms + 2000 });
    const took = Date.now() - since;
    assert.ok(took <= ms, `shown ${took} ms after, within ${ms} ms`);
    return took;
  };
  // Resolves once the page has checked its spec `count` times and been told the version `version` each time: it has
  // seen the edit that made that version, so what it shows then is what it chose to show.
  const seen = (page, collection, spec, version, count = 2) => new Promise(res => {
    const path = new URL(address(collection, spec)).pathname;
    let heads = 0;
    const on = response => {
      const tag = (response.headers().etag || '').replace(/^W\//, '').replace(/"/g, '');
      if (response.request().method() !== 'HEAD' || new URL(response.url()).pathname !== path || tag !== version) return;
      if (++heads < count) return;
      page.off('response', on);
      res();
    };
    page.on('response', on);
  });
  const versionOf = async (collection, spec) => (await fetch(address(collection, spec), { method: 'HEAD' })).headers.get('etag').replace(/^W\//, '').replace(/"/g, '');

  const TOTALS = 'p[data-anchor="report-totals"]';
  const EXPORT = 'p[data-anchor="report-export"]';
  const SENTENCE = 'The export button downloads a CSV of the current table.';
  const REWRITTEN = 'The export button downloads a CSV of every row in the report.';
  const rewrite = text => text.replace('of the current table.', 'of every row in the report.');

  // review-state #acceptance-live-text-held, then #acceptance-live-text-lands: on a desktop, comment mode, a block
  // clicked, a comment typed and not sent; the agent rewrites another block: it still shows as loaded, the box open on
  // the clicked block. Then the comment is sent: within 2 s the other block shows its rewritten text and the clicked
  // block the comment's pin.
  for (const [collection, send] of [['live-text-held', false], ['live-text-lands', true]]) {
    const { page, close } = await open(collection, 'report');
    await page.click('#hx-mode');
    await page.click(TOTALS);
    await page.fill('.hx-composer textarea', 'Say which weeks the totals cover.');
    edit(collection, 'report', rewrite);
    await seen(page, collection, 'report', await versionOf(collection, 'report'));
    assert.equal(await page.textContent(EXPORT), SENTENCE, 'the other block shows as it loaded');
    assert.equal(await page.locator('.hx-composer textarea').isVisible(), true, 'the comment box stays open');
    assert.equal(await page.inputValue('.hx-composer textarea'), 'Say which weeks the totals cover.', 'with what was typed');
    assert.equal(await page.locator(`${TOTALS} .hx-pin`).count(), 0, 'no pin before the send');
    if (send) {
      await page.click('.hx-composer [data-act=save]');
      const since = Date.now();
      const took = await within(page, since, 2000, ([sel, text, at]) => document.querySelector(sel)?.textContent === text
        && Boolean(document.querySelector(at + ' .hx-pin')), [EXPORT, REWRITTEN, TOTALS]);
      console.log(`held text shown ${took} ms after the send`);
    }
    await close();
  }

  // review-state #acceptance-live-text-thread: the thread on the selected export sentence open; the agent rewrites part
  // of the sentence: the thread is still open with Text changed since this comment and the original quote, and the page
  // shows the rewritten sentence.
  {
    const { page, close } = await open('live-text-thread', 'report');
    await page.click('#hx-dock-open');
    await page.click('#hx-threads .hx-entry:not(.hx-question) .hx-bubble');
    await page.waitForSelector('.hx-focused');
    const focused = () => page.evaluate(() => {
      const thread = document.querySelector('.hx-focused');
      const notice = thread && thread.querySelector('.hx-place-notice');
      return { open: Boolean(thread && thread.checkVisibility()), text: thread ? thread.querySelector('.hx-msg .hx-text')?.textContent : null,
        notice: notice ? notice.textContent : null, quote: notice ? notice.querySelector('.hx-quote')?.textContent : null };
    });
    const before = await focused();
    assert.deepEqual([before.open, before.notice], [true, null], 'the thread open, its quote unchanged');
    const since = edit('live-text-thread', 'report', rewrite);
    // The block's text, its pin aside.
    const sentence = ([sel, text]) => { const el = document.querySelector(sel)?.cloneNode(true); el?.querySelectorAll('.hx-pin').forEach(pin => pin.remove()); return el?.textContent === text; };
    await within(page, since, 2000, sentence, [EXPORT, REWRITTEN]);
    await page.waitForFunction(() => /^Text changed since this comment/.test(document.querySelector('.hx-focused .hx-place-notice')?.textContent || ''), null, { timeout: 5000 });
    const after = await focused();
    assert.equal(after.open, true, 'the thread still open');
    assert.equal(after.text, before.text, 'the same thread');
    assert.equal(after.quote, '\u201c' + SENTENCE + '\u201d', 'the original quote');
    assert.equal(await page.evaluate(sentence, [EXPORT, REWRITTEN]), true, 'the page shows the rewritten sentence');
    await close();
  }

  // prompt-first-shaping #acceptance-accept-follows: every thread resolved, no open TBD, the lane's checkout holding an
  // uncommitted change to the spec, the panel open; the agent commits it; within 5 s Accept spec, note Ready to accept.
  {
    const { page, close } = await open('accept-follows', 'later-only');
    const bar = () => page.evaluate(() => {
      const note = document.getElementById('hx-drafts');
      return { note: note.checkVisibility() ? note.textContent : null, accept: [...document.querySelectorAll('button')]
        .filter(b => b.checkVisibility() && b.textContent === 'Accept spec').length };
    });
    await page.click('#hx-dock-open');
    await page.waitForSelector('.hx-panel.open');
    await page.waitForFunction(() => document.getElementById('hx-drafts')?.textContent === 'Agent is changing this spec', null, { timeout: 12000 });
    assert.deepEqual(await bar(), { note: 'Agent is changing this spec', accept: 0 });
    const checkout = join(qaRoot, 'site', 'accept-follows');
    const git = (...args) => execFileSync('git', ['-C', checkout, ...args], { encoding: 'utf8', env: { ...process.env,
      GIT_CONFIG_GLOBAL: '/dev/null', GIT_CONFIG_NOSYSTEM: '1', GIT_AUTHOR_NAME: 'agent', GIT_AUTHOR_EMAIL: 'agent@example.invalid',
      GIT_COMMITTER_NAME: 'agent', GIT_COMMITTER_EMAIL: 'agent@example.invalid' } });
    assert.notEqual(git('status', '--porcelain'), '', 'the checkout holds the uncommitted change');
    git('commit', '-qam', 'the agent commits its edit');
    const since = Date.now();
    assert.equal(git('status', '--porcelain'), '', 'committed');
    const took = await within(page, since, 5000, () => document.getElementById('hx-drafts')?.textContent === 'Ready to accept'
      && [...document.querySelectorAll('button')].some(b => b.checkVisibility() && b.textContent === 'Accept spec'));
    console.log(`Accept spec offered ${took} ms after the commit`);
    assert.deepEqual(await bar(), { note: 'Ready to accept', accept: 1 });
    await close();
  }

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  try {
    if (browser) await browser.close();
  } finally {
    try { if (server) process.kill(-server.pid); } catch {}
    rmSync(qaRoot, { recursive: true, force: true });
  }
}

console.log('runtime live hold tests passed');
