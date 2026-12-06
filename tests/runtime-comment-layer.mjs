import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';
import { listed } from './fixtures/listed.mjs';

// The comment layer on a host page (comment-layer #load, #ui, #subjects, #proof-seam; #acceptance-host-*,
// #acceptance-one-thread-*, #acceptance-no-scope, #acceptance-no-service, #acceptance-private-other-origin; #ui-place,
// #acceptance-host-place-scrolled, #acceptance-host-place-grows): the QA fixture's comment-layer collections
// (tests/fixtures/qa reset.sh + panes.py) on the fixture service (serve.py), public through the registry's public base
// address while on loopback. Each host page (docs/pane.html) is served directly by
// the service, at another origin by the fixture's test host (host.py /page), and in a frame with no origin (host.py).
// Headless Chromium. Needs PLAYWRIGHT_CORE=<path to playwright-core>.
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');

const fixture = resolve(root, 'tests/fixtures/qa');
const qaRoot = mkdtempSync(join(tmpdir(), 'comment-layer-'));
const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'inherit' });
const freePort = () => new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
const [port, hostPort, privatePort, privateHostPort] = [await freePort(), await freePort(), await freePort(), await freePort()];
const service = `http://127.0.0.1:${port}`;
const host = `http://127.0.0.1:${hostPort}`;
const start = argv => spawn('python3', argv, {
  stdio: 'ignore', detached: true,
  env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
});
const ready = async url => {
  for (let i = 0; ; i++) {
    try { if ((await fetch(url)).ok) return; } catch {}
    if (i > 150) throw new Error('not ready: ' + url);
    await new Promise(r => setTimeout(r, 100));
  }
};
const servers = [start([join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)])];
// Stop the servers on any exit, also when a step throws before the finally below.
process.on('exit', () => { for (const server of servers) try { process.kill(-server.pid); } catch {} });
await ready(`${service}/host-draft/docs/pane.html`);
servers.push(start([join(fixture, 'host.py'), service, String(hostPort)]));
await ready(`${host}/`);

const REPORT = 'docs/specs/report.spec.html';
const CRITERION = 'Totals per week';
const TURN = 'Agent turn 42';
const MARKUP = '<img src=x onerror="window.__xss=1">'; // panes.py layer-markup
const pane = (collection, file = 'pane.html') => `${service}/${collection}/docs/${file}`;
// A spool folder's events, read by the spool's own rule (spool.py read_events): a dot name is a write not yet linked in.
const files = dir => {
  let names;
  try { names = readdirSync(dir); } catch { return []; }
  return names.filter(n => !n.startsWith('.') && n.endsWith('.json')).sort().map(n => JSON.parse(readFileSync(join(dir, n), 'utf8')));
};
const specEvents = collection => files(join(qaRoot, 'site', collection, REPORT + '.review/human'));
const hostedDir = collection => join(qaRoot, 'serve/comments', collection);
const hostedEvents = collection => files(join(hostedDir(collection), 'human'));
const commented = events => events.some(e => e.event === 'comment');
const handedOff = events => events.some(e => e.event === 'handoff');
// A store's events once every comment in it is stored with its own hand-off, listing it alone (review-state #live-handoff).
const sentAlone = events => {
  const comments = events.filter(e => e.event === 'comment'), handoffs = events.filter(e => e.event === 'handoff');
  return comments.length > 0 && comments.every(c => handoffs.filter(h => h.events.includes(c.id)).map(h => h.events).join() === c.id);
};
const eachSentAlone = events => events.filter(e => e.event === 'comment').length === events.filter(e => e.event === 'handoff').length && sentAlone(events);
const browser = await chromium.launch();
const desktop = await browser.newContext({ viewport: { width: 1280, height: 800 } });
const errors = [];

const watch = page => { page.on('pageerror', e => errors.push(page.url() + ': ' + e)); return page; };
// The host page at its address; returns the page and the frame its document runs in.
const open = async (url, context = desktop) => {
  const page = watch(await context.newPage());
  await page.goto(url);
  const framed = new URL(url).origin === host && !new URL(url).pathname.startsWith('/page');
  const frame = framed ? await (await page.waitForSelector('iframe')).contentFrame() : page.mainFrame();
  await frame.waitForSelector('h1');
  return { page, frame };
};
const control = (frame, name) => frame.getByRole('button', { name: 'Comment on ' + name, exact: true });
const box = frame => frame.locator('.hx-layer-box');
// The item's conversation (threads #stream): each thread's receipt, chip, and host source, and its messages as shown, in
// the conversation, or all of them while it shows focused (a pin opens its thread focused, threads #focus).
const cards = frame => frame.evaluate(() => {
  const layer = document.querySelector('[data-spec-chat="comment-layer"]');
  return [...(layer ? layer.shadowRoot.querySelectorAll('.hx-layer-box .hx-threads > .hx-entry[data-thread]') : [])].map(t => {
    const shown = layer.shadowRoot.querySelector('.hx-focused[data-thread="' + t.dataset.thread + '"] .hx-focused-stream') || t;
    const messages = [...shown.querySelectorAll('.hx-msg')];
    return {
      status: t.querySelector('.hx-receipt')?.textContent || null,
      who: messages.map(m => m.querySelector('.hx-who')?.textContent).filter(Boolean),
      texts: messages.map(m => m.querySelector('.hx-bubble .hx-text').textContent),
      read: messages.map(m => m.innerText), // as drawn: author, then the text
      chip: t.querySelector('.hx-chip')?.textContent || null,
      kind: t.querySelector('.hx-host-kind')?.textContent || null,
      from: t.querySelector('.hx-host-from a')?.href || null,
    };
  });
});
const waitCards = (frame, test, timeout = 5000) => frame.waitForFunction(test, null, { timeout }).catch(async error => {
  throw new Error(error.message + '\ncards: ' + JSON.stringify(await cards(frame)));
});
const cardsMatch = expect => `(() => { const layer = document.querySelector('[data-spec-chat="comment-layer"]');
  const cards = [...(layer ? layer.shadowRoot.querySelectorAll('.hx-layer-box .hx-threads > .hx-entry[data-thread]') : [])];
  const shown = t => layer.shadowRoot.querySelector('.hx-focused[data-thread="' + t.dataset.thread + '"] .hx-focused-stream') || t;
  return (${expect})(cards.map(t => ({ status: t.querySelector('.hx-receipt')?.textContent,
    texts: [...shown(t).querySelectorAll('.hx-msg .hx-bubble .hx-text')].map(m => m.textContent) }))); })()`;
// Send a comment on an item: its control, the text, then Send; its thread shows `status`, Sent once the service stores
// it, Waiting to send until then (threads #receipts).
const comment = async (frame, name, text, status = 'Sent') => {
  await control(frame, name).click();
  await box(frame).locator('.hx-composer textarea').pressSequentially(text);
  await box(frame).locator('.hx-composer [data-act=save]').click();
  await waitCards(frame, cardsMatch(`cards => cards.some(c => c.status === ${JSON.stringify(status)} && c.texts[0] === ${JSON.stringify(text)})`));
};
const SENT = 'Sent, agent notified';
const notice = (frame, text) => frame.waitForFunction(text => document.querySelector('[data-spec-chat="comment-layer"]')?.shadowRoot
  .getElementById('hx-toast')?.textContent === text, text, { timeout: 5000 });
// Every hand-off control the page shows, in the layer's overlay or the page itself (review-state #live-handoff).
const handoffControls = frame => frame.evaluate(() => {
  const layer = document.querySelector('[data-spec-chat="comment-layer"]')?.shadowRoot;
  return [...document.querySelectorAll('button'), ...(layer ? layer.querySelectorAll('button') : [])]
    .filter(b => b.checkVisibility() && /Hand off|Accept spec|TBD/.test(b.textContent) || b.id === 'hx-handoff').map(b => b.textContent);
});
// A message as drawn reads its author name, a space or a line, then its text, never the two run together.
const apart = (who, text) => new RegExp('^' + who + '\\s+' + text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i');
const pinOf = (frame, name) => frame.locator(`.hx-pin[aria-label*=": ${name}, "]`);
// The host adds an item for another agent turn: after the turn 42 item, or before it.
const addTurn = (frame, n, where = 'after') => frame.evaluate(([n, where]) => {
  const turn = document.querySelector('[data-comment-subject="agent-turn:qa:42"]');
  const added = turn.cloneNode(true);
  added.dataset.commentSubject = 'agent-turn:qa:' + n;
  added.dataset.commentLabel = 'Agent turn ' + n;
  turn[where](added);
}, [n, where]);
// Two frames on: what the layer placed on a change has painted.
const painted = frame => frame.evaluate(() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done))));
// #ui-place: each comment control drawn, where it sits from its item's own top right corner, and its size.
const corners = frame => frame.evaluate(() => {
  const layer = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot;
  return [...layer.querySelectorAll('.hx-layer-control')].map(c => {
    const name = c.getAttribute('aria-label').replace('Comment on ', '');
    const item = [...document.querySelectorAll('[data-comment-label]')].find(el => el.dataset.commentLabel === name).getBoundingClientRect();
    const at = c.getBoundingClientRect(), px = n => Math.round(n * 100) / 100;
    return { name, top: px(at.top - item.top), right: px(item.right - at.right), size: [at.width, at.height] };
  });
});
const atCorners = async (frame, size, why) => {
  const drawn = await corners(frame);
  assert.ok(drawn.length >= 3, why + ': controls drawn: ' + JSON.stringify(drawn));
  assert.deepEqual(drawn, drawn.map(({ name }) => ({ name, top: 4, right: 4, size: [size, size] })), why);
};
const PLACED = 'Agent turn 46'; // panes.py PLACE: its band keeps the row clear, its Full text button just below the row
const fullShown = frame => frame.evaluate(() => !document.getElementById('turn-46-full').hidden);
// The aria-label of what has focus inside the layer.
const focused = frame => frame.evaluate(() =>
  document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot.activeElement?.getAttribute('aria-label') || null);
const noLayer = async (frame, page) => {
  await page.waitForTimeout(2500); // past a live read
  assert.equal(await frame.locator('[data-spec-chat="comment-layer"]').count(), 0, 'the layer draws nothing');
  assert.equal(await frame.locator('#hx-errors').count(), 0, 'no error shows');
  assert.equal(await frame.locator('.item').count(), 3, 'the page shows its items');
};

try {
  // #acceptance-host-starters, #acceptance-host-only-comments, #acceptance-host-draft (sent, receipt Sent, with its own
  // hand-off), #acceptance-no-scope; served
  // directly by the service. #ui-style: the host's own look reaches neither the layer, nor the layer the host's items.
  let { page, frame } = await open(pane('host-draft'));
  await control(frame, CRITERION).waitFor();
  const before = await frame.evaluate(() => [...document.querySelectorAll('.item')].map(item => item.outerHTML));
  assert.equal(await control(frame, 'Agent turn 43').count(), 0, 'an item whose scope no row has gets no control');
  await control(frame, CRITERION).click();
  await box(frame).waitFor();
  assert.deepEqual(await box(frame).locator('[data-starter]').allTextContents(), ['Question', 'Change', 'Approve'], 'the three starters');
  assert.equal(await box(frame).locator('.hx-composer textarea').inputValue(), '', 'above an empty comment box');
  assert.ok(await box(frame).evaluate(b => {
    const row = b.querySelector('.hx-starters'), area = b.querySelector('.hx-composer textarea');
    return row.compareDocumentPosition(area) & Node.DOCUMENT_POSITION_FOLLOWING;
  }), 'starters sit above the comment box');
  assert.deepEqual(await handoffControls(frame), [], 'no Hand off');
  const chrome = await frame.evaluate(() => {
    const layer = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot;
    const text = document.body.innerText + '\n' + [...layer.querySelectorAll('*:not(style)')].map(el => el.textContent).join('\n');
    return { handoff: /Hand off/.test(text), accept: /Accept spec/.test(text), jev: /\bJev\b/.test(text), focus: /Change base|focus on changes|Reading view/i.test(text),
      controls: document.querySelectorAll('.hx-jev-marker,.hx-range-bar,.hx-toolbar,.hx-thread-dock,.hx-panel,.hx-service-index-link').length
        + layer.querySelectorAll('.hx-jev-marker,.hx-range-bar,.hx-toolbar,.hx-thread-dock,.hx-panel,.hx-service-index-link').length };
  });
  assert.deepEqual(chrome, { handoff: false, accept: false, jev: false, focus: false, controls: 0 }, 'no Hand off, Accept spec, Jev, evidence, or focus control');
  assert.notEqual(await box(frame).locator('.hx-composer [data-act=save]').evaluate(b => getComputedStyle(b).backgroundColor), 'rgb(122, 31, 31)', "the host's button look stays out");
  await box(frame).locator('[data-starter="Question"]').click();
  assert.equal(await box(frame).locator('.hx-composer textarea').inputValue(), 'Question ', 'the starter begins the draft');
  await box(frame).locator('.hx-composer textarea').pressSequentially('why per week and not per day?');
  await box(frame).locator('.hx-composer [data-act=save]').click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent'`));
  assert.deepEqual((await cards(frame)).map(c => c.texts), [['Question why per week and not per day?']], 'the comment, beginning with Question');
  const [drawn] = await cards(frame);
  assert.match(drawn.read[0], apart(drawn.who[0], 'Question why per week and not per day?'), 'its author name stands apart from its text');
  await pinOf(frame, CRITERION).waitFor();
  assert.equal(await pinOf(frame, CRITERION).getAttribute('data-s'), 'pending', 'the item shows a pin, sent');
  assert.deepEqual(await handoffControls(frame), [], 'and still no Hand off');
  assert.deepEqual(await frame.evaluate(() => [...document.querySelectorAll('.item')].map(item => item.outerHTML)), before, "the host's items are unchanged");
  // #load-scan: a host that draws an item again keeps its thread; one it adds gets a control.
  await frame.evaluate(() => {
    const item = document.querySelector('.item');
    item.replaceWith(item.cloneNode(true));
    const added = document.body.appendChild(item.cloneNode(true));
    added.dataset.commentSubject = 'agent-turn:qa:44';
    added.dataset.commentLabel = 'Agent turn 44';
  });
  await control(frame, 'Agent turn 44').waitFor();
  await frame.waitForFunction(() => {
    const pin = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot.querySelector('.hx-pin');
    const item = document.querySelector('.item').getBoundingClientRect(), at = pin && pin.getBoundingClientRect();
    return at && at.top >= item.top && at.bottom <= item.bottom && at.right <= item.right;
  });
  const saved = (await listed(() => specEvents('host-draft'), sentAlone, 'the criterion comment and its hand-off')).find(e => e.event === 'comment');
  assert.ok(saved, 'kept in the criterion spec\'s spool');
  assert.equal(saved.anchorId, 'report-totals', 'at the criterion');
  assert.deepEqual([saved.kind, saved.label, saved.from, saved.version, saved.subject],
    ['Criterion evidence', CRITERION, pane('host-draft'), undefined, undefined], 'with its kind, label, and from address, and no version');
  await page.close();

  // #acceptance-host-handoff, #acceptance-host-handoff-two: at another site's address, a comment sent on a criterion of
  // the scope's spec, then one on a subject that names no spec: each thread's receipt Sent, no Hand off on the page, and
  // each comment stored with its own hand-off, listing it alone, in its own store.
  ({ page, frame } = await open(`${host}/page?page=${encodeURIComponent(pane('host-handoff-two'))}`));
  assert.equal(await frame.evaluate(() => self.origin), host, 'another site\'s page');
  await comment(frame, CRITERION, 'Round to whole units.');
  await comment(frame, TURN, 'Why the table headers?');
  await box(frame).locator('.hx-layer-close').click();
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent' && cards[0].texts[0] === 'Why the table headers?'`));
  assert.deepEqual(await handoffControls(frame), [], 'no Hand off');
  await notice(frame, SENT);
  const specSaved = await listed(() => specEvents('host-handoff-two'), eachSentAlone, 'the spec\'s comment and its hand-off');
  const hostedSaved = await listed(() => hostedEvents('host-handoff-two'), eachSentAlone, 'the hosted comment and its hand-off');
  assert.deepEqual([specSaved, hostedSaved].map(events => events.filter(e => e.event === 'comment').map(e => e.text)),
    [['Round to whole units.'], ['Why the table headers?']], 'each comment in its own store, with its own hand-off');
  assert.equal(hostedSaved.find(e => e.event === 'comment').subject, 'agent-turn:qa:42', 'kept by its subject');
  await page.close();

  // #acceptance-host-frame: in a frame with no origin, on a public service, a comment sent: its receipt Sent, stored with
  // its own hand-off. #ui-frame: it stays this reviewer's across a reload in the host's frame.
  ({ page, frame } = await open(`${host}/host-frame/docs/pane.html`));
  assert.equal(await frame.evaluate(() => self.origin), 'null', 'a frame with no origin');
  await control(frame, TURN).waitFor();
  await comment(frame, TURN, 'Saved in a frame with no origin.');
  const framed = await listed(() => hostedEvents('host-frame'), eachSentAlone, 'the framed comment and its hand-off');
  await frame.evaluate(() => { window.reloaded = false; setTimeout(() => location.reload(), 0); });
  await frame.waitForFunction(() => !('reloaded' in window) && document.querySelector('[data-spec-chat="comment-layer"]'));
  await control(frame, TURN).waitFor();
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent'`));
  assert.deepEqual((await cards(frame))[0].who, [framed.find(e => e.event === 'comment').author], 'this reviewer\'s, under the same name');
  await page.close();

  // #acceptance-host-reply: the owner's answer under the handed-off comment, with the comment's kind and from link.
  ({ page, frame } = await open(pane('host-reply')));
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].texts.length === 2`));
  let [card] = await cards(frame);
  assert.deepEqual([card.who, card.texts, card.status], [['Papaya', 'Agent'],
    ['Question: why name the columns after the table headers?', 'So the CSV reads like the table the manager sees.'], 'Seen']);
  assert.deepEqual([card.kind, card.from], ['Agent turn', 'https://review.qa.invalid/host-pages/docs/pane.html'], '#ui-from');
  await page.close();

  // No field of a stored event becomes markup on a host page: author, kind, label, quote, texts, and a status no
  // lifecycle has are text, and a from that is no web address is no link (review 1, B1).
  ({ page, frame } = await open(pane('layer-markup')));
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].texts.length === 2`));
  await page.waitForTimeout(300); // past an injected image's error
  [card] = await cards(frame);
  assert.deepEqual([card.status, card.who, card.texts, card.kind, card.from, card.chip],
    ['Seen', [MARKUP, 'Agent'], [MARKUP, MARKUP], MARKUP, null, `Text removed · “${MARKUP}”`]);
  assert.deepEqual(await frame.evaluate(() => [window.__xss,
    document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot.querySelectorAll('img').length]), [undefined, 0]);
  assert.equal(await pinOf(frame, TURN).getAttribute('data-s'), 'acknowledged');
  await page.close();

  // #ui-handoff, offline (review 1, D1): comments sent on two subjects kept in one store, and one on another page of
  // the same service in this browser, each wait to send; back online, each is stored in that store with its own
  // hand-off, listing it alone, and its receipt reads Sent.
  const offline = await browser.newContext({ viewport: { width: 1280, height: 800 } });
  ({ page, frame } = await open(pane('layer-stores'), offline));
  await addTurn(frame, 44);
  await control(frame, 'Agent turn 44').waitFor();
  const other = await open(pane('layer-stores', 'pane-other.html'), offline);
  await addTurn(other.frame, 45);
  await control(other.frame, 'Agent turn 45').waitFor();
  await offline.setOffline(true);
  await comment(other.frame, 'Agent turn 45', 'Waiting on another page.', 'Waiting to send');
  await comment(frame, TURN, 'First of two in one store.', 'Waiting to send');
  await comment(frame, 'Agent turn 44', 'Second of two in one store.', 'Waiting to send');
  assert.equal(await box(frame).locator('#hx-offline').textContent(), 'Offline: 3 changes waiting', 'each comment and its hand-off one change');
  await other.page.close();
  await offline.setOffline(false);
  const kept = await listed(() => hostedEvents('layer-stores'), events => events.filter(e => e.event === 'comment').length === 3 && eachSentAlone(events),
    'the three comments, each with its own hand-off', 40000);
  const on = n => kept.filter(e => e.event === 'comment' && e.subject === 'agent-turn:qa:' + n).map(e => e.text);
  assert.deepEqual([on(42), on(44), on(45)], [['First of two in one store.'], ['Second of two in one store.'], ['Waiting on another page.']]);
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent'`), 10000);
  await offline.close();

  // #load-scan (review 1, D2): a host adding an earlier item moves no focus: a focused pin keeps it, and a focused
  // control's Enter opens its own item.
  ({ page, frame } = await open(pane('layer-focus')));
  await comment(frame, TURN, 'Keep my focus.');
  await box(frame).locator('.hx-layer-close').click();
  await pinOf(frame, TURN).focus();
  assert.match(await focused(frame), /: Agent turn 42, /);
  await addTurn(frame, 41, 'before');
  await control(frame, 'Agent turn 41').waitFor();
  assert.match(String(await focused(frame)), /: Agent turn 42, /, 'the pin keeps focus');
  await control(frame, TURN).focus();
  await addTurn(frame, 40, 'before');
  await control(frame, 'Agent turn 40').waitFor();
  assert.equal(await focused(frame), 'Comment on ' + TURN, "the focused control stays its item's");
  await page.keyboard.press('Enter');
  await box(frame).waitFor();
  assert.equal(await box(frame).getAttribute('aria-label'), 'Comments on ' + TURN, 'Enter opens its item');
  await page.close();

  // #acceptance-host-live: the owner replies in the pending thread; the open page shows it within 2 seconds.
  ({ page, frame } = await open(pane('host-live')));
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent'`));
  mkdirSync(join(hostedDir('host-live'), 'agent'), { recursive: true });
  writeFileSync(join(hostedDir('host-live'), 'agent', `${BigInt(Date.now()) * 1000000n}-reply-qa-live-answer.json`), JSON.stringify({
    id: 'qa-live-answer', event: 'reply', actor: 'agent', respondsTo: 'qa-turn', threadId: 'qa-turn', target: null,
    text: 'Answered live.', status: 'acknowledged', change: 'no spec change', createdAt: new Date().toISOString(), schemaVersion: 1 }));
  await waitCards(frame, cardsMatch(`cards => cards[0].texts[1] === 'Answered live.'`), 2500);
  await page.close();

  // #acceptance-host-same-subject: another host page anchoring the same subject in the same scope shows the thread.
  ({ page, frame } = await open(pane('host-same-subject', 'pane-other.html')));
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1`));
  assert.deepEqual((await cards(frame))[0].texts, ['Question: why name the columns after the table headers?']);
  await page.close();

  // #acceptance-host-quote: the selected text inside the item is the comment's quote, and is marked on the item.
  ({ page, frame } = await open(pane('host-quote')));
  await control(frame, TURN).waitFor();
  const QUOTE = 'named the columns after the table headers';
  const selected = await frame.evaluate(quote => {
    const p = [...document.querySelectorAll('.item p')].find(el => el.textContent.includes(quote));
    const text = p.firstChild, at = text.data.indexOf(quote);
    const range = document.createRange();
    range.setStart(text, at);
    range.setEnd(text, at + quote.length);
    getSelection().removeAllRanges();
    getSelection().addRange(range);
    const r = range.getBoundingClientRect();
    return { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
  }, QUOTE);
  await control(frame, TURN).click();
  assert.equal(await box(frame).locator('.hx-compose > .hx-quote').textContent(), `“${QUOTE}”`, 'the composer holds the quote');
  await box(frame).locator('.hx-composer textarea').pressSequentially('Which headers?');
  await box(frame).locator('.hx-composer [data-act=save]').click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent'`));
  assert.equal((await cards(frame))[0].chip, `${TURN} · “${QUOTE}”`, 'its thread\'s chip names that quote');
  const marks = await frame.locator('.hx-quote-mark').evaluateAll(els => els.map(el => el.getBoundingClientRect().toJSON()));
  assert.ok(marks.length >= 1, 'the selected text is marked');
  for (const m of marks) assert.ok(m.left >= selected.left - 1 && m.right <= selected.right + 1 && m.top >= selected.top - 1 && m.bottom <= selected.bottom + 3, 'on the selected text');
  await page.close();

  // #acceptance-host-quote-gone: a quote the item no longer holds is Text removed, with its pin on the item.
  ({ page, frame } = await open(pane('host-quote-gone')));
  await pinOf(frame, TURN).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1`));
  assert.equal((await cards(frame))[0].chip, 'Text removed · “named the columns after the report headers”');
  const turn = await frame.locator('.item', { hasText: 'I added the CSV export' }).boundingBox();
  const pin = await pinOf(frame, TURN).boundingBox();
  assert.ok(pin.x >= turn.x && pin.x + pin.width <= turn.x + turn.width && pin.y >= turn.y && pin.y + pin.height <= turn.y + turn.height, 'the pin sits on the item');
  assert.equal(await frame.locator('.hx-quote-mark').count(), 0, 'nothing marked');
  await page.close();

  // #acceptance-host-phone: tap the control, a starter, type, send: a pin, and the comment, its receipt Sent, within the
  // screen's width.
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  ({ page, frame } = await open(pane('host-phone'), phone));
  await control(frame, TURN).tap();
  await box(frame).locator('[data-starter="Change"]').tap();
  await box(frame).locator('.hx-composer textarea').pressSequentially('name the columns by the export spec.');
  await box(frame).locator('.hx-composer [data-act=save]').tap();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1 && cards[0].status === 'Sent'`));
  assert.deepEqual((await cards(frame))[0].texts, ['Change name the columns by the export spec.']);
  await pinOf(frame, TURN).waitFor();
  const sheet = await box(frame).boundingBox();
  assert.ok(sheet.x >= 0 && sheet.x + sheet.width <= 390, 'within the screen\'s width');
  assert.equal(await frame.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, 'no sideways scroll');
  assert.equal(await control(frame, TURN).evaluate(b => b.getBoundingClientRect().width), 44, 'a 44px tap target');
  await phone.close();

  // #acceptance-host-place-scrolled, #ui-place: scrolled until Agent turn 46's top sits 14 to 64 px (a phone: 14 to 84)
  // above the screen, its row is not drawn, never moved onto its content, so a press anywhere on what shows of Full
  // text, just below the row, is the host's: the item shows its full text, and no comment composer opens. Scrolled
  // back, the row is at its corner again: 4 px in, 24 px squares, 44 px on a phone.
  const phonePlace = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true });
  for (const [context, size, offsets, press] of [
    [desktop, 24, [14, 24, 34, 44, 54, 64], (page, x, y) => page.mouse.click(x, y)],
    [phonePlace, 44, [14, 28, 42, 56, 70, 84], (page, x, y) => page.touchscreen.tap(x, y)],
  ]) {
    ({ page, frame } = await open(pane('host-place-scrolled'), context));
    await control(frame, PLACED).waitFor();
    await atCorners(frame, size, 'at rest, each row at its corner');
    for (const offset of offsets) {
      const top = await frame.evaluate(offset => {
        scrollBy(0, document.querySelector('.banded').getBoundingClientRect().top + offset);
        return document.querySelector('.banded').getBoundingClientRect().top;
      }, offset);
      assert.equal(top, -offset, 'the item\'s top sits ' + offset + ' px above the screen');
      await painted(frame);
      assert.equal(await control(frame, PLACED).count(), 0, offset + ' px: its corner is off screen, so no row');
      const points = await frame.evaluate(() => {
        const b = document.querySelector('.banded .full').getBoundingClientRect();
        const top = Math.max(b.top, 0) + 3, bottom = b.bottom - 3, left = b.left + 3, right = b.right - 3;
        return [[right, top], [left, top], [(left + right) / 2, (top + bottom) / 2], [right, bottom], [left, bottom]];
      });
      for (const [x, y] of points) {
        const was = await fullShown(frame);
        await press(page, x, y);
        assert.equal(await fullShown(frame), !was, `${offset} px, pressed at ${x},${y}: Full text is the host's`);
        assert.equal(await box(frame).count(), 0, `${offset} px, pressed at ${x},${y}: no comment composer opens`);
      }
    }
    await frame.evaluate(() => scrollTo(0, 0));
    await painted(frame);
    await atCorners(frame, size, 'scrolled back, each row at its corner');
    await page.close();
  }
  await phonePlace.close();

  // #acceptance-host-place-grows, #ui-place: Full text grows Agent turn 46, so Totals per week below it moves down;
  // in the next frame, with no scroll and no live read, its control and every other sits at its own item's corner.
  ({ page, frame } = await open(pane('host-place-grows')));
  await control(frame, CRITERION).waitFor();
  const belowTop = () => frame.locator('.item', { hasText: 'The report page shows totals per week' }).evaluate(el => el.getBoundingClientRect().top);
  const wasTop = await belowTop();
  await atCorners(frame, 24, 'before the growth');
  await frame.locator('.banded .full').click();
  assert.equal(await fullShown(frame), true, 'Full text shows the full text');
  await painted(frame);
  assert.ok(await belowTop() > wasTop + 20, 'the item below moved down');
  await atCorners(frame, 24, 'right after the growth, each row at its corner');
  await page.close();

  // #ui-place, an app shell: the body is the screen's height and an inner element scrolls, so nothing the layer sizes
  // changes when the host shows a note above the items. They move down, and in the next frame, with no scroll and no
  // live read, each control sits at its own item's corner.
  ({ page, frame } = await open(pane('host-place-grows')));
  await control(frame, CRITERION).waitFor();
  await frame.evaluate(() => {
    document.body.style.cssText = 'height:100vh;overflow:hidden;box-sizing:border-box';
    const shell = document.createElement('main');
    shell.style.cssText = 'height:100%;overflow:auto';
    shell.append(...[...document.body.children].filter(el => el.tagName !== 'SCRIPT' && !el.matches('[data-spec-chat]')));
    const note = shell.insertBefore(document.createElement('p'), shell.querySelector('.item'));
    note.id = 'shell-note';
    note.hidden = true;
    note.textContent = 'A note the host shows above the items.';
    note.style.cssText = 'height:120px;margin:0';
    document.body.append(shell);
  });
  await page.waitForTimeout(300); // past the layer's scan of the shell's new elements
  await painted(frame);
  await atCorners(frame, 24, 'in the shell, each row at its corner');
  const shellTop = () => frame.locator('.item', { hasText: 'The report page shows totals per week' }).evaluate(el => el.getBoundingClientRect().top);
  const bodyHeight = () => frame.evaluate(() => document.body.getBoundingClientRect().height);
  const [shellWas, bodyWas] = [await shellTop(), await bodyHeight()];
  await frame.evaluate(() => { document.getElementById('shell-note').hidden = false; });
  await painted(frame);
  assert.ok(await shellTop() > shellWas + 100, 'the items moved down');
  assert.equal(await bodyHeight(), bodyWas, 'the body kept its size');
  await atCorners(frame, 24, 'right after the note shows, each row at its corner');

  // #ui-place: a host that writes often, as it does streaming text, costs the layer at most one placement a frame. 100
  // text writes to the note, each in its own task, read no item's rect more often than frames pass (a placement reads
  // each item's rect once), where a placement on each write reads it about four times a frame.
  const writes = await frame.evaluate(() => new Promise(done => {
    const items = new Set(document.querySelectorAll('[data-comment-label]'));
    const read = Element.prototype.getBoundingClientRect;
    const reads = new Map();
    Element.prototype.getBoundingClientRect = function () {
      if (items.has(this)) reads.set(this, (reads.get(this) || 0) + 1);
      return read.call(this);
    };
    const text = document.getElementById('shell-note').firstChild;
    let written = 0, frames = 0, after = 0;
    const write = () => { text.data += ' word'; if (++written < 100) setTimeout(write); };
    requestAnimationFrame(function tick() {
      if (frames++ === 0) setTimeout(write);
      if (written < 100 || after++ < 2) return requestAnimationFrame(tick);
      Element.prototype.getBoundingClientRect = read;
      done({ frames, most: Math.max(0, ...reads.values()) });
    });
  }));
  assert.ok(writes.most >= 1, 'the writes placed the rows: ' + JSON.stringify(writes));
  assert.ok(writes.most <= writes.frames, 'at most one placement a frame: ' + JSON.stringify(writes));
  await atCorners(frame, 24, 'after the writes, each row at its corner');

  // #ui-place: the host animates the note's height over 300 ms, which no mutation or observed size follows. In each
  // frame of it, each control is off its item's corner by no more than the item moved since the frame before, and as
  // it ends, each sits at its corner.
  const moved = await frame.evaluate(criterion => new Promise(done => {
    const layer = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot;
    // each label's first item, as corners() finds it
    const items = new Map([...document.querySelectorAll('[data-comment-label]')].reverse().map(el => [el.dataset.commentLabel, el]));
    const note = document.getElementById('shell-note');
    const tops = () => new Map([...items].map(([name, el]) => [name, el.getBoundingClientRect().top]));
    const late = [];
    let was = tops(), frames = 0, ended = false;
    const start = was;
    note.addEventListener('transitionend', () => { ended = true; }, { once: true });
    note.style.transition = 'height 300ms linear';
    note.style.height = '240px';
    requestAnimationFrame(function sample() {
      frames++;
      const now = tops();
      for (const c of layer.querySelectorAll('.hx-layer-control')) {
        const name = c.getAttribute('aria-label').replace('Comment on ', '');
        const off = Math.abs(c.getBoundingClientRect().top - now.get(name) - 4), step = Math.abs(now.get(name) - was.get(name));
        if (off > step + 0.5) late.push({ frame: frames, name, off, step });
      }
      was = now;
      if (!ended) return requestAnimationFrame(sample);
      done({ frames, late, moved: now.get(criterion) - start.get(criterion) });
    });
  }), CRITERION);
  assert.ok(moved.moved >= 100, 'the items moved down with the note: ' + JSON.stringify(moved));
  assert.ok(moved.frames >= 3, 'sampled across the transition: ' + JSON.stringify(moved));
  assert.deepEqual(moved.late, [], 'during the transition, each control within one frame of its item\'s corner');
  await painted(frame);
  await atCorners(frame, 24, 'after the transition, each row at its corner');

  // #ui-place: a host that writes in its own frames, as a script animation, a live timer, or a stream flushed once a
  // frame does, never puts the rows off, and the rows follow each of its frames' writes at once. For 40 frames its own
  // frame grows the note 3 px, and in the 20th scrolls the shell 150 px; as each frame begins, each control sits at its
  // item's corner, only the first off by no more than the item moved since the frame before, as the layer's frame comes
  // after the host's from the first write on, and after them, each sits at its corner.
  const ticked = await frame.evaluate(() => new Promise(done => {
    const layer = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot;
    const items = new Map([...document.querySelectorAll('[data-comment-label]')].reverse().map(el => [el.dataset.commentLabel, el]));
    const note = document.getElementById('shell-note'), shell = note.parentElement;
    const tops = () => new Map([...items].map(([name, el]) => [name, el.getBoundingClientRect().top]));
    note.style.transition = 'none';
    const late = [], scrollWas = shell.scrollTop;
    let height = note.getBoundingClientRect().height, was = tops(), frames = 0, scrolled = 0;
    requestAnimationFrame(function tick() {
      const now = tops();
      for (const c of layer.querySelectorAll('.hx-layer-control')) {
        const name = c.getAttribute('aria-label').replace('Comment on ', '');
        const off = Math.abs(c.getBoundingClientRect().top - now.get(name) - 4), step = Math.abs(now.get(name) - was.get(name));
        if (off > (frames < 2 ? step : 0) + 0.5) late.push({ frame: frames, name, off, step });
      }
      was = now;
      if (frames++ === 40) return done({ frames, late, scrolled });
      note.style.height = (height += 3) + 'px';
      if (frames === 20) { shell.scrollTop += 150; scrolled = shell.scrollTop - scrollWas; }
      requestAnimationFrame(tick);
    });
  }));
  assert.equal(ticked.scrolled, 150, 'the shell scrolled during the host\'s frames: ' + JSON.stringify(ticked));
  assert.deepEqual(ticked.late, [], 'while the host writes in its own frames, each control at its item\'s corner from the frame after its first write');
  await painted(frame);
  await atCorners(frame, 24, 'after the host\'s frames, each row at its corner');

  // #ui-place: a motion that only paints moves no box, so it places nothing a frame however long it runs: 30 frames of
  // the note's endless blink read no item's rect more than a live read does. Nor does an ended bob that keeps its last
  // keyframe, nor a spinner outside any item, on the note's ::after or on a leaf in the note: it transforms only
  // itself. One that moves a box places every frame: 30 frames of the note's endless bob, or of the shell's endless
  // sway, which transforms the items it holds, read each item's rect about once a frame. Stopped, they place nothing a
  // frame.
  const runs = await frame.evaluate(() => new Promise(done => {
    const items = new Set(document.querySelectorAll('[data-comment-label]'));
    const note = document.getElementById('shell-note'), shell = note.parentElement;
    const style = document.head.appendChild(document.createElement('style'));
    style.textContent = '@keyframes qa-blink { 50% { opacity: 0 } } @keyframes qa-bob { 50% { margin-top: 20px } }'
      + ' @keyframes qa-spin { to { transform: rotate(1turn) } } @keyframes qa-sway { 50% { transform: translateY(20px) } }'
      + ' .qa-spinner, #shell-note.qa-spinning::after { display: inline-block; width: 8px; height: 8px; animation: qa-spin 600ms linear infinite }'
      + ' #shell-note.qa-spinning::after { content: "" }';
    const wait = ms => new Promise(go => setTimeout(go, ms));
    // n frames of item rect reads, once the change started or stopped a motion on el and what it placed is done
    const count = async (el, change, event = 'animationstart', n = 30) => {
      const started = new Promise(go => el.addEventListener(event, go, { once: true }));
      change();
      await started;
      await wait(250);
      const read = Element.prototype.getBoundingClientRect, reads = new Map();
      Element.prototype.getBoundingClientRect = function () {
        if (items.has(this)) reads.set(this, (reads.get(this) || 0) + 1);
        return read.call(this);
      };
      let frames = 0;
      await new Promise(go => requestAnimationFrame(function tick() { if (++frames <= n) requestAnimationFrame(tick); else go(); }));
      Element.prototype.getBoundingClientRect = read;
      return { frames: n, running: el.getAnimations({ subtree: true }).length, most: Math.max(0, ...reads.values()) };
    };
    (async () => {
      const blink = await count(note, () => { note.style.animation = 'qa-blink 600ms linear infinite'; });
      const bob = await count(note, () => { note.style.animation = 'qa-bob 600ms linear infinite'; });
      const still = await count(note, () => { note.style.animation = 'none'; }, 'animationcancel');
      const kept = await count(note, () => { note.style.animation = 'qa-bob 100ms linear forwards'; }, 'animationend');
      const after = await count(note, () => { note.style.animation = 'none'; note.classList.add('qa-spinning'); });
      const spinner = document.createElement('span');
      spinner.className = 'qa-spinner';
      const leaf = await count(spinner, () => note.append(spinner));
      const sway = await count(shell, () => { shell.style.animation = 'qa-sway 600ms linear infinite'; });
      const stopped = await count(shell, () => { spinner.remove(); note.classList.remove('qa-spinning'); shell.style.animation = 'none'; }, 'animationcancel');
      style.remove();
      done({ blink, bob, still, kept, after, leaf, sway, stopped });
    })();
  }));
  assert.equal(runs.blink.running, 1, 'the blink runs: ' + JSON.stringify(runs));
  assert.ok(runs.blink.most <= 2, 'a motion that only paints places nothing a frame: ' + JSON.stringify(runs));
  assert.ok(runs.bob.most >= runs.bob.frames - 2, 'a motion that moves a box places every frame: ' + JSON.stringify(runs));
  assert.ok(runs.still.most <= 2, 'a stopped motion places nothing a frame: ' + JSON.stringify(runs));
  assert.equal(runs.kept.running, 1, 'the ended bob keeps its last keyframe: ' + JSON.stringify(runs));
  assert.ok(runs.kept.most <= 2, 'an ended motion that keeps its last keyframe places nothing a frame: ' + JSON.stringify(runs));
  assert.equal(runs.after.running, 1, 'the ::after spinner runs: ' + JSON.stringify(runs));
  assert.ok(runs.after.most <= 2, 'a spinner on a pseudo-element places nothing a frame: ' + JSON.stringify(runs));
  assert.equal(runs.leaf.running, 1, 'the leaf spinner runs: ' + JSON.stringify(runs));
  assert.ok(runs.leaf.most <= 2, 'a spinner on an element that holds no item places nothing a frame: ' + JSON.stringify(runs));
  assert.ok(runs.sway.running >= 1, 'the sway runs: ' + JSON.stringify(runs));
  assert.ok(runs.sway.most >= runs.sway.frames - 2, 'a transform on the items\' ancestor places every frame: ' + JSON.stringify(runs));
  assert.ok(runs.stopped.most <= 2, 'stopped spinners and sway place nothing a frame: ' + JSON.stringify(runs));
  await atCorners(frame, 24, 'after the motions, each row at its corner');

  // #ui-place: an item the host moves into an element whose transform transition already runs, as a drawer that slides
  // in while its content renders, is followed from the next frame: in each frame of the rest of the motion, each
  // control is off its item's corner by no more than the item moved since the frame before, and as it ends, each sits
  // at its corner.
  await frame.evaluate(() => { document.getElementById('shell-note').parentElement.scrollTop = 0; });
  await painted(frame);
  const carried = await frame.evaluate(criterion => new Promise(done => {
    const layer = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot;
    const items = new Map([...document.querySelectorAll('[data-comment-label]')].reverse().map(el => [el.dataset.commentLabel, el]));
    const shell = document.getElementById('shell-note').parentElement;
    const tops = () => new Map([...items].map(([name, el]) => [name, el.getBoundingClientRect().top]));
    const drawer = shell.insertBefore(document.createElement('div'), shell.firstChild);
    drawer.style.transition = 'transform 900ms linear';
    getComputedStyle(drawer).transform; // the transition starts from here
    const late = [];
    let ended = false, frames = 0, was, start;
    drawer.addEventListener('transitionend', () => { ended = true; }, { once: true });
    drawer.style.transform = 'translateY(120px)';
    setTimeout(() => {
      was = tops();
      drawer.append(items.get(criterion));
      start = tops();
      requestAnimationFrame(function sample() {
        frames++;
        const now = tops();
        for (const c of layer.querySelectorAll('.hx-layer-control')) {
          const name = c.getAttribute('aria-label').replace('Comment on ', '');
          const off = Math.abs(c.getBoundingClientRect().top - now.get(name) - 4), step = Math.abs(now.get(name) - was.get(name));
          if (off > step + 0.5) late.push({ frame: frames, name, off, step });
        }
        was = now;
        if (!ended) return requestAnimationFrame(sample);
        done({ frames, late, moved: now.get(criterion) - start.get(criterion), running: drawer.getAnimations().length });
      });
    }, 50);
  }), CRITERION);
  assert.ok(carried.moved >= 60, 'the moved item rode the rest of the transition: ' + JSON.stringify(carried));
  assert.ok(carried.frames >= 3, 'sampled across the transition: ' + JSON.stringify(carried));
  assert.deepEqual(carried.late, [], 'an item moved into a running transform: each control within one frame of its item\'s corner');
  await painted(frame);
  await atCorners(frame, 24, 'after the transform, each row at its corner');

  // #ui-place: a transform animation on the shell, which holds the items, paused and resumed by a pseudo-class, as a
  // ticker paused on hover, resumes with no event and no change to the page: a :has(:checked) rule toggled through the
  // checked property. Paused for 300 ms, then resumed, in each of 30 frames each control sits at its item's corner.
  const resumed = await frame.evaluate(criterion => new Promise(done => {
    const layer = document.querySelector('[data-spec-chat="comment-layer"]').shadowRoot;
    const items = new Map([...document.querySelectorAll('[data-comment-label]')].reverse().map(el => [el.dataset.commentLabel, el]));
    const shell = document.getElementById('shell-note').parentElement;
    const tops = () => new Map([...items].map(([name, el]) => [name, el.getBoundingClientRect().top]));
    const style = document.head.appendChild(document.createElement('style'));
    style.textContent = '@keyframes qa-tick { 50% { transform: translateY(60px) } }'
      + ' main.qa-ticker { animation: qa-tick 1200ms linear infinite } main.qa-ticker:has(> .qa-pause:checked) { animation-play-state: paused }';
    const pause = shell.appendChild(document.createElement('input'));
    pause.type = 'checkbox';
    pause.className = 'qa-pause';
    const wait = ms => new Promise(go => setTimeout(go, ms));
    (async () => {
      await wait(250); // past the layer's scan of the new box
      const started = new Promise(go => shell.addEventListener('animationstart', go, { once: true }));
      shell.style.animation = ''; // the stylesheet's rule, not the motions' inline one above
      shell.classList.add('qa-ticker');
      await started;
      await wait(150);
      pause.checked = true;
      const paused = shell.getAnimations()[0].playState;
      await wait(300);
      pause.checked = false;
      const playing = shell.getAnimations()[0].playState;
      const late = [], start = tops();
      let frames = 0, sampled = 0, most = 0;
      requestAnimationFrame(function sample() {
        frames++;
        const now = tops();
        for (const c of layer.querySelectorAll('.hx-layer-control')) {
          const name = c.getAttribute('aria-label').replace('Comment on ', '');
          const off = Math.abs(c.getBoundingClientRect().top - now.get(name) - 4);
          sampled++;
          most = Math.max(most, off);
          if (off > 0.5) late.push({ frame: frames, name, off });
        }
        if (frames < 30) return requestAnimationFrame(sample);
        const moved = now.get(criterion) - start.get(criterion);
        shell.classList.remove('qa-ticker');
        pause.remove();
        style.remove();
        done({ paused, playing, frames, sampled, most, late, moved });
      });
    })();
  }), CRITERION);
  assert.deepEqual([resumed.paused, resumed.playing], ['paused', 'running'], 'the pseudo-class paused and resumed the shell\'s animation: ' + JSON.stringify(resumed));
  assert.ok(Math.abs(resumed.moved) >= 20, 'the items moved with the resumed animation: ' + JSON.stringify(resumed));
  assert.ok(resumed.sampled >= resumed.frames, 'sampled the controls in each frame: ' + JSON.stringify(resumed));
  assert.deepEqual(resumed.late, [], 'a resumed transform: each control at its item\'s corner in each frame, at most ' + resumed.most + ' px off');
  await painted(frame);
  await atCorners(frame, 24, 'after the resumed transform, each row at its corner');
  await page.close();

  // #acceptance-one-thread-spec, #ui-from: a comment sent on the host page's criterion item is the spec page's
  // thread at that criterion, with its kind and a link to the address it was written from.
  ({ page, frame } = await open(pane('one-thread-spec')));
  await control(frame, CRITERION).waitFor();
  await comment(frame, CRITERION, 'Totals per week, or per day too?');
  await listed(() => specEvents('one-thread-spec'), commented, 'the criterion comment'); // the spec page reads it there
  await page.goto(`${service}/one-thread-spec/${REPORT}#report-totals`);
  await page.waitForFunction(() => /connected/.test(document.getElementById('hx-status')?.textContent || ''));
  await page.waitForSelector('#hx-threads .hx-entry .hx-host-from', { state: 'attached' });
  const specCard = await page.evaluate(() => [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')].map(t => ({
    text: t.querySelector('.hx-msg .hx-text')?.textContent, kind: t.querySelector('.hx-host-kind')?.textContent,
    from: t.querySelector('.hx-host-from a')?.href })));
  assert.deepEqual(specCard, [{ text: 'Totals per week, or per day too?', kind: 'Criterion evidence', from: pane('one-thread-spec') }]);
  const [who, read] = await page.locator('#hx-threads .hx-entry[data-thread] .hx-msg').evaluate(m => [m.querySelector('.hx-who').textContent, m.innerText]);
  assert.match(read, apart(who, 'Totals per week, or per day too?'), "the spec page's card sets its author name apart from its text");
  assert.equal(await page.locator('[data-anchor="report-totals"] .hx-pin').count(), 1, "the criterion's pin");
  await page.close();

  // #acceptance-one-thread-host: the spec page's comment at the criterion is the host item's thread.
  ({ page, frame } = await open(pane('one-thread-host')));
  await pinOf(frame, CRITERION).click();
  await waitCards(frame, cardsMatch(`cards => cards.length === 1`));
  card = (await cards(frame))[0];
  assert.deepEqual([card.who, card.texts], [['Papaya'], ['Round totals to whole units?']]);
  assert.equal(card.chip, CRITERION, 'its chip names the item it is about (threads #root-chip)');
  await page.close();

  // #acceptance-no-scope: an item whose scope no row has shows no control, and no error (also above).
  ({ page, frame } = await open(pane('no-scope')));
  await control(frame, TURN).waitFor();
  assert.equal(await control(frame, 'Agent turn 43').count(), 0);
  await page.close();

  // #acceptance-no-service: the layer's service stopped. Its script does not load; or, loaded, its reads find nothing.
  ({ page, frame } = await open(pane('no-service')));
  await noLayer(frame, page);
  await page.close();
  const unreachable = watch(await desktop.newPage());
  await unreachable.route('**/api/events**', route => route.abort('connectionrefused'));
  await unreachable.goto(pane('host-draft'));
  await noLayer(unreachable.mainFrame(), unreachable);
  await unreachable.close();

  // #acceptance-private-other-origin: a private service (no public base, on loopback) answers another site's page with
  // no cross-origin read, so the layer it loaded draws nothing.
  mkdirSync(join(qaRoot, 'private'), { recursive: true });
  writeFileSync(join(qaRoot, 'private/registry.toml'), readFileSync(join(qaRoot, 'serve/registry.toml'), 'utf8').replace(/^\[process\][^\n]*\n[^\n]*\n/, ''));
  assert.doesNotMatch(readFileSync(join(qaRoot, 'private/registry.toml'), 'utf8'), /public_base/);
  const privateService = `http://127.0.0.1:${privatePort}`;
  servers.push(start([join(fixture, 'serve.py'), join(qaRoot, 'private/registry.toml'), String(privatePort)]));
  await ready(`${privateService}/host-draft/docs/pane.html`);
  servers.push(start([join(fixture, 'host.py'), privateService, String(privateHostPort)]));
  await ready(`http://127.0.0.1:${privateHostPort}/`);
  ({ page, frame } = await open(`http://127.0.0.1:${privateHostPort}/page?page=${encodeURIComponent(`${privateService}/host-draft/docs/pane.html`)}`));
  await noLayer(frame, page);
  await page.close();

  assert.deepEqual(errors, [], 'no page errors');
} finally {
  await browser.close();
  for (const server of servers) try { process.kill(-server.pid); } catch {}
  rmSync(qaRoot, { recursive: true, force: true });
}

console.log('runtime comment layer tests passed');
