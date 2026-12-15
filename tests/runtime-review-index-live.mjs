// Criterion: review-index#acceptance-index-live
// Criterion: review-index#acceptance-index-live-find
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// The open review index follows what it lists without a reload (review-index #index-threads-refresh):
// within 5 seconds of a change it shows what a fresh load would, keeping Find's text, an open Settled, the reader's
// scroll place, and keyboard focus. In headless Chromium: the QA fixture's review service, as qa.toml declares it
// (QA-7: one thread the agent answered as done), where a second browser resolves QA-7's thread on its spec page; and a
// lanes service the lane command (review-host.py register) starts and joins over the fixture's checkouts: QA-11 and
// QA-12 as on review-sections, and the main collection settled, where another lane registers a new spec.
// Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const host = resolve(root, 'skill/review-spec/scripts/review-host.py');
const qaRoot = mkdtempSync(join(tmpdir(), 'review-index-live-'));
const lanesState = join(qaRoot, 'lanes');
const LATER = 'docs/specs/later-only.spec.html';
const freePort = () => new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
const isolated = { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' };
const servers = [];
let hostStarted = false;
let stopped = false;
// Stops every server this test started: the fixture service's process group and the lanes service, by its command.
const stop = () => {
  if (stopped) return;
  stopped = true;
  for (const server of servers) try { process.kill(-server.pid); } catch {}
  if (hostStarted) try { execFileSync('python3', [host, 'stop', '--state-dir', lanesState], { env: isolated, stdio: 'ignore' }); } catch {}
};
// Also on an exit before the finally below runs.
process.on('exit', stop);
let browser;
let lanesPort;
let review;
let lanes;
// A lane's registration, as the lane command makes it: `specs` of the fixture collection `collection` under `slug`,
// on the lanes service, started by the first and joined by every later one.
const register = (slug, collection, specs) => {
  const checkout = join(qaRoot, 'site', collection);
  const base = execFileSync('git', ['-C', checkout, 'rev-list', '--max-parents=0', 'HEAD'], { encoding: 'utf8' }).trim();
  hostStarted = true;
  execFileSync('python3', [host, 'register', '--state-dir', lanesState, '--owner', 'qa', '--slug', slug,
    ...specs.flatMap(spec => ['--resource', `qa-live=${checkout}:docs/specs/${spec}.spec.html@${base}`])],
  { env: { ...isolated, SPEC_CHAT_APPROVED_INGRESS_PORTS: String(lanesPort) }, stdio: 'ignore' });
};

try {
  execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
  const reviewPort = await freePort();
  lanesPort = await freePort();
  servers.push(spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(reviewPort)],
    { stdio: 'ignore', detached: true, env: isolated }));
  review = `http://127.0.0.1:${reviewPort}`;
  lanes = `http://127.0.0.1:${lanesPort}`;
  register('qa-11', 'qa-11', ['report']);
  register('qa-12', 'qa-12', ['later-only']);
  register('main', 'main', ['report', 'later-only', 'onboarding', 'one-open']);
  // The fixture service's registry check under load (runtime-review-index.mjs).
  const deadline = Date.now() + 60_000;
  for (const ready of [`${review}/qa-7/${LATER}`, `${lanes}/qa-12/${LATER}`]) {
    for (;;) {
      try { if ((await fetch(ready)).ok) break; } catch {}
      if (Date.now() > deadline) throw new Error('service did not start: ' + ready);
      await new Promise(r => setTimeout(r, 100));
    }
  }
  browser = await chromium.launch();
} catch (error) {
  await browser?.close().catch(() => {});
  stop();
  rmSync(qaRoot, { recursive: true, force: true });
  throw error;
}
const errors = [];
const open = async (url, viewport = { width: 1280, height: 600 }) => {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(url + ': ' + e));
  await page.goto(url);
  return page;
};
// The one page load a reload would replace: a mark the page holds until it loads again.
const markLoad = page => page.evaluate(() => { window.indexLoad = 'first'; });
const sameLoad = page => page.evaluate(() => window.indexLoad === 'first');

try {
  // #acceptance-index-live: the first reviewer's index, Settled opened, scrolled to the QA-7 lane, its title focused by
  // keyboard; the second resolves QA-7's one thread on its spec page. Within 5 s the row reads 1 resolved, no open.
  {
    const index = await open(`${review}/`);
    await markLoad(index);
    const row = 'section.lane[aria-label="QA-7"] li.spec';
    const meta = () => index.evaluate(selector => document.querySelector(selector + ' .meta')?.textContent ?? null, row);
    assert.equal(await meta(), '1 open · Changed', 'QA-7 holds its one open thread');
    await index.click('details.settled summary');
    // The reader's place: QA-7's row a third of the way down the screen, and keyboard focus on its title.
    await index.evaluate(selector => {
      const top = document.querySelector(selector).getBoundingClientRect().top + scrollY;
      scrollTo(0, top - innerHeight / 3);
    }, row);
    await index.focus(row + ' a.title');
    const place = () => index.evaluate(selector => ({
      top: Math.round(document.querySelector(selector).getBoundingClientRect().top),
      focus: document.activeElement.closest('section.lane')?.getAttribute('aria-label') + ' ' + document.activeElement.textContent,
      settled: document.querySelector('details.settled').open,
    }), row);
    const before = await place();
    assert.ok(before.top > 100, `QA-7's row sits down the screen (${before.top}px)`);
    assert.deepEqual([before.focus, before.settled], ['QA-7 Report filters', true]);

    const spec = await open(`${review}/qa-7/${LATER}`);
    await spec.waitForFunction(() => /connected · .* · \d+ threads/.test(document.getElementById('hx-status')?.textContent || ''), null, { timeout: 15000 });
    await spec.click('#hx-dock-open');
    await spec.waitForSelector('.hx-panel.open #hx-threads');
    await spec.click('#hx-threads [data-act=resolve]');
    const resolved = Date.now();
    await spec.waitForSelector('#hx-threads .hx-resolved-line', { timeout: 5000 });
    await index.waitForFunction(selector => document.querySelector(selector + ' .meta')?.textContent === '1 resolved · Changed', row,
      { timeout: Math.max(1, resolved + 5000 - Date.now()) });
    const took = Date.now() - resolved;
    assert.ok(took <= 5000, `the index follows the resolve within 5 s (${took} ms)`);
    assert.ok(await sameLoad(index), 'the index followed with no reload');
    assert.deepEqual(await place(), before, 'scroll place, focus, and the open Settled kept');
    console.log(`index follows a resolve: ${took} ms`);
  }

  // #acceptance-index-live-find: Find holds QA-12's key; another lane, QA-20, registers a new spec. The index takes it
  // in, Find still holds the key, its field keeps focus, and only QA-12 shows; emptying Find shows QA-20 too.
  {
    const index = await open(`${lanes}/`, { width: 1280, height: 400 });
    await markLoad(index);
    await index.fill('.ui-find input', 'qa-12');
    const found = () => index.evaluate(() => ({
      field: document.querySelector('.ui-find input').value,
      focused: document.activeElement === document.querySelector('.ui-find input'),
      lanes: [...document.querySelectorAll('section.lane')].filter(lane => lane.checkVisibility()).map(lane => lane.getAttribute('aria-label')),
      rows: [...document.querySelectorAll('li.spec')].filter(li => li.checkVisibility())
        .map(li => (li.closest('section.lane')?.getAttribute('aria-label') || 'Settled') + ' ' + li.querySelector('.title').textContent),
    }));
    assert.deepEqual(await found(), { field: 'qa-12', focused: true, lanes: ['QA-12'], rows: ['QA-12 Report filters'] });
    // Another lane, QA-20, registers the main collection's Report filters through the lane command.
    register('qa-20', 'main', ['later-only']);
    const registered = Date.now();
    await index.waitForSelector('section.lane[aria-label="QA-20"]', { state: 'attached', timeout: 5000 });
    console.log(`index takes in a new lane: ${Date.now() - registered} ms`);
    assert.deepEqual(await found(), { field: 'qa-12', focused: true, lanes: ['QA-12'], rows: ['QA-12 Report filters'] },
      'Find still holds the key and only its lane shows');
    assert.ok(await sameLoad(index), 'the index followed with no reload');
    await index.press('.ui-find input', 'Escape');
    assert.deepEqual((await found()).lanes, ['QA-11', 'QA-20', 'QA-12'], 'emptied, Find shows every lane, the new one too');
    // Typed again, Find filters the rows the index took in.
    await index.fill('.ui-find input', 'qa-20');
    assert.deepEqual((await found()).rows, ['QA-20 Report filters']);

    // The reader's place: with Settled open and its last row on screen, a new lane, QA-22, lands under Needs you above
    // it; that row stays where it was on the screen, Settled stays open.
    await index.press('.ui-find input', 'Escape');
    await index.click('details.settled summary');
    await index.evaluate(() => scrollTo(0, document.documentElement.scrollHeight));
    const last = 'details.settled li.spec:last-child';
    const top = () => index.evaluate(selector => Math.round(document.querySelector(selector).getBoundingClientRect().top), last);
    const before = await top();
    assert.ok(await index.evaluate(() => scrollY > 0), 'the index is scrolled');
    register('qa-22', 'main', ['later-only']);
    await index.waitForSelector('section.lane[aria-label="QA-22"]', { state: 'attached', timeout: 5000 });
    assert.equal(await top(), before, 'the row on screen stays where it was');
    assert.ok(await index.evaluate(() => document.querySelector('details.settled').open), 'Settled stays open');
    assert.ok(await sameLoad(index), 'the index followed with no reload');
  }

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  await browser.close().catch(() => {});
  stop();
  rmSync(qaRoot, { recursive: true, force: true });
}
console.log('ok runtime review index live');
