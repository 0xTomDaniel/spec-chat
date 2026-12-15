// Criterion: served-pages#acceptance-served-location
// Criterion: served-pages#acceptance-direct-rewrite
// Criterion: served-pages#acceptance-served-move
// served-pages #served (#served-own-address, #served-table, #served-rewrite, #served-move): the runtime's own
// address, given a document whose base address differs from its location and one with none (#proof-served-seam).
// The spool a page reads and the spec it follows: a spec page in headless Chromium, its addresses answered by the test
// (page.route), no service started. Needs PLAYWRIGHT_CORE=<path to playwright-core>.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { dirname, resolve } from 'node:path';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const runtime = readFileSync(resolve(root, 'skill/review-spec/assets/viz/runtime.js'), 'utf8');
const { chromium } = createRequire(import.meta.url)(process.env.PLAYWRIGHT_CORE || 'playwright-core');
const slice = (from, to) => {
  const a = runtime.indexOf(from), b = runtime.indexOf(to, a);
  assert.ok(a >= 0 && b > a, 'runtime exposes ' + from);
  return runtime.slice(a, b);
};

const SERVICE = 'https://specs.example';
const HOST = 'https://bb.example/plugins/servlet/spec-chat/view?u=7'; // where a host serves the page

// A page's location; replaceState moves it, as the browser does.
function place(href) {
  const location = { assigned: [] };
  let current = new URL(href);
  for (const key of ['pathname', 'search', 'hash', 'protocol', 'origin']) {
    Object.defineProperty(location, key, { get: () => current[key] });
  }
  Object.defineProperty(location, 'href', { get: () => current.href, set: value => location.assigned.push(value) });
  const history = { calls: [], replaceState(_, __, url) { history.calls.push(url); current = new URL(url, current); } };
  return { location, history };
}

// The boot constants, with no base element (base address = location) or with one.
function page({ href, base = null }) {
  const { location, history } = place(href);
  const document = { get baseURI() { return base || location.href; }, currentScript: null };
  const code = slice('// served-pages #served-own-address', '\n\n/* ---------------- error overlay');
  const api = Function('document', 'location', code + '; return { OWN_ADDRESS, SPEC_FILE, REVIEW_DIR };')(document, location);
  return { ...api, location, history, document };
}

// #proof-served-first-test, #acceptance-served-location: a spec page whose base address names a spec other than its
// location's reads that spec's spool and follows that spec, at the base address's origin, served directly or at a host's
// address, and never moves its location. In a browser: the fixture's report spec, given a <base>, its every address
// answered here; each request the page makes is recorded.
const SPEC_HTML = readFileSync(resolve(root, 'tests/fixtures/qa/base/docs/specs/report.spec.html'), 'utf8');
const FILES = { '/docs/specs/.viz/runtime.js': ['docs/specs/.viz/runtime.js', 'text/javascript'],
  '/docs/specs/.style/spec.css': ['docs/specs/.style/spec.css', 'text/css'] };
const browser = await chromium.launch();
try {
  for (const href of [SERVICE + '/docs/specs/a.spec.html#intro', HOST + '#served']) {
    const context = await browser.newContext();
    try {
      const requests = [];
      const navigations = [];
      const cors = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Expose-Headers': '*' };
      await context.route(/^https:\/\/(specs|bb)\.example\//, route => {
        const request = route.request(), url = new URL(request.url());
        requests.push(request.method() + ' ' + url.href);
        if (request.method() === 'OPTIONS') return route.fulfill({ status: 204, headers: { ...cors, 'Access-Control-Allow-Headers': '*', 'Access-Control-Allow-Methods': '*' } });
        if (url.href.split('#')[0] === href.split('#')[0]) {
          const html = SPEC_HTML.replace('<head>', '<head>\n<base href="' + SERVICE + '/docs/specs/b.spec.html">');
          return route.fulfill({ status: 200, contentType: 'text/html', body: html, headers: { ...cors, ETag: '"v1"' } });
        }
        if (url.origin === SERVICE && FILES[url.pathname]) {
          const [file, contentType] = FILES[url.pathname];
          return route.fulfill({ status: 200, contentType, body: readFileSync(resolve(root, file)), headers: cors });
        }
        if (url.href === SERVICE + '/docs/specs/b.spec.html') return route.fulfill({ status: 200, contentType: 'text/html', body: '', headers: { ...cors, ETag: '"v1"' } });
        if (url.pathname === '/api/events') return route.fulfill({ status: 200, contentType: 'application/json', body: '[]', headers: cors });
        return route.fulfill({ status: 404, contentType: 'application/json', body: '{}', headers: cors });
      });
      const tab = await context.newPage();
      tab.on('framenavigated', frame => { if (frame === tab.mainFrame()) navigations.push(frame.url()); });
      const events = tab.waitForRequest(r => r.url().startsWith(SERVICE + '/api/events?'), { timeout: 15000 });
      const followed = tab.waitForRequest(r => r.method() === 'HEAD' && r.url() === SERVICE + '/docs/specs/b.spec.html', { timeout: 15000 });
      for (const pending of [events, followed]) pending.catch(() => {}); // awaited below; a failure before then reports its own
      await tab.goto(href);
      const read = new URL((await events).url());
      assert.equal(read.searchParams.get('dir'), 'docs/specs/b.spec.html.review', href + ': reads the base address spec\'s spool');
      await followed; // follows the base address spec, at the base address's origin
      // A later check of its spec: the page has run its loops again, and still names only the base address spec.
      await tab.waitForRequest(r => r.method() === 'HEAD' && r.url() === SERVICE + '/docs/specs/b.spec.html', { timeout: 15000 });
      assert.deepEqual(requests.filter(r => /a\.spec\.html\.review|a\.spec\.html%2E|dir=docs%2Fspecs%2Fa\.spec/.test(r)), [],
        href + ': nothing names its location\'s spec spool');
      assert.equal(tab.url(), href, href + ': its location unchanged');
      assert.deepEqual(navigations, [href], href + ': no script moves the location');
    } finally {
      await context.close();
    }
  }
} finally {
  await browser.close();
}

// A page served at another address: location is the host's, base address the service's.
{
  const p = page({ href: HOST + '#served', base: SERVICE + '/docs/specs/b.spec.html?focus=changes&base=abc#ignored' });
  assert.equal(p.OWN_ADDRESS.href, SERVICE + '/docs/specs/b.spec.html?focus=changes&base=abc', 'fragment aside');
  assert.equal(p.OWN_ADDRESS.protocol, 'https:');
  assert.equal(p.OWN_ADDRESS.searchParams.get('base'), 'abc', 'focus and baseline come from its query');
  assert.equal(p.REVIEW_DIR, 'docs/specs/b.spec.html.review');
}

// No base element: own address is the location, fragment aside.
{
  const p = page({ href: SERVICE + '/docs/specs/a.spec.html?focus=changes#intro' });
  assert.equal(p.OWN_ADDRESS.href, SERVICE + '/docs/specs/a.spec.html?focus=changes');
  assert.equal(p.REVIEW_DIR, 'docs/specs/a.spec.html.review');
}

// mockups #prototype-route: a prototype page the proxy serves at its lane's prototype origin takes the service from its
// layer tag's own address on the service (comment-layer #load) and that origin from the tag, whatever <base> the page
// sets.
const PROTOTYPE = 'https://acme-prototype.specs.example/'; // SERVICE's, for the lane acme
function layerPage({ base, prototype }) {
  // The tag's src as the proxy writes it: an absolute address on the service.
  const currentScript = { src: SERVICE + '/static/comment-layer.js', dataset: prototype ? { specChatPrototype: prototype } : {},
    hasAttribute: () => false };
  const code = slice('// served-pages #served-own-address', '\n\n/* ---------------- error overlay');
  return Function('document', code + '; return { OWN_ADDRESS, LAYER_SERVICE, PROTOTYPE_BASE };')({ baseURI: base, currentScript });
}
{
  const p = layerPage({ base: PROTOTYPE + 'assets/', prototype: PROTOTYPE });
  assert.equal(p.OWN_ADDRESS.href, PROTOTYPE + 'assets/', 'the page set its own base');
  assert.equal(p.LAYER_SERVICE.href, SERVICE + '/', 'the service, from the tag');
  assert.equal(p.PROTOTYPE_BASE.href, PROTOTYPE, 'the prototype origin, from the tag');
  assert.equal(layerPage({ base: HOST }).PROTOTYPE_BASE, null, 'a host page the layer runs on is no prototype page');
}

// Turning on focus on changes: choosing a base (#served-rewrite).
function focusPage({ href, base = null, mockupSpec = null }) {
  const p = page({ href, base });
  const shown = [];
  const env = {
    OWN_ADDRESS: p.OWN_ADDRESS, location: p.location, history: p.history, MOCKUP_SPEC: mockupSpec,
    showMockupBase: baseline => shown.push('mockup ' + baseline.base),
    state: { range: { loading: false, baseline: null, loaded: new Map() } },
    document: { getElementById: () => null, querySelectorAll: () => [], body: { classList: { remove: () => {} } } },
    setRangeError: () => {}, clearJev: () => {}, openRangePicker: () => {}, renderRangeBar: () => {},
    requestJev: base => shown.push('jev ' + base),
    markIssueFocus: (_, baseline) => shown.push('focus ' + baseline.base),
    fetchBaseline: async base => ({ base: base + '-full', html: null }),
    AbortController, setTimeout: () => 0, clearTimeout: () => {},
  };
  const code = slice('function rewriteAddress(', '\n\nfunction mountRangeBar(')
    + '\n' + slice('function clearGitFocusForReading(', '\n\nfunction setReadingView(');
  const api = Function(...Object.keys(env), code + '; return { selectRangeBase, clearGitFocusForReading };')(...Object.values(env));
  return { ...p, ...api, shown };
}

// #acceptance-served-location: served at another address, the page leaves its location unchanged.
{
  const p = focusPage({ href: HOST + '#served', base: SERVICE + '/docs/specs/b.spec.html' });
  await p.selectRangeBase('abc');
  assert.deepEqual(p.shown, ['focus abc-full', 'jev abc-full'], 'the page shows the changes against the chosen baseline');
  assert.deepEqual(p.history.calls, [], 'no address rewrite');
  assert.deepEqual(p.location.assigned, []);
  assert.equal(p.location.href, HOST + '#served', 'location unchanged, so a reload opens the address the host served');
  assert.equal(p.OWN_ADDRESS.searchParams.get('focus'), 'changes', 'what the page shows follows the choice');
  assert.equal(p.OWN_ADDRESS.searchParams.get('base'), 'abc-full');
  p.clearGitFocusForReading();
  assert.deepEqual(p.history.calls, [], 'reading view leaves the location unchanged too');
  assert.equal(p.OWN_ADDRESS.searchParams.get('focus'), null);
}

// #acceptance-direct-rewrite: served directly, the page's address names focus on changes and its baseline.
{
  const p = focusPage({ href: SERVICE + '/docs/specs/a.spec.html?x=1#intro' });
  await p.selectRangeBase('abc');
  assert.deepEqual(p.history.calls, ['/docs/specs/a.spec.html?x=1&focus=changes&base=abc-full#intro']);
  assert.equal(p.location.href, SERVICE + '/docs/specs/a.spec.html?x=1&focus=changes&base=abc-full#intro');
  assert.equal(p.OWN_ADDRESS.href, p.location.href.split('#')[0], 'own address stays the location');
  await p.selectRangeBase('def');
  assert.equal(p.location.search, '?x=1&focus=changes&base=def-full', 'a second choice rewrites again');
  p.clearGitFocusForReading();
  assert.equal(p.location.href, SERVICE + '/docs/specs/a.spec.html?x=1&base=def-full#intro', 'reading view drops focus');
}

// mockups #before-base: on a mockup page a chosen base shows how the mockup compares with it, never focus or Jev.
{
  const p = focusPage({ href: SERVICE + '/docs/specs/mockups/a/01-home.mockup.html', mockupSpec: 'a' });
  await p.selectRangeBase('abc');
  assert.deepEqual(p.shown, ['mockup abc-full']);
  assert.equal(p.location.search, '?focus=changes&base=abc-full', 'its address names the base, as a spec page does');
}

// #served-move: another spec's clause opens by following a link to it, never by setting the location.
function movePage({ href, base = null }) {
  const p = page({ href, base });
  const clicks = [];
  const scrolled = [];
  const body = { children: [], appendChild(el) { body.children.push(el); el.parentNode = body; return el; } };
  const document = {
    body,
    createElement: tag => {
      const el = { tagName: tag.toUpperCase(), href: '', parentNode: null,
        remove() { body.children = body.children.filter(child => child !== el); el.parentNode = null; },
        // A click bubbles to the document's listeners, as a host's link handling sees it, only from inside the page.
        click() { if (el.parentNode) clicks.push({ tagName: el.tagName, href: el.href }); } };
      return el;
    },
  };
  const goToJevTarget = Function('OWN_ADDRESS', 'document', 'location', 'scrollToJevAnchor',
    slice('function goToJevTarget(', '\n\n/* ---------------- Jev markers') + '; return goToJevTarget;')(
    p.OWN_ADDRESS, document, p.location, anchor => scrolled.push(anchor));
  return { ...p, goToJevTarget, clicks, scrolled, body };
}

// #acceptance-served-move: the host's link handling receives a link to that spec's clause.
{
  const p = movePage({ href: HOST, base: SERVICE + '/docs/specs/a.spec.html' });
  p.goToJevTarget('docs/specs/b.spec.html#b-rule');
  assert.deepEqual(p.clicks, [{ tagName: 'A', href: SERVICE + '/docs/specs/b.spec.html#b-rule' }], 'a link at its own address origin');
  assert.deepEqual(p.location.assigned, [], 'never sets its location');
  assert.deepEqual(p.body.children, [], 'the link leaves the page after the click');
  p.goToJevTarget('docs/specs/a.spec.html#a-rule');
  assert.deepEqual(p.scrolled, ['a-rule'], 'a clause in this spec moves within the page');
  assert.equal(p.clicks.length, 1);
}

// Served directly, the same link follows to the same address.
{
  const p = movePage({ href: SERVICE + '/docs/specs/a.spec.html' });
  p.goToJevTarget('/docs/specs/b.spec.html#b-rule');
  assert.deepEqual(p.clicks, [{ tagName: 'A', href: SERVICE + '/docs/specs/b.spec.html#b-rule' }]);
  assert.deepEqual(p.location.assigned, []);
}

console.log('ok runtime-own-address');
