import assert from 'node:assert/strict';
import { spawn, execFileSync } from 'node:child_process';
import { mkdtempSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:net';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { fileURLToPath } from 'node:url';
import { dirname, join, resolve } from 'node:path';

// Review state in the page (review-state #model-fields, #model-fields-spot, #model-fields-stage, #model-author-assign, #model-author-shown,
// #model-order, #model-edit-history, #live-save, #live-handoff, #offline-notice): pure model checks, then the kept event
// list and the offline notice on the QA fixture's spec page in headless Chromium (#offline-outbox, below).
const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
assert.equal(readFileSync(resolve(root, 'docs/specs/.viz/runtime.js'), 'utf8'), runtime, 'runtime copies are identical');
const start = runtime.indexOf('function foldThreads(');
const end = runtime.indexOf('\n\nfunction ingest(', start);
assert.ok(start >= 0 && end > start, 'runtime exposes the pure review-state model');
const model = Function(runtime.slice(start, end) + '; return { FRUITS, foldThreads, draftIds, handoffEvents, authorNames, messageAuthor, reviewHandoffState, reviewerIdentity, addressBrowser, earlierAuthor, commentSpot, spotFields, pictureOf, nextStamp, eventName, offlineNotice };')();
const { FRUITS, foldThreads, draftIds, handoffEvents, authorNames, messageAuthor, reviewHandoffState, reviewerIdentity, addressBrowser, earlierAuthor, commentSpot, spotFields, pictureOf, nextStamp, eventName, offlineNotice } = model;
// threads #stage-tag-source: the lane a comment recorded, read beside the stages a read tells.
const laneOf = Function(runtime.slice(runtime.indexOf('const laneOf ='), runtime.indexOf('\nconst threadLanes =')) + '; return laneOf;')();

const ev = (name, actor, body) => ({ name, actor, body: { actor, schemaVersion: 1, ...body } });
const mango = { browser: 'b-mango', author: 'Mango' };
const papaya = { browser: 'b-papaya', author: 'Papaya' };

// #model-author-assign: one fruit from the fixed list, kept in this browser; no prompt.
assert.deepEqual(FRUITS, ['Mango', 'Papaya', 'Lychee', 'Guava', 'Rambutan', 'Pineapple', 'Passion Fruit', 'Dragon Fruit', 'Durian', 'Jackfruit', 'Mangosteen', 'Starfruit', 'Soursop', 'Coconut', 'Banana', 'Tamarind', 'Longan', 'Feijoa', 'Cherimoya', 'Sapodilla', 'Kiwano', 'Pitanga', 'Jabuticaba', 'Salak']);
const store = new Map();
const storage = { getItem: k => store.has(k) ? store.get(k) : null, setItem: (k, v) => store.set(k, String(v)) };
const first = reviewerIdentity(storage, () => 0.99);
assert.equal(first.author, 'Salak', 'the name is drawn from the list');
assert.match(first.browser, /^[a-z0-9]{16,}$/, 'a random browser id');
assert.deepEqual(reviewerIdentity(storage, () => 0), first, 'the browser keeps its name and id');
store.set('spec-chat:reviewer', JSON.stringify({ browser: 'x', author: 'Nobody' }));
assert.ok(FRUITS.includes(reviewerIdentity(storage, () => 0).author), 'a stored name off the list is replaced');
const throwing = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); } };
assert.ok(FRUITS.includes(reviewerIdentity(throwing, () => 0.1).author), 'storage refusal still yields a name');

// #model-fields, shell #shell-phone-id: a page with no storage takes the browser id its address passes.
assert.equal(addressBrowser('#browser=k3j9x0abc'), 'k3j9x0abc');
assert.equal(addressBrowser('#plans&browser=k3j9x0abc'), 'k3j9x0abc', 'beside other fragment parts');
assert.equal(addressBrowser('#plans'), null, 'an anchor alone passes none');
assert.equal(addressBrowser(''), null);
assert.equal(addressBrowser('#browser='), null);
assert.equal(addressBrowser('#browser=' + encodeURIComponent('<img src=x>')), null, 'an id is a plain token');
assert.equal(addressBrowser('#browser=' + 'a'.repeat(65)), null);
const frame = new Map();
const frameStorage = { getItem: k => frame.has(k) ? frame.get(k) : null, setItem: (k, v) => frame.set(k, String(v)) };
const fromAddress = reviewerIdentity(frameStorage, () => 0.5, 'shell-id-1');
assert.equal(fromAddress.browser, 'shell-id-1', 'the address id is the browser');
assert.ok(FRUITS.includes(fromAddress.author), 'a name is assigned until earlier events give one');
assert.equal(fromAddress.address, true, 'the page knows its id came from its address');
assert.deepEqual(reviewerIdentity(frameStorage, () => 0, 'shell-id-1'), fromAddress, 'the same id keeps the name kept for it');
assert.equal(reviewerIdentity(frameStorage, () => 0, 'shell-id-2').browser, 'shell-id-2', 'a kept reviewer of another id is not taken');
assert.equal(reviewerIdentity(throwing, () => 0, 'shell-id-3').browser, 'shell-id-3', 'with nothing to keep it in, the id still holds');
const noAddress = reviewerIdentity(frameStorage, () => 0.5);
assert.equal(noAddress.browser, 'shell-id-2', 'with no address id the page keeps the reviewer it holds');
assert.equal(noAddress.address, undefined);

// #model-author-assign: the name that browser's earlier events carry, from its first event by file name.
const earlier = [
  ev('090-comment-p.json', 'human', { id: 'p', event: 'comment', anchorId: 'x', browser: 'shell-id-1', author: 'Nobody' }),
  ev('100-comment-a.json', 'human', { id: 'a', event: 'comment', anchorId: 'x', browser: 'shell-id-1', author: 'Guava' }),
  ev('110-reply-r.json', 'agent', { id: 'r', event: 'reply', respondsTo: 'a', browser: 'shell-id-1', author: 'Longan' }),
  ev('120-reply-u.json', 'human', { id: 'u', event: 'reply', respondsTo: 'r', threadId: 'a', browser: 'shell-id-1', author: 'Feijoa' }),
  ev('130-comment-b.json', 'human', { id: 'b', event: 'comment', anchorId: 'x', ...papaya }),
];
assert.equal(earlierAuthor(earlier, 'shell-id-1'), 'Guava', 'the first event carrying a name from the list');
assert.equal(earlierAuthor(earlier, 'shell-id-9'), null, 'a browser with no earlier events has none');
{
  // Only a page with no storage reads its address.
  const pageCode = runtime.slice(runtime.indexOf('function pageReviewer('), runtime.indexOf('\n}\n', runtime.indexOf('function pageReviewer(')) + 2);
  const frameStore = { getItem: () => null, setItem: () => {} };
  const local = { getItem: () => null, setItem: () => {} };
  const reviewer = storage => Function('reviewStorage', 'frameStore', 'reviewerIdentity', 'addressBrowser', 'location', pageCode + '; return pageReviewer();')(
    () => storage, frameStore, reviewerIdentity, addressBrowser, { hash: '#browser=shell-id-7' });
  assert.equal(reviewer(frameStore).browser, 'shell-id-7', 'no storage: the address id');
  assert.notEqual(reviewer(local).browser, 'shell-id-7', 'browser storage: its own id, whatever the address passes');
}

// #model-fields-spot: the one save carries the step, moment, and box its caller gives, each only when well formed.
assert.deepEqual(commentSpot({ step: 'plan-chosen', moment: 83.4, box: { left: 0.25, top: 0.1, width: 0.5, height: 0.3, x: 1 } }),
  { step: 'plan-chosen', moment: 83.4, box: { left: 0.25, top: 0.1, width: 0.5, height: 0.3 } });
assert.deepEqual(commentSpot({ step: '', moment: -1, box: { left: 0, top: 0, width: 2, height: 1 } }), { step: null, moment: null, box: null });
assert.deepEqual(commentSpot({ step: ['s'], moment: '4', box: [0, 0, 1, 1] }), { step: null, moment: null, box: null });
assert.deepEqual(spotFields({ moment: 0, step: 7 }), { moment: 0 });
{
  const saveCode = runtime.slice(runtime.indexOf('function saveMessage('), runtime.indexOf('\nfunction startEdit('));
  const editCode = runtime.slice(runtime.indexOf('function startEdit('), runtime.indexOf('\nfunction renderThreadDock('));
  const saved = [];
  let ids = 0;
  const page = { composer: null };
  const saving = (pageState, hosted = null) => Function('save', 'toast', 'refresh', 'humanId', 'spotFields', 'pictureOf', 'laneOf', 'state', 'renderPanel',
    'LAYER_SERVICE', 'uiHost', 'layerRoute', 'layer', 'layerItems', 'sendsAsWritten', saveCode + editCode + '; return { saveMessage, startEdit };')(
    body => saved.push(body), () => {}, () => {}, p => p + ++ids, spotFields, pictureOf, laneOf,
    Object.assign(pageState, { threads: pageState.threads || new Map() }), () => {}, hosted && 'https://review.example/',
    () => false, (body, route) => route || hosted.threads[body.threadId], hosted && hosted.layer, () => hosted.items, () => !hosted);
  const { saveMessage, startEdit } = saving(page);
  const box = { left: 0.25, top: 0.1, width: 0.5, height: 0.3 };
  saveMessage({ kind: 'comment', anchorId: 'clip', target: null, moment: 83.4, box, step: 'plan-chosen' }, 'Here.');
  assert.deepEqual([saved[0].step, saved[0].moment, saved[0].box], ['plan-chosen', 83.4, box], 'a comment carries its spot');
  saveMessage({ kind: 'comment', anchorId: 'clip', target: null }, 'No spot.');
  assert.deepEqual(['step', 'moment', 'box'].filter(k => k in saved[1]), [], 'a comment with no spot carries no spot field');
  saveMessage({ kind: 'comment', anchorId: 'clip', target: null, moment: 'soon' }, 'Malformed.');
  assert.equal('moment' in saved[2], false, 'a malformed field is not saved');
  saveMessage({ kind: 'reply', anchorId: 'clip', target: null, respondsTo: 'r1', threadId: 'u1', moment: 4 }, 'Reply.');
  assert.equal('moment' in saved[3], false, 'a reply joins its thread by reference and carries no spot');
  const root = { actor: 'human', name: '1-comment-u1.json', body: saved[0] };
  startEdit({ id: saved[0].id, ev: root }, root);
  saveMessage(page.composer, 'Edited.');
  assert.deepEqual([saved[4].event, saved[4].step, saved[4].moment, saved[4].box], ['edit', 'plan-chosen', 83.4, box], 'an edit repeats its spot');
  const threads = foldThreads([root, { actor: 'human', name: '2-edit-e.json', body: saved[4] }]);
  assert.deepEqual(threads.get(saved[0].id).spot, { step: 'plan-chosen', moment: 83.4, box }, 'the fold reads the root comment\'s spot');
  assert.deepEqual(saved.map(body => 'stage' in body), [false, false, false, false, false], 'told no stage, no message carries one');

  // #model-fields-stage, threads #stage-tag-fixed, #stage-tag-source: a comment and a reply carry the stage its service
  // last told for the review's lane, an edit none; a later stage only the messages written after it.
  saved.length = 0;
  const lanePage = { composer: null, lanes: { lane: 'abc1', stages: { abc1: 'Spec review', abc2: 'QA' } } };
  const onLane = saving(lanePage);
  onLane.saveMessage({ kind: 'comment', anchorId: 'x', target: null }, 'Comment.');
  onLane.saveMessage({ kind: 'reply', anchorId: 'x', target: null, respondsTo: 'u1', threadId: 'u1' }, 'Reply.');
  onLane.startEdit({ id: saved[0].id, ev: { body: saved[0] } }, { body: saved[0] });
  onLane.saveMessage(lanePage.composer, 'Edited.');
  lanePage.lanes = { lane: 'abc1', stages: { abc1: 'Code review' } };
  onLane.saveMessage({ kind: 'comment', anchorId: 'x', target: null }, 'Later.');
  lanePage.lanes = { lane: null, stages: { abc2: 'QA' } };
  onLane.saveMessage({ kind: 'comment', anchorId: 'x', target: null }, 'No lane.');
  assert.deepEqual(saved.map(body => [body.event, body.stage ?? null]), [['comment', 'Spec review'], ['reply', 'Spec review'],
    ['edit', null], ['comment', 'Code review'], ['comment', null]]);

  // On a host page: the lane its item's anchor names, else its scope's when the read names one; a reply its thread's.
  saved.length = 0;
  const items = [{ scope: 'ops', subject: 'run:1', lane: 'abc2' }, { scope: 'ops', subject: 'run:2', lane: null },
    { scope: 'abc1', subject: 'turn:3', lane: null }];
  const told = new Map([['ops', { lane: null, stages: { abc2: 'QA' } }], ['abc1', { lane: 'abc1', stages: { abc1: 'Spec review' } }]]);
  const onHost = saving({ composer: null, lanes: { lane: null, stages: {} } },
    { items, layer: { lanes: told }, threads: { t1: { scope: 'ops', subject: 'run:1' } } });
  for (const item of items) onHost.saveMessage({ kind: 'comment', anchorId: '', target: null, route: { scope: item.scope, subject: item.subject } }, 'On it.');
  onHost.saveMessage({ kind: 'comment', anchorId: '', target: null, route: { scope: 'gone', subject: 'run:9' } }, 'Unread scope.');
  onHost.saveMessage({ kind: 'reply', anchorId: '', target: null, respondsTo: 't1', threadId: 't1' }, 'Reply.');
  assert.deepEqual(saved.map(body => body.stage ?? null), ['QA', null, 'Spec review', null, 'QA']);
  // #model-fields-stage: a comment with a lane records it, the lane it took its stage from; a reply records none.
  assert.deepEqual(saved.map(body => body.lane ?? null), ['abc2', null, 'abc1', null, null]);

  // threads #stage-tag-source: a reply has its thread's lane, the one its comment recorded, whatever the lane its page
  // or item names now; with none recorded, the page's or item's, as before.
  saved.length = 0;
  const replyPage = { composer: null, lanes: { lane: 'abc1', stages: { abc1: 'Merge ask', abc2: 'QA' } },
    threads: new Map([['t2', { ev: { body: { lane: 'abc2' } } }], ['t3', { ev: { body: { lane: '../x' } } }]]) };
  const onReply = saving(replyPage);
  for (const threadId of ['t2', 't3', 'gone']) onReply.saveMessage({ kind: 'reply', anchorId: 'x', target: null, respondsTo: threadId, threadId }, 'Reply.');
  assert.deepEqual(saved.map(body => [body.stage ?? null, body.lane ?? null]), [['QA', null], ['Merge ask', null], ['Merge ask', null]]);
  assert.equal(laneOf({ lane: 'qa-20' }), 'qa-20');
  assert.deepEqual([laneOf({}), laneOf({ lane: 'QA 20' }), laneOf({ lane: 7 })], [null, null, null]);

  // threads #box-picture-what: a comment on a box carries the picture its page made, a PNG, JPEG, or WebP image of at
  // most 1 MB in base64, as the pick carried it; any other picture, and a reply, carry none.
  saved.length = 0;
  const png = { type: 'image/png', data: Buffer.from('\x89PNG\r\n\x1a\nbytes').toString('base64') };
  const mb = { type: 'image/jpeg', data: 'A'.repeat(1398102) + '==' }; // 1 MB, 1048576 bytes
  const big = { type: 'image/webp', data: 'A'.repeat(1398103) + '=' }; // one byte more
  assert.deepEqual(pictureOf(png), png);
  assert.deepEqual(pictureOf(mb), mb, 'at most 1 MB');
  for (const bad of [big, { type: 'image/gif', data: png.data }, { type: 'image/png', data: 'not base64!' }, { type: 'image/png', data: '' },
    { type: 'image/png', data: 'abc' }, png.data, null, []]) assert.equal(pictureOf(bad), null, JSON.stringify(bad).slice(0, 60));
  const onBox = saving({ composer: null, lanes: { lane: null, stages: {} } });
  onBox.saveMessage({ kind: 'comment', anchorId: 'x', target: null, box: { left: 0, top: 0, width: 1, height: 1 }, picture: png }, 'Boxed.');
  onBox.saveMessage({ kind: 'comment', anchorId: 'x', target: null, box: { left: 0, top: 0, width: 1, height: 1 }, picture: big }, 'Too big.');
  onBox.saveMessage({ kind: 'reply', anchorId: 'x', target: null, respondsTo: 'u', threadId: 'u', picture: png }, 'Reply.');
  assert.deepEqual(saved.map(body => body.picture ?? null), [png, null, null]);
  assert.deepEqual(saved[1].box, { left: 0, top: 0, width: 1, height: 1 }, 'a picture left out leaves the comment and its box');
}

// #live-save: the page names each event before sending; names sort by time and never repeat in a page.
const s1 = nextStamp(null, 1700000000000, () => 0.5);
assert.equal(s1, '1700000000000500000');
const s2 = nextStamp(s1, 1700000000000, () => 0.1);
assert.ok(BigInt(s2) > BigInt(s1), 'a same-millisecond save still sorts after the previous one');
assert.equal(nextStamp(s2, 1700000000001, () => 0), '1700000000001000000');
assert.equal(eventName({ event: 'comment', id: 'u1' }, s1), '1700000000000500000-comment-u1.json');

// #live-handoff: a hand-off covers only the ids it lists; a hand-off without events covers every draft before it.
const spool = [
  ev('100-comment-a.json', 'human', { id: 'a', event: 'comment', anchorId: 'x', text: 'A', ...mango }),
  ev('110-comment-b.json', 'human', { id: 'b', event: 'comment', anchorId: 'x', text: 'B', ...papaya }),
  ev('120-handoff-h1.json', 'human', { id: 'h1', event: 'handoff', events: ['a'], ...mango }),
];
let threads = foldThreads(spool);
assert.equal(threads.get('a').status, 'pending', "Mango's hand-off makes Mango's thread pending");
assert.equal(threads.get('b').status, 'draft', "Papaya's draft stays a draft");
assert.deepEqual([...draftIds(spool)], ['b']);
assert.deepEqual(handoffEvents(spool, 'b-papaya'), ['b'], "Papaya's hand-off lists Papaya's drafts");
assert.deepEqual(handoffEvents(spool, 'b-mango'), [], 'Mango has no draft left');
assert.equal(reviewHandoffState(threads, 0, 'b-mango').drafts, 0, "another reviewer's draft does not enable my hand-off");
assert.equal(reviewHandoffState(threads, 0, 'b-mango').enabled, false);
assert.equal(reviewHandoffState(threads, 0, 'b-papaya').drafts, 1);
const legacy = [...spool, ev('130-handoff-old.json', 'human', { id: 'old', event: 'handoff' })];
assert.equal(foldThreads(legacy).get('b').status, 'pending', 'a hand-off without events hands off every draft before it');
const older = [ev('090-comment-o.json', 'human', { id: 'o', event: 'comment', anchorId: 'x', text: 'before authors' }), ...spool];
assert.deepEqual(handoffEvents(older, 'b-mango'), ['o'], 'a draft from before browser ids is handed off by whichever page hands off next');
assert.equal(reviewHandoffState(foldThreads(older), 0, 'b-mango').drafts, 1);

// #model-author-shown: browsers sharing a fruit are numbered by their first event's file name.
const twins = [
  ev('200-comment-c.json', 'human', { id: 'c', event: 'comment', anchorId: 'x', text: 'C', browser: 'b2', author: 'Mango' }),
  ev('100-comment-d.json', 'human', { id: 'd', event: 'comment', anchorId: 'x', text: 'D', browser: 'b1', author: 'Mango' }),
  ev('300-reply-e.json', 'human', { id: 'e', event: 'reply', respondsTo: 'd', threadId: 'd', anchorId: 'x', text: 'E', browser: 'b2', author: 'Mango' }),
].sort((x, y) => x.name < y.name ? -1 : 1);
const names = authorNames(twins);
assert.equal(messageAuthor(names, twins[0]), 'Mango', 'the earlier commenter shows the name alone');
assert.equal(messageAuthor(names, twins[1]), 'Mango 2', 'the later shows the name followed by 2');
assert.equal(messageAuthor(names, twins[2]), 'Mango 2', 'every message of that browser keeps its shown name');
assert.equal(messageAuthor(names, ev('1-reply-r.json', 'agent', { id: 'r', event: 'reply' })), 'Agent');
assert.equal(messageAuthor(names, ev('1-comment-o.json', 'human', { id: 'o', event: 'comment' })), 'Reviewer', 'events from before authors');

// #model-order: meaning follows references, not file names; a skewed clock does not drop a message.
const skewed = [
  ev('050-reply-late.json', 'human', { id: 'u2', event: 'reply', respondsTo: 'r1', threadId: 'u1', anchorId: 'x', text: 'follow-up', ...mango }),
  ev('100-comment-u1.json', 'human', { id: 'u1', event: 'comment', anchorId: 'x', text: 'root', ...mango }),
  ev('110-handoff-h.json', 'human', { id: 'h', event: 'handoff', events: ['u1'], ...mango }),
  ev('120-reply-r1.json', 'agent', { id: 'r1', event: 'reply', respondsTo: 'u1', status: 'acknowledged', text: 'ok' }),
];
threads = foldThreads(skewed);
assert.deepEqual(threads.get('u1').messages.map(m => m.body.id), ['u1', 'r1', 'u2'], 'the early-named reply follows what it responds to');
assert.equal(threads.get('u1').status, 'draft', 'the follow-up is the newest human message');
assert.equal(threads.size, 1);

// #model-effective, #model-edit-history: the last edit by file name shows; history lists every edit with its author.
const race = [
  ev('100-comment-m.json', 'human', { id: 'm', event: 'comment', anchorId: 'x', text: 'orig', ...mango }),
  ev('110-handoff-h.json', 'human', { id: 'h', event: 'handoff', events: ['m'], ...mango }),
  ev('130-edit-e2.json', 'human', { id: 'e2', event: 'edit', supersedes: 'm', threadId: 'm', anchorId: 'x', text: 'Papaya text', ...papaya }),
  ev('120-edit-e1.json', 'human', { id: 'e1', event: 'edit', supersedes: 'm', threadId: 'm', anchorId: 'x', text: 'Mango text', ...mango }),
].sort((x, y) => x.name < y.name ? -1 : 1);
const raceThread = foldThreads(race).get('m');
assert.equal(raceThread.messages.length, 1);
assert.equal(raceThread.messages[0].body.text, 'Papaya text', 'the later save wins on every page');
const history = raceThread.history.get(0);
assert.equal(history.original.body.id, 'm');
assert.deepEqual(history.edits.map(e => [e.body.author, e.body.text]), [['Mango', 'Mango text'], ['Papaya', 'Papaya text']]);
assert.equal(messageAuthor(authorNames(race), history.original), 'Mango', 'the message keeps its writer');
const backwards = foldThreads([...race].reverse().sort((x, y) => x.name < y.name ? -1 : 1)).get('m');
assert.equal(backwards.messages[0].body.text, 'Papaya text', 'input order does not matter once sorted');
const chain = [
  ev('100-comment-m.json', 'human', { id: 'm', event: 'comment', anchorId: 'x', text: 'orig', ...mango }),
  ev('090-edit-e2.json', 'human', { id: 'e2', event: 'edit', supersedes: 'e1', threadId: 'm', anchorId: 'x', text: 'second', ...mango }),
  ev('110-edit-e1.json', 'human', { id: 'e1', event: 'edit', supersedes: 'm', threadId: 'm', anchorId: 'x', text: 'first', ...mango }),
].sort((x, y) => x.name < y.name ? -1 : 1);
assert.equal(foldThreads(chain).get('m').messages[0].body.text, 'second', 'an edit of an edit wins whatever its clock');

// #offline-notice
assert.equal(offlineNotice(0), '');
assert.equal(offlineNotice(1), 'Offline: 1 change waiting');
assert.equal(offlineNotice(3), 'Offline: 3 changes waiting');

// #offline-outbox: only a validation refusal (400, 403, 409) drops an event; any other failure keeps it to resend.
const httpStart = runtime.indexOf('function httpTransport()');
const httpEnd = runtime.indexOf('\n}\n', httpStart) + 2;
for (const [status, outcome] of [[200, 'stored'], [400, 'refused'], [403, 'refused'], [409, 'refused'], [404, 'kept'], [500, 'kept'], [503, 'kept']]) {
  const transport = Function('REVIEW_DIR', 'EMBED_REVIEW_DIR', 'fetch', 'apiPath', 'COMMENT_UI', 'ui', runtime.slice(httpStart, httpEnd) + '; return httpTransport();')(
    'd', false, async () => ({ ok: status < 300, status }), path => '/api/' + path, false, { dir: null });
  const got = await transport.postEvent({ name: 'n', body: {} }).catch(() => 'kept');
  assert.equal(got, outcome, 'status ' + status);
}

// #anchoring-states: the service place wins; an element mark sits on the key place.py gives it now. On a page that is no
// prototype mockup (PROTOTYPE_ROUTE null).
const placeStart = runtime.indexOf('function placedMark(e)');
const placedMarkOn = route => Function('PROTOTYPE_ROUTE', runtime.slice(placeStart, runtime.indexOf('\n}\n', placeStart) + 2) + '; return placedMark;')(route);
const placedMark = placedMarkOn(null);
const elementMark = { anchorId: 'b', target: { type: 'element', key: 'p[1]' } };
assert.deepEqual(placedMark({ body: elementMark, place: { anchorId: 'b', state: 'kept', key: 'p[2]' } }).target, { type: 'element', key: 'p[2]' },
  'a paragraph inserted before the marked one moves the pin with it');
assert.equal(placedMark({ body: elementMark, place: { anchorId: 'b', state: 'kept', key: null } }).target, null, 'no current key: the block');
assert.deepEqual(placedMark({ body: { anchorId: 'b', target: { type: 'text', key: 'old' } }, place: { anchorId: 'b', state: 'changed', quote: 'new' } }).target,
  { type: 'text', key: 'new' });
assert.equal(placedMark({ body: elementMark, place: { anchorId: 'b', state: 'gone' } }).target, null);
const datum = { anchorId: 'c', target: { type: 'datum', key: 'Q1' } };
assert.deepEqual(placedMark({ body: datum, place: { anchorId: 'c', state: 'kept' } }).target, datum.target, 'a chart mark keeps its own target');
assert.equal(placedMark({ body: elementMark }), elementMark, 'no place: the event as written');
// mockups #prototype-marks: on a prototype mockup's page a mark resolves on the route as it now runs, never by the place
// the service gives it in the mockup file.
assert.equal(placedMarkOn('/report')({ body: elementMark, place: { anchorId: 'b', state: 'gone' } }), elementMark, 'a prototype mark as written');

// #offline-outbox, #offline-notice, in the browser: the spec page keeps the event list it last loaded and shows it while
// the review service cannot list; an answer holding no event list (400 with an error object, or 200 with one) is never
// kept, each failing read showing one status line; a comment saved while the service cannot store it reads Offline: 1
// change waiting, shows beside the kept thread across a reload, and is stored once the service answers. The QA fixture's
// accept-open-thread collection (tests/fixtures/qa reset.sh + spools.py): Later only, Papaya's comment Filter by region
// too? and the agent's reply, on the fixture service (serve.py), in headless Chromium, the service made unreachable for
// the page by failing its requests in the browser. Needs PLAYWRIGHT_CORE=<path to playwright-core>.
{
  const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');
  const fixture = resolve(root, 'tests/fixtures/qa');
  const qaRoot = mkdtempSync(join(tmpdir(), 'review-state-'));
  const env = { ...process.env, QA_ROOT: qaRoot, QA_FIXTURE: fixture, QA_REPO_SPEC_CHAT: root };
  let server = null;
  let browser = null;
  const stop = () => { if (server) try { process.kill(-server.pid); } catch {} };
  process.on('exit', stop); // also when a step throws before the finally below
  try {
    execFileSync('sh', [join(fixture, 'reset.sh')], { env, stdio: 'ignore' });
    const port = await new Promise(res => { const s = createServer(); s.listen(0, '127.0.0.1', () => { const p = s.address().port; s.close(() => res(p)); }); });
    const service = `http://127.0.0.1:${port}`;
    server = spawn('python3', [join(fixture, 'serve.py'), join(qaRoot, 'serve/registry.toml'), String(port)], {
      stdio: 'ignore', detached: true,
      env: { ...env, HOME: join(qaRoot, 'home'), XDG_STATE_HOME: join(qaRoot, 'state'), XDG_CONFIG_HOME: join(qaRoot, 'config'), HERDR_SOCKET_PATH: '' },
    });
    const address = `${service}/accept-open-thread/docs/specs/later-only.spec.html`;
    const deadline = Date.now() + 60_000; // the service's registry check, under load (runtime-review-place.mjs)
    for (;;) {
      try { if ((await fetch(address)).ok) break; } catch {}
      if (Date.now() > deadline) throw new Error('fixture service did not start');
      await new Promise(r => setTimeout(r, 100));
    }
    browser = await chromium.launch();
    const page = await (await browser.newContext({ viewport: { width: 1280, height: 800 } })).newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(String(e)));
    // The conversation's threads, each its comment's text and its receipt (Done: the agent's reply answered it as done); the status line; the offline notice.
    const shown = () => page.evaluate(() => ({
      threads: [...document.querySelectorAll('#hx-threads .hx-entry[data-thread]')].map(t =>
        [t.querySelector(':scope > .hx-msg .hx-text')?.textContent, t.querySelector('.hx-receipt')?.textContent]),
      status: document.getElementById('hx-status')?.textContent,
      offline: document.getElementById('hx-offline')?.textContent || '',
    }));
    const until = async (check, what, ms = 8000) => {
      for (const end = Date.now() + ms; Date.now() < end; await new Promise(r => setTimeout(r, 100))) if (await check(await shown())) return;
      assert.fail('timed out: ' + what + ' ' + JSON.stringify(await shown()));
    };
    const KEPT = [['Filter by region too?', 'Done in 9 s']]; // sent 00:00:01, answered done 00:00:10 (spools.py)
    const listing = '**/api/events?dir=*';
    // The page loaded again with each read of its events answered by `answer` (a route handler), its saves passed on.
    const reloadWith = async answer => {
      await page.unroute(listing);
      await page.route(listing, route => route.request().method() === 'GET' ? answer(route) : route.continue());
      await page.reload();
    };

    await page.goto(address);
    await until(s => s.status.startsWith('connected') && JSON.stringify(s.threads) === JSON.stringify(KEPT), 'the thread loads');

    // The service unreachable: the page shows the thread it last loaded, with one status line.
    await reloadWith(route => route.abort('connectionrefused'));
    await until(s => s.status === 'event sync failed: Failed to fetch', 'the failing read');
    assert.deepEqual((await shown()).threads, KEPT, 'the kept thread shows while the service is unreachable');

    // An answer holding no event list is never kept: after each, the unreachable service still shows the kept thread.
    for (const [status, line] of [[400, 'event sync failed: review service answered 400'], [200, 'event sync failed: review service answered no event list']]) {
      await reloadWith(route => route.fulfill({ status, contentType: 'application/json', body: '{"error": "bad dir"}' }));
      await until(s => s.status === line, line);
      assert.deepEqual((await shown()).threads, KEPT, line + ': the kept thread still shows');
      await reloadWith(route => route.abort('connectionrefused'));
      await until(s => s.status === 'event sync failed: Failed to fetch', 'the failing read after ' + status);
      assert.deepEqual((await shown()).threads, KEPT, 'nothing was kept from the ' + status + ' answer');
    }

    // #offline-notice: a comment saved while the service stores nothing reads Offline: 1 change waiting, and shows beside
    // the kept thread across a reload; once the service answers it is stored and the notice goes.
    await page.unroute(listing);
    await page.route(listing, route => route.abort('connectionrefused'));
    await page.click('#hx-mode');
    await page.click('p[data-anchor="filter-team"]');
    await page.fill('.hx-composer textarea', 'Kept while offline.');
    await page.click('.hx-composer [data-act=save]');
    await until(s => s.offline === 'Offline: 1 change waiting', 'the offline notice');
    await page.reload(); // its reads and its save still fail
    await until(s => s.offline === 'Offline: 1 change waiting' && s.threads.length === 2, 'the notice and both threads after a reload');
    assert.deepEqual((await shown()).threads, [...KEPT, ['Kept while offline.', 'Waiting to send']], 'the kept thread and the waiting comment');
    await page.unroute(listing);
    await until(s => s.offline === '' && s.status.startsWith('connected'), 'the comment sent once the service answers', 15000);
    const spool = join(qaRoot, 'site/accept-open-thread/docs/specs/later-only.spec.html.review/human');
    const stored = readdirSync(spool).filter(n => n.endsWith('.json')).map(n => JSON.parse(readFileSync(join(spool, n), 'utf8')))
      .filter(e => e.event === 'comment').map(e => e.text);
    assert.deepEqual(stored.sort(), ['Filter by region too?', 'Kept while offline.'], 'the service stored the comment');
    assert.deepEqual(errors, [], 'no page errors');
  } finally {
    try {
      if (browser) await browser.close();
    } finally { // a close that rejects still stops the server and removes the fixture
      stop();
      rmSync(qaRoot, { recursive: true, force: true, maxRetries: 5 });
    }
  }
}

console.log('runtime review-state tests passed');
