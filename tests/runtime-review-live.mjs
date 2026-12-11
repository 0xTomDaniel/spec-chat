import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';
import { listed } from './fixtures/listed.mjs';

// Shared review state between reviewers' pages (review-state #live, #offline, #model-fields,
// #model-author-shown, #model-edit-history, #acceptance-local-file; jev-suggestions #acceptance-neutral-off): the full
// runtime on the QA fixture's report spec, served by the real review-serve.py, and opened as a plain file, in headless
// Chromium with one browser context per reviewer.
// Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const repo = mkdtempSync(join(tmpdir(), 'review-live-'));
const specs = join(repo, 'docs/specs');
cpSync(resolve(root, 'tests/fixtures/qa/head/docs/specs'), specs, { recursive: true });
cpSync(resolve(root, 'docs/specs/.viz'), join(specs, '.viz'), { recursive: true });
cpSync(resolve(root, 'docs/specs/.style'), join(specs, '.style'), { recursive: true });
const git = (...args) => execFileSync('git', ['-C', repo, ...args], { env: { ...process.env, GIT_CONFIG_GLOBAL: '/dev/null', GIT_AUTHOR_NAME: 't', GIT_AUTHOR_EMAIL: 't@x', GIT_COMMITTER_NAME: 't', GIT_COMMITTER_EMAIL: 't@x' } });
git('init', '-q', '-b', 'main');
git('add', '-A');
git('commit', '-qm', 'fixture');
const human = join(specs, 'report.spec.html.review/human');
const spoolFiles = () => { try { return readdirSync(human).filter(n => !n.startsWith('.') && n.endsWith('.json')).sort(); } catch { return []; } };
const spoolEvents = () => spoolFiles().map(name => ({ name, body: JSON.parse(readFileSync(join(human, name), 'utf8')) }));

const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
const server = spawn('python3', [resolve(root, 'skill/review-spec/assets/review-serve.py'), join(repo, 'docs'), String(port)], {
  stdio: 'ignore', env: { ...process.env, HOME: join(repo, '.home'), XDG_STATE_HOME: join(repo, '.state'), XDG_CONFIG_HOME: join(repo, '.config'), HERDR_SOCKET_PATH: '' },
});
// Stop the server on any exit, also when a step throws before the finally below.
let plainServer = null, plainFolder = null; // review-service #acceptance-local-server's own server
process.on('exit', () => { server.kill(); if (plainServer) plainServer.kill(); });
// The server's window, from its start: the QA fixture tests' 60 s (runtime-review-index.mjs, measured there), which a
// start on this one folder reaches under any load the box sees; a start that never comes still fails within it.
const deadline = Date.now() + 60_000;
const URL = `http://127.0.0.1:${port}/specs/report.spec.html`;
for (;;) {
  try { if ((await fetch(URL)).ok) break; } catch {}
  if (Date.now() > deadline) throw new Error('review-serve did not start');
  await new Promise(r => setTimeout(r, 100));
}
const TOTALS = 'p[data-anchor="report-totals"]';
const EXPORT = 'p[data-anchor="report-export"]';
const LIVE = { timeout: 2500 }; // #acceptance-live-comment: within 2 seconds, plus one poll's slack

const browser = await chromium.launch();
const errors = [];
const reviewer = async (preset = null) => {
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  if (preset) await context.addInitScript(v => localStorage.setItem('spec-chat:reviewer', v), JSON.stringify(preset));
  const open = async () => {
    const page = await context.newPage();
    page.on('pageerror', e => errors.push(String(e)));
    await page.goto(URL);
    await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
    return page;
  };
  return { context, page: await open(), open };
};
const comment = async (page, selector, text) => {
  await page.click('#hx-mode');
  await page.click(selector);
  await page.fill('.hx-composer textarea', text);
  await page.click('.hx-composer [data-act=save]');
};
// The conversation's threads (threads #stream): each one's receipt, its shown messages with their authors, and, while
// it shows focused, its edit history.
const threadsOf = page => page.evaluate(() => [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')].map(t => ({
  status: t.querySelector('.hx-receipt')?.textContent,
  messages: [...t.querySelectorAll(':scope > .hx-msg')].map(m => ({ who: m.querySelector('.hx-who')?.textContent, text: m.querySelector('.hx-text')?.textContent })),
  history: [...document.querySelectorAll('.hx-focused[data-thread="' + t.dataset.thread + '"] .hx-history li')].map(li => li.textContent),
})));
const byText = (threads, text) => threads.filter(t => t.messages[0]?.text === text);
const waitThread = (page, text, extra = 'true') => page.waitForFunction(([text, extra]) =>
  [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')].some(t => { const m = t.querySelector(':scope > .hx-msg'); return m && m.querySelector('.hx-text')?.textContent === text && eval(extra); }), [text, extra], LIVE);

try {
  const a = await reviewer();
  const b = await reviewer();

  // #acceptance-no-presence: before anyone saves, no list of viewers and no other reviewer's selection.
  const presence = await b.page.evaluate(() => Boolean(/view(ing|ers)|online now|cursor/i.test(document.querySelector('.hx-panel, .hx-toolbar')?.textContent || '') || document.querySelectorAll('[class*=presence],[class*=cursor-]').length));
  assert.equal(presence, false, 'no presence surface');
  // jev-suggestions #acceptance-neutral-off: this box holds no Jev key (its state is the test's own): one Jev off note,
  // and the comment controls stay available, as the comments sent below show.
  await b.page.waitForSelector('.hx-jev-note', { timeout: 5000 });
  assert.deepEqual(await b.page.evaluate(() => [...document.querySelectorAll('.hx-jev-note')].map(n => n.textContent)), ['Jev off'], 'one Jev off note');
  assert.equal(await b.page.isEnabled('#hx-mode'), true, 'comment mode available');

  // #acceptance-live-comment and #model-fields
  await comment(a.page, TOTALS, 'first from A');
  await waitThread(b.page, 'first from A');
  const [stored] = spoolEvents();
  const nameA = stored.body.author;
  assert.match(stored.name, /^\d{19}-comment-[A-Za-z0-9]+\.json$/, 'the page names the file');
  assert.ok(nameA && stored.body.browser, 'a human event carries browser and author');
  const shown = Buffer.from(await (await fetch(URL)).arrayBuffer()); // the served body (review-service #index-http-caching)
  assert.equal(stored.body.version, createHash('sha256').update(shown).digest('hex'), 'version is the shown spec hash');
  assert.deepEqual(byText(await threadsOf(b.page), 'first from A').map(t => t.messages[0].who), [nameA], "B's page shows A's fruit name");

  // #acceptance-name: no prompt; after reload, a reply A sends in that comment's thread, and A's next comment, show the
  // same fruit.
  await a.page.close();
  a.page = await a.open();
  assert.equal(await a.page.locator('input:visible, [role=dialog]:visible').count(), 0, 'no name prompt');
  await a.page.click('#hx-dock-open');
  await a.page.locator('#hx-threads .hx-entry', { hasText: 'first from A' }).locator('.hx-bubble').first().click();
  await a.page.fill('.hx-focused textarea', 'reply from A');
  await a.page.click('.hx-focused [data-act=save]');
  await a.page.waitForFunction(() => [...document.querySelectorAll('.hx-focused .hx-msg')].map(m => m.querySelector('.hx-text')?.textContent).includes('reply from A'), null, LIVE);
  // One author's run of messages is headed once by its name (threads #stream): both under that one fruit.
  assert.deepEqual(await a.page.evaluate(() => [...document.querySelectorAll('.hx-focused .hx-msg')].map(m => [m.querySelector('.hx-who')?.firstChild?.textContent ?? null, m.querySelector('.hx-text').textContent])),
    [[nameA, 'first from A'], [null, 'reply from A']], 'comment and reply under the same fruit');
  await a.page.click('.hx-focused [data-act=back]');
  await a.page.waitForSelector('.hx-focused', { state: 'detached' });
  await comment(a.page, EXPORT, 'second from A');
  await waitThread(a.page, 'second from A');
  const both = await listed(spoolEvents, events => events.some(e => e.body.text === 'second from A'), 'the second comment');
  assert.equal(new Set(both.map(e => e.body.author)).size, 1, 'one fruit for this browser across reloads');
  assert.equal(new Set(both.map(e => e.body.browser)).size, 1);
  assert.deepEqual(both.filter(e => e.body.text === 'reply from A').map(e => [e.body.event, e.body.author]), [['reply', nameA]], 'the reply under the same fruit');

  // #acceptance-handoff-own: a comment sent is pending at once, with its own hand-off listing it alone (#live-handoff);
  // the review panel shows no Hand off button.
  for (const page of [a.page, b.page]) {
    for (const text of ['first from A', 'second from A']) await waitThread(page, text, "t.querySelector('.hx-receipt').textContent === 'Sent'");
  }
  assert.equal(await a.page.evaluate(() => document.querySelector('.hx-panel').classList.contains('open')), true, 'the panel is open');
  assert.equal(await a.page.evaluate(() => [...document.querySelectorAll('.hx-panel button')].some(b => b.checkVisibility() && /hand off/i.test(b.textContent))), false, 'no Hand off button');
  // The page shows Sent from its outbox, which posts each message's hand-off after it: read once each one is stored.
  const handed = await listed(spoolEvents, events => events.filter(e => ['comment', 'reply'].includes(e.body.event))
    .every(m => events.some(e => e.body.event === 'handoff' && e.body.events.includes(m.body.id))), 'each message\'s hand-off');
  const sentIds = handed.filter(e => ['comment', 'reply'].includes(e.body.event)).map(e => e.body.id);
  assert.deepEqual(handed.filter(e => e.body.event === 'handoff').map(e => e.body.events), sentIds.map(id => [id]), 'one hand-off per comment, listing it');

  // #acceptance-handoff-own-other: B types a comment on another block without sending it; A's page shows no thread of B's.
  await b.page.click('#hx-mode');
  await b.page.click(EXPORT);
  await b.page.fill('.hx-composer textarea', 'typed by B');
  await a.page.waitForTimeout(LIVE.timeout);
  assert.deepEqual(byText(await threadsOf(a.page), 'typed by B'), [], "B's typed text is no thread on A's page");
  assert.equal(spoolEvents().filter(e => e.body.text === 'typed by B').length, 0, 'typed text is no event');
  await b.page.click('.hx-composer [data-act=cancel]');

  // #acceptance-edit-race: both edit A's pending message in its focused thread; the later save shows; history lists both.
  for (const page of [a.page, b.page]) {
    await page.locator('#hx-threads .hx-entry', { hasText: 'second from A' }).locator('.hx-bubble').click();
    await page.click('.hx-focused [data-act=edit]');
  }
  for (const [page, text] of [[a.page, 'edit by A'], [b.page, 'edit by B']]) {
    await page.fill('.hx-focused .hx-composer textarea', text);
    await page.click('.hx-focused .hx-composer [data-act=save]');
    await page.waitForTimeout(20);
  }
  for (const page of [a.page, b.page]) {
    await waitThread(page, 'edit by B', "document.querySelectorAll('.hx-focused[data-thread=\"' + t.dataset.thread + '\"] .hx-history li').length === 2");
    const [raced] = byText(await threadsOf(page), 'edit by B');
    assert.equal(raced.messages.length, 1);
    assert.equal(raced.history.length, 2);
    assert.equal(raced.history[0], nameA + ' edit by A');
    const nameB = spoolEvents().find(e => e.body.text === 'edit by B').body.author;
    assert.equal(raced.history[1], (nameB === nameA ? nameA + ' 2' : nameB) + ' edit by B', "B's edit shows B's name");
  }

  // #acceptance-lost-response: the first response is lost; the resend stores nothing new.
  let dropped = false;
  await a.page.route('**/api/events?*name=*', async route => {
    if (dropped) return route.continue();
    dropped = true;
    await route.fetch();
    await route.abort('failed');
  });
  await comment(a.page, TOTALS, 'lost response');
  await a.page.waitForFunction(() => localStorage.getItem('spec-chat:outbox:specs/report.spec.html.review') === '[]', null, { timeout: 5000 });
  await a.page.unroute('**/api/events?*name=*');
  assert.ok(dropped);
  assert.equal(spoolEvents().filter(e => e.body.text === 'lost response').length, 1, 'stored once');
  for (const page of [a.page, b.page]) {
    await waitThread(page, 'lost response');
    assert.equal(byText(await threadsOf(page), 'lost response').length, 1, 'shown once');
  }

  // #acceptance-live-concurrent, -other: both send a comment on the same block in the same second; after 2 seconds each
  // page shows both threads on that block, each once, each with its author's name.
  await new Promise(r => setTimeout(r, 1000 - Date.now() % 1000)); // at the start of a second
  await Promise.all([comment(a.page, EXPORT, 'same second from A'), comment(b.page, EXPORT, 'same second from B')]);
  // Each page shows its comment from its outbox before the service stores it: read the spool once it holds both.
  const sameSecond = (await listed(spoolEvents, events => events.filter(e => /^same second/.test(e.body.text || '')).length >= 2, 'both same-second comments'))
    .filter(e => /^same second/.test(e.body.text || ''));
  assert.equal(new Set(sameSecond.map(e => e.name.slice(0, 10))).size, 1, 'sent in the same second');
  assert.deepEqual(sameSecond.map(e => e.body.anchorId), ['report-export', 'report-export'], 'on the same block');
  const nameB = spoolEvents().find(e => e.body.text === 'edit by B').body.author;
  for (const page of [a.page, b.page]) {
    await page.waitForTimeout(LIVE.timeout);
    const all = await threadsOf(page);
    assert.deepEqual(byText(all, 'same second from A').map(t => t.messages[0].who), [nameA], 'A\'s once, with A\'s name');
    assert.deepEqual(byText(all, 'same second from B').map(t => t.messages[0].who), [nameB === nameA ? nameA + ' 2' : nameB], 'B\'s once, with B\'s name');
  }

  // #offline-notice: a save that never answers stalls no read; it times out, waits, and is sent again.
  let hung = 0;
  await a.page.route('**/api/events?*name=*', route => { if (hung++ === 0) return; return route.continue(); });
  await comment(a.page, TOTALS, 'hung save');
  await a.page.waitForTimeout(500);
  await comment(b.page, EXPORT, 'read past a hung save');
  await waitThread(a.page, 'read past a hung save');
  assert.equal(spoolEvents().filter(e => e.body.text === 'hung save').length, 0, 'the hung save is not stored yet');
  await a.page.waitForFunction(() => document.getElementById('hx-offline').textContent === 'Offline: 1 change waiting', null, { timeout: 12000 });
  await a.page.waitForFunction(() => !document.getElementById('hx-offline').textContent, null, { timeout: 5000 });
  await a.page.unroute('**/api/events?*name=*');
  assert.ok(hung >= 2, 'the stuck event is sent again');
  assert.equal(spoolEvents().filter(e => e.body.text === 'hung save').length, 1, 'stored once after the retry');
  await waitThread(b.page, 'hung save');

  // #acceptance-offline-save, #acceptance-offline-reconnect
  await a.context.setOffline(true);
  await comment(a.page, EXPORT, 'offline from A');
  await a.page.waitForFunction(() => document.getElementById('hx-offline').textContent === 'Offline: 1 change waiting', null, { timeout: 3000 });
  assert.deepEqual(byText(await threadsOf(a.page), 'offline from A').map(t => t.status), ['Waiting to send']);
  await comment(b.page, EXPORT, 'meanwhile from B');
  await b.page.waitForTimeout(300);
  await a.context.setOffline(false);
  await a.page.waitForFunction(() => !document.getElementById('hx-offline').textContent, null, LIVE);
  for (const page of [a.page, b.page]) {
    await waitThread(page, 'offline from A');
    await waitThread(page, 'meanwhile from B');
    const all = await threadsOf(page);
    assert.equal(byText(all, 'offline from A').length, 1);
    assert.equal(byText(all, 'meanwhile from B').length, 1);
  }

  // #acceptance-offline-closed
  await a.context.setOffline(true);
  await comment(a.page, TOTALS, 'closed while offline');
  await a.page.waitForFunction(() => document.getElementById('hx-offline').textContent === 'Offline: 1 change waiting', null, { timeout: 3000 });
  await a.page.close();
  await a.context.setOffline(false);
  a.page = await a.open();
  await waitThread(a.page, 'closed while offline', "t.querySelector('.hx-receipt').textContent === 'Sent'");
  await waitThread(b.page, 'closed while offline');
  assert.equal(spoolEvents().filter(e => e.body.text === 'closed while offline').length, 1);

  // #acceptance-typed-kept (#offline-leave): a comment typed on a block and not sent, then the review index opened by its
  // back link, then Back to the spec page: that block's comment box shows the typed comment as the reviewer's draft, kept
  // in this browser only: leaving sent nothing, so no event and no hand-off was written.
  const before = spoolFiles();
  await a.page.click('#hx-mode');
  await a.page.click(EXPORT);
  await a.page.fill('.hx-composer textarea', 'typed, never sent');
  await a.page.click('.hx-service-index-link');
  await a.page.waitForURL(url => url.pathname === '/');
  await a.page.goBack();
  await a.page.waitForURL(URL);
  await a.page.waitForFunction(() => document.querySelector('.hx-compose .hx-composer textarea')?.value === 'typed, never sent', null, LIVE);
  assert.equal(await a.page.textContent('.hx-compose .hx-anchor'), '#report-export', 'the box is on that block');
  await a.page.waitForTimeout(500);
  assert.deepEqual(spoolFiles(), before, 'leaving sent nothing');
  // Opened anew, not from the browser's cache, the page shows it in its box the same way; sent, it is gone from there.
  await a.page.close();
  a.page = await a.open();
  await a.page.waitForFunction(() => document.querySelector('.hx-compose .hx-composer textarea')?.value === 'typed, never sent', null, LIVE);
  assert.deepEqual(spoolFiles(), before, 'opening it sent nothing');
  await a.page.click('.hx-compose [data-act=save]');
  await waitThread(a.page, 'typed, never sent', "t.querySelector('.hx-receipt').textContent === 'Sent'");
  await a.page.close();
  a.page = await a.open();
  await waitThread(a.page, 'typed, never sent');
  assert.equal(await a.page.evaluate(() => document.querySelector('.hx-compose')), null, 'a sent draft is kept no more');
  await a.context.close();
  await b.context.close();

  // #acceptance-name-collision: two browsers given the same fruit.
  const used = new Set(spoolEvents().map(e => e.body.author));
  const fruit = ['Guava', 'Salak', 'Longan'].find(name => !used.has(name));
  const c = await reviewer({ browser: 'collisionone0000000', author: fruit });
  const d = await reviewer({ browser: 'collisiontwo0000000', author: fruit });
  await comment(c.page, TOTALS, 'guava first');
  await waitThread(d.page, 'guava first');
  await comment(d.page, TOTALS, 'guava second');
  for (const page of [c.page, d.page]) {
    await waitThread(page, 'guava second');
    const all = await threadsOf(page);
    assert.equal(byText(all, 'guava first')[0].messages[0].who, fruit);
    assert.equal(byText(all, 'guava second')[0].messages[0].who, fruit + ' 2');
  }

  // review-service #acceptance-local-server: a plain folder of specs, no Git and no review service, served by
  // review-serve.py on loopback; a comment sent on the spec at the address it prints shows its thread as pending (Sent).
  const plain = mkdtempSync(join(tmpdir(), 'review-plain-')); // outside any Git checkout
  plainFolder = plain;
  cpSync(specs, plain, { recursive: true, filter: from => !from.includes('.review') });
  const plainPort = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
  plainServer = spawn('python3', [resolve(root, 'skill/review-spec/assets/review-serve.py'), plain, String(plainPort)], {
    stdio: ['ignore', 'pipe', 'ignore'], env: { ...process.env, HOME: join(repo, '.home'), XDG_STATE_HOME: join(repo, '.state'), XDG_CONFIG_HOME: join(repo, '.config'), HERDR_SOCKET_PATH: '' },
  });
  let printed = '';
  plainServer.stdout.on('data', chunk => { printed += chunk; });
  for (let i = 0; !/http:\/\/127\.0\.0\.1:\d+\s/.test(printed); i++) {
    if (i > 100) throw new Error('review-serve printed no address: ' + printed);
    await new Promise(r => setTimeout(r, 100));
  }
  const plainUrl = printed.match(/http:\/\/127\.0\.0\.1:\d+/)[0] + '/report.spec.html'; // the address it prints
  const local = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  const localPage = await local.newPage();
  localPage.on('pageerror', e => errors.push(String(e)));
  await localPage.goto(plainUrl);
  await localPage.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
  await comment(localPage, TOTALS, 'sent from a plain folder');
  await waitThread(localPage, 'sent from a plain folder', "t.querySelector('.hx-receipt').textContent === 'Sent' && t.querySelector('.hx-receipt').dataset.s === 'pending'");
  const plainHuman = join(plain, 'report.spec.html.review/human');
  const plainSpool = () => { try { return readdirSync(plainHuman).filter(n => !n.startsWith('.') && n.endsWith('.json')).sort().map(name => JSON.parse(readFileSync(join(plainHuman, name), 'utf8'))); } catch { return []; } };
  const plainEvents = await listed(plainSpool, events => events.some(e => e.event === 'handoff'), 'the plain folder\'s comment and its hand-off');
  assert.deepEqual(plainEvents.map(e => e.event), ['comment', 'handoff'], 'the comment and its own hand-off');
  assert.deepEqual(plainEvents[1].events, [plainEvents[0].id]);
  await local.close();

  // #acceptance-local-file: the same spec opened as a plain file, its folder granted with write access (the browser's
  // folder picker answered with that folder on disk, the one boundary a headless browser cannot show), and a comment
  // sent: its thread shows the receipt Sent, and the folder's spool holds it with its own hand-off.
  const file = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  await file.exposeFunction('diskOp', (op, path, data) => {
    const at = join(plain, ...path);
    if (!at.startsWith(plain)) throw new Error('outside the granted folder');
    if (op === 'dir') { if (data) mkdirSync(at, { recursive: true }); return statSync(at).isDirectory(); }
    if (op === 'file') { if (data && !existsSync(at)) writeFileSync(at, ''); return statSync(at).isFile(); }
    if (op === 'list') return readdirSync(at, { withFileTypes: true }).map(d => [d.name, d.isDirectory() ? 'directory' : 'file']);
    if (op === 'read') return readFileSync(at, 'utf8');
    if (op === 'write') return writeFileSync(at, data);
    throw new Error('unknown op ' + op);
  });
  await file.addInitScript(() => {
    const fail = name => Object.assign(new Error(name), { name: 'NotFoundError' });
    const fileHandle = path => ({ kind: 'file', name: path.at(-1),
      getFile: async () => { const text = await window.diskOp('read', path); return { text: async () => text, lastModified: 0 }; },
      createWritable: async () => { let data = ''; return { write: async chunk => { data += chunk; }, close: () => window.diskOp('write', path, data) }; } });
    const dirHandle = path => ({ kind: 'directory', name: path.at(-1) || 'plain',
      queryPermission: async () => 'granted', requestPermission: async () => 'granted',
      getFileHandle: async (name, o = {}) => { try { if (await window.diskOp('file', [...path, name], !!o.create)) return fileHandle([...path, name]); } catch {} throw fail(name); },
      getDirectoryHandle: async (name, o = {}) => { try { if (await window.diskOp('dir', [...path, name], !!o.create)) return dirHandle([...path, name]); } catch {} throw fail(name); },
      entries: async function* () { for (const [name, kind] of await window.diskOp('list', path)) yield [name, kind === 'file' ? fileHandle([...path, name]) : dirHandle([...path, name])]; } });
    window.showDirectoryPicker = async () => dirHandle([]);
  });
  const filePage = await file.newPage();
  filePage.on('pageerror', e => errors.push(String(e)));
  await filePage.goto('file://' + join(plain, 'report.spec.html'));
  await filePage.click('#hx-connect');
  await filePage.waitForFunction(() => /connected · local folder/.test(document.getElementById('hx-status')?.textContent || ''));
  await comment(filePage, EXPORT, 'sent from a plain file');
  await waitThread(filePage, 'sent from a plain file', "t.querySelector('.hx-receipt').textContent === 'Sent'");
  const fileEvents = (await listed(plainSpool, events => events.filter(e => e.event === 'handoff').length >= 2, 'the plain file\'s comment and its hand-off'))
    .filter(e => !plainEvents.some(p => p.id === e.id));
  assert.deepEqual(fileEvents.map(e => [e.event, e.event === 'handoff' ? e.events : e.text]), [['comment', 'sent from a plain file'], ['handoff', [fileEvents[0].id]]], 'the comment and its own hand-off, in the folder');
  await file.close();

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  await browser.close();
  server.kill();
  if (plainServer) plainServer.kill();
  rmSync(repo, { recursive: true, force: true });
  if (plainFolder) rmSync(plainFolder, { recursive: true, force: true });
}

console.log('runtime review live tests passed');
