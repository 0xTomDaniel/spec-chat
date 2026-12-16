// Criterion: review-state#acceptance-agent-edit-banner
// Criterion: review-state#acceptance-live-text-place
// Criterion: prompt-first-shaping#acceptance-accept-stale
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// The spec page follows the agent's edits to its spec (review-state #live-text, #live-text-place; prompt-first-shaping
// #finish-current): the edited text shows in place within 2 seconds, with no notice and no Reload button, under the
// reader, and Accept spec follows an uncommitted edit within 5 seconds. The QA fixture's live-text, live-text-place, and
// accept-stale collections (tests/fixtures/qa reset.sh + spools.py) on the fixture service (serve.py), in headless
// Chromium; this test edits each collection's spec file as the agent does, while the page is open.
// Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'live-text-'));
// What this test starts, stopped in the finally below whichever step fails, and the server on any exit too.
let server = null;
let browser = null;
const stopServer = () => { if (server) try { process.kill(-server.pid); } catch {} };
process.on('exit', stopServer);
let service = '';
const address = (collection, spec) => `${service}/${collection}/docs/specs/${spec}.spec.html`;
const errors = [];
const open = async (collection, spec, viewport) => {
  const context = await browser.newContext({ viewport });
  const page = await context.newPage();
  page.on('pageerror', e => errors.push(String(e)));
  await page.goto(address(collection, spec));
  // Connected, its compared range shown: the page has rendered and any place it keeps is restored.
  await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
  await page.waitForFunction(() => /^Changes from /.test(document.getElementById('hx-range-copy')?.textContent || ''));
  return { page, close: () => context.close() };
};
// The agent's edit: the spec file rewritten in place, as an agent's editor writes it.
const edit = (collection, spec, change) => {
  const file = join(qaRoot, 'site', collection, `docs/specs/${spec}.spec.html`);
  const before = readFileSync(file, 'utf8');
  const after = change(before);
  assert.notEqual(after, before, 'the edit changes the spec');
  writeFileSync(file, after);
  return Date.now();
};
// Waits for `shown` to hold in the page, at most `within` ms after `since`; the ms it took.
const within = async (page, since, ms, shown, arg) => {
  await page.waitForFunction(shown, arg, { timeout: ms + 2000 });
  const took = Date.now() - since;
  assert.ok(took <= ms, `shown ${took} ms after the edit, within ${ms} ms`);
  return took;
};
// Any notice of the edit and any Reload control the page shows.
const notices = page => page.evaluate(() => ({
  banner: document.querySelectorAll('.hx-banner, #hx-banner').length,
  reload: [...document.querySelectorAll('button, a, [role=button]')].filter(b => b.checkVisibility() && /reload/i.test(b.textContent)).length,
  notice: /updated by agent|newest version/i.test(document.body.innerText),
}));
const NONE = { banner: 0, reload: 0, notice: false };

try {
  const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
  execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
  const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
  service = `http://127.0.0.1:${port}`;
  server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
    stdio: 'ignore', detached: true,
    env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
  });
  const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
  for (;;) {
    try { if ((await fetch(address('live-text', 'report'))).ok) break; } catch {}
    if (Date.now() > deadline) throw new Error('fixture service did not start');
    await new Promise(r => setTimeout(r, 100));
  }
  browser = await chromium.launch();

  // review-state #acceptance-agent-edit-banner: the agent edits the open spec; within 2 s the page shows the edited text,
  // with no notice and no Reload button.
  {
    const { page, close } = await open('live-text', 'report', { width: 1280, height: 800 });
    const totals = 'p[data-anchor="report-totals"]';
    assert.equal(await page.textContent(totals), 'The report page shows totals per week.');
    const since = edit('live-text', 'report', text => text.replace('shows totals per week.', 'shows totals per week and per month.'));
    const took = await within(page, since, 2000, sel => document.querySelector(sel)?.textContent === 'The report page shows totals per week and per month.', totals);
    console.log(`edited text shown ${took} ms after the edit`);
    assert.deepEqual(await notices(page), NONE, 'no notice, no Reload button');
    // a later check of its file brings none either
    await page.waitForRequest(r => r.method() === 'HEAD' && r.url().endsWith('/live-text/docs/specs/report.spec.html'), { timeout: 5000 });
    assert.deepEqual(await notices(page), NONE, 'still no notice, no Reload button');
    assert.equal(await page.locator('.hx-toolbar').count(), 1, 'the chrome stays, once');
    await close();
  }

  // review-state #acceptance-live-text-place: on a desktop, scrolled to a later section; the agent inserts a paragraph
  // above it; that section still shows at the top of the screen at the same offset. A short screen, so the section is
  // well down the page.
  {
    const { page, close } = await open('live-text-place', 'report', { width: 1280, height: 300 });
    const BEHAVIOR = 'section[data-anchor="behavior"]';
    const top = () => page.evaluate(sel => ({
      section: document.querySelector(sel).getBoundingClientRect().top,
      line: document.querySelector('.hx-top-line').getBoundingClientRect().bottom, y: scrollY }), BEHAVIOR);
    // The section 12px above the top line: the reader is a little into it.
    await page.evaluate(sel => { const at = document.querySelector(sel).getBoundingClientRect().top; scrollBy(0, at - document.querySelector('.hx-top-line').getBoundingClientRect().bottom + 12); }, BEHAVIOR);
    await page.waitForFunction(sel => Math.round(document.querySelector('.hx-top-line').getBoundingClientRect().bottom
      - document.querySelector(sel).getBoundingClientRect().top) === 12, BEHAVIOR, { timeout: 5000 });
    const before = await top();
    assert.ok(before.y > 100, 'scrolled to a later section');
    assert.equal(Math.round(before.line - before.section), 12, 'the section at the top of the screen');
    const since = edit('live-text-place', 'report', text => text.replace('<section data-spec-section="behavior"',
      '<p data-anchor="report-scope">The report covers the last eight weeks of every team, its totals per week first.</p>\n\n<section data-spec-section="behavior"'));
    await within(page, since, 2000, () => Boolean(document.querySelector('p[data-anchor="report-scope"]')));
    // the page settles with the section where it was: bounded, then the literal offset asserted below
    await page.waitForFunction(([sel, at]) => Math.round(document.querySelector(sel).getBoundingClientRect().top) === at,
      [BEHAVIOR, Math.round(before.section)], { timeout: 5000 }).catch(() => {});
    const after = await top();
    assert.equal(Math.round(after.section), Math.round(before.section), 'the section still shows at the same offset');
    assert.ok(after.y > before.y, 'the page grew above the reader');
    assert.deepEqual(await notices(page), NONE, 'no notice, no Reload button');
    await close();
  }

  // prompt-first-shaping #acceptance-accept-stale: every thread resolved, no open TBD, the panel open: Accept spec
  // offered; the agent edits the spec without committing; within 5 s no Accept spec, and the note reads Agent is
  // changing this spec.
  {
    const { page, close } = await open('accept-stale', 'later-only', { width: 1280, height: 800 });
    const bar = () => page.evaluate(() => {
      const note = document.getElementById('hx-drafts'), own = note.closest('.hx-handoff');
      return { note: note.checkVisibility() ? note.textContent : null, controls: [...document.querySelectorAll('button')]
        .filter(b => b.checkVisibility() && /Hand off|Next TBD|TBD open|Accept spec/.test(b.textContent)).map(b => (own.contains(b) ? '' : 'elsewhere: ') + b.textContent) };
    });
    await page.click('#hx-dock-open');
    await page.waitForSelector('.hx-panel.open');
    await page.waitForFunction(() => document.getElementById('hx-drafts')?.textContent === 'Ready to accept', null, { timeout: 12000 });
    assert.deepEqual(await bar(), { note: 'Ready to accept', controls: ['Accept spec'] });
    const since = edit('accept-stale', 'later-only', text => text.replace('</article>', '<p data-anchor="filter-edit">The agent edits.</p>\n</article>'));
    const took = await within(page, since, 5000, () => document.getElementById('hx-drafts')?.textContent === 'Agent is changing this spec'
      && ![...document.querySelectorAll('button')].some(b => b.checkVisibility() && b.textContent === 'Accept spec'));
    console.log(`Accept spec held ${took} ms after the edit`);
    assert.deepEqual(await bar(), { note: 'Agent is changing this spec', controls: [] }, 'an uncommitted edit holds Accept spec');
    // The page reads the review and its spec each on its own loop, so the note can come before the text: wait for it.
    await within(page, since, 5000, () => document.querySelectorAll('p[data-anchor="filter-edit"]').length === 1);
    assert.deepEqual(await notices(page), NONE, 'no notice, no Reload button');
    await close();
  }

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  try {
    if (browser) await browser.close();
  } finally { // a close that rejects still stops the server and removes the fixture
    stopServer();
    rmSync(qaRoot, { recursive: true, force: true });
  }
}

console.log('runtime live text tests passed');
