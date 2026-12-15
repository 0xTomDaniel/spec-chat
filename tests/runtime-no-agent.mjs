// Criterion: host-wake#acceptance-no-provider
// Criterion: host-wake#acceptance-no-watch-box
// Criterion: host-wake#acceptance-no-watch-phone
// Criterion: host-wake#acceptance-no-watch-unregistered
// Criterion: host-wake#acceptance-no-watch-sent
// Criterion: host-wake#acceptance-watch-loop
// Criterion: host-wake#acceptance-watch-loop-sent
import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// The no-agent notice (host-wake #wake-watching, #wake-no-watch, #wake-watch-delivered): on the QA fixture's
// serve-unwatched registry, which has no wake provider, no-watch's page reads the notice in the panel head, a phone's
// status line, and above a comment box, and keeps it with the receipt Sent a minute after a comment; watch-loop's, while
// its owner's waiting loop (review-control.sh yielded) holds the collection, shows no notice, and a comment sent there
// reads handed off, waiting for agent. A review server serving no-owner's folder, with no registered owner, shows the
// notice. In headless Chromium; needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const NOTICE = 'No agent is watching. After you comment, tell the agent in its chat.';
const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'no-agent-'));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
const freePort = () => new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
const boxEnv = { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' };
// Every process this test starts, each its own process group, stopped on any exit, also when a step throws; the
// browser and the state root too, from the reset on (the finally at the end).
const started = [];
const start = (command, args) => {
  const child = spawn(command, args, { stdio: 'ignore', detached: true, env: boxEnv });
  started.push(child);
  return child;
};
const stop = child => { try { process.kill(-child.pid); } catch {} };
process.on('exit', () => started.forEach(stop));
let browser = null;

try {
  execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });

  const unwatchedPort = await freePort();
  start('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve-unwatched/registry.toml'), String(unwatchedPort)]);
  const plainPort = await freePort();
  start('python3', [resolve(root, 'skill/review-spec/assets/review-serve.py'), join(qaRoot, 'site/no-owner/docs'), String(plainPort)]);
  const address = collection => `http://127.0.0.1:${unwatchedPort}/${collection}/docs/specs/report.spec.html`;
  const PLAIN = `http://127.0.0.1:${plainPort}/specs/report.spec.html`;
  const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
  for (const url of [address('no-watch'), PLAIN]) {
    for (;;) {
      try { if ((await fetch(url)).ok) break; } catch {}
      if (Date.now() > deadline) throw new Error('review service did not start: ' + url);
      await new Promise(r => setTimeout(r, 100));
    }
  }

  browser = await chromium.launch();
  const errors = [];
  const DESKTOP = { width: 1280, height: 800 }, PHONE = { width: 390, height: 844 };
  const open = async (url, viewport = DESKTOP) => {
    const context = await browser.newContext({ viewport });
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto(url);
    await page.waitForFunction(() => /^· /.test(document.getElementById('hx-agent')?.textContent || ''));
    return { page, close: () => context.close() };
  };
  const head = page => page.evaluate(() => document.querySelector('.hx-panel-head').textContent);
  const openPanel = async page => { await page.click('#hx-dock-open'); await page.waitForSelector('.hx-panel.open'); };
  const TOTALS = 'p[data-anchor="report-totals"]';
  const send = async (page, text) => {
    await page.click('#hx-mode');
    await page.click(TOTALS);
    await page.fill('.hx-composer textarea', text);
    await page.click('.hx-composer [data-act=save]');
  };
  const receipt = (page, text) => page.evaluate(text => [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')]
    .find(t => t.querySelector(':scope > .hx-msg .hx-text')?.textContent === text)?.querySelector('.hx-receipt')?.textContent ?? null, text);

  // host-wake #acceptance-no-provider: no wake provider, no loop; the panel's head reads the notice.
  {
    const { page, close } = await open(address('no-watch'));
    await openPanel(page);
    await page.waitForFunction(notice => document.querySelector('.hx-panel-head').textContent.includes(notice), NOTICE);
    assert.match(await head(page), /^Conversation \d+ threads? .*· No agent is watching\. After you comment, tell the agent in its chat\./);
    await close();
  }

  // host-wake #acceptance-no-watch-box: on a desktop, comment mode, a block clicked: the comment box shows the notice
  // above its text field.
  {
    const { page, close } = await open(address('no-watch'));
    await page.click('#hx-mode');
    await page.click(TOTALS);
    await page.waitForSelector('.hx-composer textarea');
    const box = await page.evaluate(() => {
      const composer = document.querySelector('.hx-composer'), note = composer.querySelector('.hx-watch-note');
      const field = composer.querySelector('textarea');
      return { text: note && note.checkVisibility() ? note.textContent : null,
        above: note ? note.getBoundingClientRect().bottom <= field.getBoundingClientRect().top : false };
    });
    assert.deepEqual(box, { text: NOTICE, above: true }, 'the notice shows above the comment box text field');
    await close();
  }

  // host-wake #acceptance-no-watch-phone: on a phone, the bottom toolbar's status line reads the notice.
  {
    const { page, close } = await open(address('no-watch'), PHONE);
    await page.waitForFunction(notice => document.getElementById('hx-status').textContent === notice, NOTICE);
    assert.ok(await page.locator('#hx-status').isVisible(), 'the status line shows');
    const fits = await page.evaluate(() => { const s = document.getElementById('hx-status'); return s.scrollWidth <= s.clientWidth; });
    assert.ok(fits, 'the notice shows whole in the status line');
    await close();
  }

  // host-wake #acceptance-no-watch-unregistered: a spec a review server serves with no registered owner.
  {
    const { page, close } = await open(PLAIN);
    await openPanel(page);
    await page.waitForFunction(notice => document.querySelector('.hx-panel-head').textContent.includes(notice), NOTICE);
    await close();
  }

  // host-wake #acceptance-no-watch-sent: a comment sent, a minute with no agent reply: the receipt Sent, and the head
  // still reads the notice, held the whole minute (checked each second, past the 30 s timeout message's moment).
  {
    const { page, close } = await open(address('no-watch'));
    await send(page, 'sent with no agent watching');
    const TEXT = 'sent with no agent watching';
    // Its save lands: the receipt Sent, the notice in the head.
    await page.waitForFunction(([text, notice]) => [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')]
      .find(t => t.querySelector(':scope > .hx-msg .hx-text')?.textContent === text)?.querySelector('.hx-receipt')?.textContent === 'Sent'
      && document.querySelector('.hx-panel-head').textContent.includes(notice), [TEXT, NOTICE]);
    // From then, every change the page makes is checked as it happens: the first that leaves the receipt other than
    // Sent or the head without the notice is kept, and the wait ends on it, or once the minute is over.
    await page.evaluate(([text, notice]) => {
      const now = () => ({ receipt: [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')]
        .find(t => t.querySelector(':scope > .hx-msg .hx-text')?.textContent === text)?.querySelector('.hx-receipt')?.textContent ?? null,
        head: document.querySelector('.hx-panel-head').textContent });
      const held = window.noAgentHeld = { since: Date.now(), broken: null };
      new MutationObserver(() => {
        const seen = now();
        if (!held.broken && (seen.receipt !== 'Sent' || !seen.head.includes(notice))) held.broken = seen;
      }).observe(document.documentElement, { subtree: true, childList: true, characterData: true, attributes: true });
    }, [TEXT, NOTICE]);
    await page.waitForFunction(() => window.noAgentHeld.broken || Date.now() - window.noAgentHeld.since >= 60_000, null, { timeout: 75_000, polling: 1000 });
    assert.equal(await page.evaluate(() => window.noAgentHeld.broken), null, 'receipt Sent and the notice, the whole minute');
    assert.deepEqual({ receipt: await receipt(page, TEXT), notice: (await head(page)).includes(NOTICE) }, { receipt: 'Sent', notice: true }, 'and at its end');
    assert.doesNotMatch(await head(page), /automatic wake did not occur/, 'no timeout message');
    await close();
  }

  // host-wake #acceptance-watch-loop and #acceptance-watch-loop-sent: the owner's waiting loop holds watch-loop's
  // collection, its row's review root and cursor; the head counts its threads with no notice, and a comment sent reads
  // handed off, waiting for agent.
  {
    const loop = start('sh', [resolve(root, 'skill/review-spec/scripts/review-control.sh'), 'yielded', join(qaRoot, 'site/watch-loop/docs'), '.cursor-qa', '600', '3']);
    const events = `http://127.0.0.1:${unwatchedPort}/api/events?dir=${encodeURIComponent('/watch-loop/docs/specs/report.spec.html.review')}`;
    const until = Date.now() + 30_000;
    while ((await fetch(events)).headers.get('X-Spec-Chat-Watching') !== 'yes') { // the loop has taken its claim
      if (Date.now() > until) throw new Error('the waiting loop never held its claim');
      await new Promise(r => setTimeout(r, 100));
    }
    const { page, close } = await open(address('watch-loop'));
    await openPanel(page);
    await page.waitForFunction(() => /^Conversation \d+ threads? .*· /.test(document.querySelector('.hx-panel-head').textContent));
    assert.doesNotMatch(await head(page), /No agent is watching/, 'no notice while the loop watches');
    await send(page, 'sent to the waiting loop');
    await page.waitForFunction(() => document.getElementById('hx-agent').textContent === '· handed off, waiting for agent', null, { timeout: 10_000 });
    assert.doesNotMatch(await head(page), /No agent is watching/, 'no notice for a hand-off the loop took');
    await close();
    stop(loop);
  }

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  try {
    if (browser) await browser.close();
  } finally {
    started.forEach(stop);
    rmSync(qaRoot, { recursive: true, force: true });
  }
}

console.log('runtime no-agent tests passed');
