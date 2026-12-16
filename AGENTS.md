# AGENTS.md

Spec Chat: visual HTML specs annotated in the browser, addressed by a coding
agent. This file owns repo commands, test runner, validators, spec format,
and conventions.

## Repo layout

```
docs/specs/          canonical *.spec.html, one per capability
docs/specs/.viz/     shared runtime + vendored libs
docs/specs/.style/   shared visual-spec styles
skill/shape-spec/    shaping skill, validator, references
skill/review-spec/   review skill, review-host, watch, server assets
scripts/             install-spec-chat (onboarding entry point), design-set-sync
                     eval-fixture: the one builder of an eval case's fixture dir from a commit (--help)
evals/               skill eval cases in the octo-feather kit's eval schema, never in just check or CI:
                     evals/build-fixture COMMIT, then octo-feather-qa --evals "$PWD/evals" --case ID --runs 3
design-set.toml      the one pin of the shared design set
tests/               all tests (Python, Node, shell)
DESIGN.md            consensus design document
```

## Commands

### Run all tests (serial, CI-identical): the gate

```sh
just check                  # every test file
just test tests/<name>.py   # the files named (any of .py, .sh, .mjs), same run
```

Both run `scripts/run-tests`, the one definition of the run: which files, in
what order, serially, and what fails it (its header). CI's test job runs
`just check` (`.github/workflows/test.yml`). Without `just`,
`scripts/run-tests [FILE...]` from the repo root is the same run.

There is no fast tier (`just fast`): nothing in this python3/node/sh stack
picks the tests a change can affect from recorded coverage, so `just check`
is the gate on every head: the kit's integrate, finding no `fast` recipe, runs
it in full each time.

A test stops what it starts, also when it fails: a server it starts names the
run directory (its TMPDIR) on its command line, and `tests/leftover-processes`
fails the file that leaves one running. On exit `python3` removes the run directory, only one directly
in `/tmp`; `rm -rf` on a variable path stops agents on a permission prompt.

### Tag a test with the criteria it proves

A tag is the line `Criterion: <spec>#<anchor>` in a test file's header (its leading comment and blank lines), in
its comment syntax: `# Criterion: ...` in `.py` and `.sh` (above a Python file's docstring), `// Criterion: ...` in
`.mjs`. `<anchor>` is the `data-anchor` of a `data-acceptance-criterion` element of `docs/specs/<spec>.spec.html`.

```sh
scripts/run-tests --criteria [FILE...]
```

Its two hooks are `SPEC_CHAT_TEST_PREFIX` and `SPEC_CHAT_TEST_RESULTS`. What `--criteria` prints and what each hook
does: the header of `scripts/run-tests`.

### Run a single test

```sh
# Python (unittest)
python3 tests/<name>.py

# Node
node tests/<name>.mjs

# Shell
sh tests/<name>.sh
```

### Validate a spec

```sh
python3 skill/shape-spec/scripts/validate-style.py <repo-root> <spec.html> <base-ref>
```

Structural gate for shaped specs: checks style provenance, story declarations,
anchor coverage, and section contract. Run after every spec commit; stop on
failure.

## QA capture

`qa.toml` at the repo root declares the QA capture target: the review server on the `tests/fixtures/qa/` fixture, a second review server on that fixture, and that fixture's test host (`host.py`), which serves either server's pages at another address in a frame with no origin, or unframed at its own origin, and on `/named/` names its frame and clears the name once the page has loaded. The review-unwatched service serves the serve-unwatched registry, which has no wake provider: no-watch's owner runs no waiting loop, watch-loop's is the waiting loop a test starts on its row's review root and cursor, and no-owner is registered nowhere, its folder served by a review server of its own with no registered owner (`reset.sh`). The live-text and live-text-place collections hold no review state: a test edits their report spec while its page is open, as the agent does (`reset.sh`); so do live-text-held and live-text-lands while a comment is placed on it, and live-text-thread while its thread on the export sentence is open, and accept-follows' test commits the edit its checkout holds uncommitted while its page is open (`reset.sh`, `spools.py`), and the mockup-live-step collection, a walkthrough collection, holds none either: a test edits its Team panel while its page is open at a step (`reset.sh`, `spools.py` WALKTHROUGHS). The rule-pending collection's report spec gains a sentence whose rule check the fixture's general LLM holds unanswered until the service stops, then records nothing, so its rule check stays pending while the page is open; rule-answer's gains another, whose rule check it answers a few seconds after its first ask (`spools.py` HELD, `serve.py`). The rule-main-only collection, its own project, registers the report spec alone, its origin/main the base commit, which holds the onboarding rule's home, so only its project's main holds that home, while qa-fixture's lane serves it, as qa-1 and the other collections registering the four specs do (`reset.sh`). The reply-changes collection holds a comment on the report spec's context that the agent answered, by emit-reply.sh, after rewriting a paragraph in another section far below it; live-reply's and live-done's hold a sent comment a test answers as the agent while its thread is open (`spools.py` REPLY_CHANGES). The comment-layer collections hold host pages that load the layer (`panes.py`). The Jev collections: jev-down's report spec gains a criterion whose coverage question the fixture's Jev and general LLM both fail, and jev-move's and jev-move-all's hold sent comments on passages an edit moved, which the fixture's Jev places in the section they moved to (`spools.py` JEV_DOWN, MOVED, `serve.py`). The mockup collections register `report-page.spec.html`, whose mockup set lists the fixture repo's data (`fixtures/weekly-totals.json`) in the pinned design set's tokens (`reset.sh`, `spools.py`); the walkthrough collections add drawn screens whose style draws each step from `data-at`, Team panel walking three steps and Export flow six, some with questions on the mockup (`spools.py` WALKTHROUGHS, `walkthrough.mockup.template.html`), and the one-screen collection's set holds Report page alone (`spools.py` ONE_SCREEN). The threads collections seed the conversations `threads.spec.html`'s criteria start from (`spools.py` THREADS); the stage lanes and host pages, the stage the box names for each lane, which `serve.py` tells a service with no evidence provider and the evidence service declares (`spools.py` STAGES, `panes.py` STAGE); the video ones and `layer-video`'s host page show a short video of the report page (`report-video.spec.html`, `panes.py` VIDEO), the first round's recording (`videos/`). The test shell (`shell.py`) holds the review server's pages beside its comment UI page, or its own native page, a factory floor drawn on a canvas that speaks the shell messages with no Spec Chat script and makes a picture of a boxed spot; the review server's registry names its origin as a shell, and a second test shell at another origin is named nowhere; the shell collections seed what `shell.spec.html`'s criteria start from (`spools.py` SHELL, `panes.py`). The fixture's running prototype (`prototype.py`), a qa.toml service on loopback, serves the weekly report route only at its root, with helmet's default policy and frame options, its page loading its script and style by absolute paths and opening the team its address names, and its team table at another route; the prototype collections' rows name it, as the lane command's `--prototype` does, so a review server of their own, private on loopback, serves it at each one's prototype origin, `<slug>-prototype.localhost` at its port, and their mockup set adds a prototype mockup of it committed in two rounds, each round's videos in its spool (`spools.py` PROTOTYPES, `videos/`); the live collections' rows name the same prototype run live on prototype-updated's code (`prototype.py <port> <code>`), its report showing that code's line and a field saving a weekly goal and reloading itself over its own WebSocket as that code changes, and it answers a WebSocket message and streams a route in parts (`spools.py` PROTOTYPE_LIVE); prototype-own-chrome's row names that review server itself, the lane's own review service as its prototype, and its set adds a prototype mockup of its Report spec page (`spools.py` OWN_CHROME). The checkouts hide spools from Git (`reset.sh`), so a prototype runs from a clean commit but in prototype-commit-working, whose checkout holds an uncommitted change, and prototype-commit-root, whose row names, as the lane command's `--prototype-root` does, a checkout of its own a commit ahead (`spools.py` PROTOTYPE_WORKING, PROTOTYPE_ROOTS). prototype-no-video's spool holds no video, and prototype-unreachable is reviewed behind the fixture's login front (`front.py`), a qa.toml service before the prototype collections' review server that asks each browser to log in once at each address by a cookie per host, the server's own and each prototype origin alike, then passes each request on with its host kept (`spools.py` NO_VIDEO, UNREACHABLE). live-no-channel's row names the prototype run on its own code with no connection kept open (`prototype.py <port> <code> --no-reload`), its agent committing a change and answering its comment as done once the open page has checked its file twice; accept-uncommitted-prototype's names a checkout of its own holding an uncommitted change, the rest of its lane settled; live-loop is on a service of its own naming a range of prototype ports and, as its public base, an HTTPS front forwarding them (`port-front.py`), its agent making the change each comment asks for (`spools.py` NO_CHANNEL, ROOT_WORKING, LIVE_LOOP). The directions collections show a first round's two directions: in the prototype ones that mockup names the team table's route as its other direction, with no round video, and in the drawn one Team panel draws the table's own frames beside its own (`spools.py` PROTOTYPE_DIRECTIONS, DRAWN_DIRECTIONS); the kept one shows the round after a Pick of the table handed off and answered, that mockup the table's route alone (`spools.py` KEPT_DIRECTIONS).

## QC contract

`qc.toml` at the repo root is the app-driver contract the octo-feather kit's QC and verify steps read, in the kit's
format 2: the review server as its entry, the review service on the QA fixture with its ready path, the fixture and
its reset, and the values drives use. Its fixture reset and review service run the same scripts as `qa.toml`'s
(`tests/fixtures/qa/reset.sh`, `tests/fixtures/qa/review.sh`), so the two never hold two copies of a command; the
caller's `QA_ROOT` (the state root) and `PORT` reach them, as its comments say; so do its `[demo."<spec>#<id>"]` entries,
which run a browser test as a criterion's demo, and its `[browser]` pin. Its tagged-test keys: `tags`, and `[capture]`
`prefix_env`, `results_env`, `browser` (Commands, Tag a test). Validate it after every change:

```sh
octo-feather-contract .
```

It prints `ok (format 2)` and exits 0.

## Browser tests

Twenty-seven tests need headless Chromium via `playwright-core`:

- `tests/runtime-pin-marker.mjs` (pin placement and clearance)
- `tests/runtime-jev-popover.mjs` (Jev popover positioning)
- `tests/runtime-comment-target.mjs` (comment-mode block buttons and keyboard activation)
- `tests/runtime-review-live.mjs` (shared review state between reviewers' pages; each comment sent as written with its own hand-off, receipt Sent, and no Hand off button; a typed comment kept in the browser as a draft as the page is left by its back link and shown in its box on coming back, sending nothing; a comment sent on a plain folder `review-serve.py` serves on loopback, and on that spec opened as a plain file with its folder granted; same-second comments, a reply after a reload, and the Jev off note on a box with no Jev key)
- `tests/runtime-jev-page.mjs` (Jev on the spec page through the QA fixture's Jev collections: Jev unavailable in a marker's popover with its sentence on hover, Move comment here and Move all (n) each sending its moved comment)
- `tests/runtime-review-place.mjs` (marks through agent edits on the QA fixture collections)
- `tests/runtime-answer-buttons.mjs` (answer buttons send a comment and show the chosen mark; on a phone the toolbar's note counts its open thread)
- `tests/runtime-served-host.mjs` (a page served at another address, in a frame with no origin, through the QA fixture's test host; at phone width, the review panel's one hand-off bar in the bottom toolbar, served directly and in that frame across a reload; the frame's reviewer and unsent changes across two review services, and in a frame the host names)
- `tests/runtime-arrival.mjs` (arrival at an anchor on the QA fixture's report spec: an address naming it, or Go to moving the address, giving it the open-TBD highlight beside the open TBDs, an arrival on the open page bringing it into view, and an address naming no anchor leaving the open TBDs alone)
- `tests/runtime-own-address.mjs` (a spec page whose base address names another spec, served directly and at a host's address, reading that spec's spool and following that spec at the base address's origin, its location unmoved; its addresses answered by the test, no service)
- `tests/runtime-comment-layer.mjs` (the comment layer on the QA fixture's host pages: served directly, at another origin, and in a frame with no origin, each comment sent with its own hand-off, receipt Sent, and no Hand off button; each item's row at its own corner, scrolled, after an item above it grows, and in an app shell when the host shows an element above it)
- `tests/runtime-spec-surface.mjs` (the spec page as one surface on the QA fixture's collections: top line, unboxed header, keys in tooltips, line icons, sentence-case pills; the review panel's one hand-off control on a desktop and a phone: its note counting open threads, Next TBD with its count stepping through the open TBDs and wrapping, the open TBDs highlighted, Accept spec once the spec can be accepted, and the note of what it waits on while a thread is done or its checkout holds an uncommitted change (prompt-first-shaping #finish-current), no Hand off; the reader's place across reloads and an address anchor under the top line; the error overlay at the top before the chrome mounts, then under the top line on a desktop and a phone, one counted line per distinct error, the page following its height, the phone's hand-off control in full with its note, hidden under the open phone panel; an embed host and file:// without the top line, the overlay at the top and the page and dock under it)
- `tests/runtime-live-text.mjs` (the spec page following the agent's edits on the QA fixture's live-text collections and accept-stale, as review-state #live-text and #live-text-place and prompt-first-shaping #finish-current state)
- `tests/runtime-reply-changes.mjs` (an agent's reply on the spec page through the QA fixture's reply-changes, live-reply, and live-done collections: its changed passages listed under it by section and highlighted while its thread is focused, a press bringing a far passage into view with the thread open, a passage a later edit removed listed as removed; a reply and a done mark emit-reply.sh writes shown on the open thread within 2 seconds, as review-state #reply-changes, #reply-changes-shown, and #live-agent state)
- `tests/runtime-live-hold.mjs` (the edited text waiting while a comment is placed and landing once it is sent, an open thread kept through a rewrite of its quote, and Accept spec following the agent's commit, on the QA fixture's live-text-held, live-text-lands, live-text-thread, and accept-follows collections, as review-state #live-text-hold and prompt-first-shaping #finish-live state)
- `tests/runtime-review-state.mjs` (the review-state model, then on the QA fixture's accept-open-thread spec page: the event list it last loaded shown while the review service cannot list, an answer holding no event list never kept, one status line per failing read, and a comment saved while the service stores nothing reading Offline: 1 change waiting across a reload, stored once the service answers)
- `tests/runtime-mockup-live.mjs` (a drawn mockup page following the agent's edit to its mockup at the step it shows, on the QA fixture's mockup-live-step collection, as mockups #review-banner states: both frames within 2 seconds, the step bar pressed, no notice or Reload button)
- `tests/runtime-no-agent.mjs` (the no-agent notice on the QA fixture's serve-unwatched collections, as host-wake #wake-watching states: the panel head, a phone's status line, and above a comment box while no agent watches, kept with the receipt Sent a minute after a comment, and on a spec a review server serves with no registered owner; no notice while the owner's waiting loop holds the collection, and a comment sent there handed off, waiting for agent)
- `tests/runtime-review-index.mjs` (the review index as quiet rows on the QA fixture's review services: status marks, a done thread's Reply waiting, title column, gate word under the title on a phone, dark, focus ring; Find on review-sections: by title, spec name, and lane key, no match, Escape, emptying, reload, and on a phone)
- `tests/runtime-review-index-live.mjs` (the open review index following what it lists with no reload, on the QA fixture's review services: a row's counts within 5 s of a resolve in a second browser, with the reader's scroll place, keyboard focus, and an open Settled kept; a lane registering a new spec while Find holds a lane's key, Find keeping its text and filter)
- `tests/runtime-spec-mockups.mjs` (the spec page over its mockup set, on a desktop and a phone: See mockup chips and opening the mockup at the illustrating part or step; the Screens index under the header, its rows, and opening a screen from it; Accept spec waits on open mockup threads and questions, which the panel lists as links, and names each mockup with its version)
- `tests/runtime-conversation.mjs` (threads as one conversation on the QA fixture's threads collections, on a desktop and a phone: the stream's order, sides, chips, folded replies, the focused thread in the panel and as a sheet, receipts (a comment sent reading Sent, and Waiting to send while offline; one the agent answered as done reading Done with how long it took, Resolve on its bubble folding it to one line, and a reply sending it back to the agent), waiting dots, question bubbles, pin and receipt colors, and an anchored item's conversation through the comment layer; comments at a moment of a video, with a dragged box, its chip and rail returning to it, on a spec page and through the comment layer; each message's stage tag beside its author, on a lane's page and a host page's item naming a lane, and a reply taking its thread's lane)
- `tests/runtime-mockup-page.mjs` (a mockup page over its own fixture mockup sets, on a desktop and a phone: frames side by side or stacked, each scaled whole; any element or an anchored region as a comment target, each comment sent as written with its own hand-off and receipt Sent; the one hand-off control, its bar's note of open threads and no Hand off button; the owner's reply; the agent's edit shown in the frames by itself, with no notice, and marks that follow it; Before and After against the base, New since the base, and an unchanged mockup; arrival at a part ringed; a walkthrough's step bar, Play, a step pressed or reached by pressing a part, and the phone step bar; threads at a step and their chips; questions on the mockup, their marks, Next TBD, and answers by a button or in words, each sent as written, and a question's sheet on a phone; Previous and Next around the screen's place in its set, by press, tap, and arrow key, on a phone at the end of the row under the range, with and without Before and After, and the arrow keys left to a field, the step bar, and a video; a typed comment, reply, and Reply and reopen kept in the browser as drafts however the page is left, by Previous, Next, an arrow key, the spec link, or Back, sending nothing, and shown in their boxes on coming back, and an Edit left as it opened keeping nothing; a set of one and a screen added)
- `tests/runtime-prototype.mjs` (a running prototype as a screen's mockup, through the QA fixture's prototype collections and its running prototype: the route framed at desktop and phone width at the lane's own prototype origin through the review service's prototype proxy, held across the two origins by the shell messages; a product serving its page, script, and style only at its root, styled and running, under helmet's default policy and one allowing no inline style; a step reached by a page a step's action loads, by the step bar and pressing through; a front that does not answer the prototype origin; the lane's own review service run as its prototype, its spec page held by its own runtime with no review panel or toolbar, and a comment on a criterion pinning it; a comment on a button at a step, pressing through to the next step, the browser's reload at a step with no Reload frames, Prototype not running, Prototype not reachable behind the fixture's login front and Open prototype, the product run live reloading itself in both frames over its own WebSocket as its code changes, with no notice, a product keeping no connection open loaded again in both frames once its comment is answered as done, the live loop through an HTTPS front forwarding a range of ports, a comment's change showing in both frames and its receipt Done with its duration, Accept spec held while the prototype's own checkout holds an uncommitted change, and a goal typed and saved in its desktop frame, a page at the prototype origin using the product's WebSocket and its answer streamed in parts, the top line's Prototype at the commit the prototype runs from, a working copy of it, or another checkout's, and each round's videos under the frames with Earlier rounds and Before, or none, a comment at a moment of a round's video, on a desktop and a phone)
- `tests/runtime-shell.mjs` (pages a shell holds, through the QA fixture's test shell at an origin the fixture box names and at another: a held spec page, mockup page, and host page beside the comment UI page, on a desktop and a phone and in frames with no origin; the shell messages and their fields; pick, show, marks, a comment sent with its own hand-off and no Hand off button, Accept spec, answers, close, and a late hello; a phone shell's comment UI page taking the name its browser id's earlier events carry, from the first by file name, and a page with storage keeping its own; a held page's video picked at a moment and with a box, and shown there; a box on a held host page's thing shown there; the shell's native canvas page: its thing's conversation and pins, a box dragged across it with its picture, kept and shown in the focused thread, loaded by its file)
- `tests/runtime-directions.mjs` (a screen's first round showing its directions, through the QA fixture's directions collections, its running prototype, and a drawn screen, on a desktop and a phone: side by side, each under its name and gives-up line with the agent's pick and its reason; the Desktop and Phone toggle, and a part the address names or the kept place across a reload shown at its viewport; Pick sending the reviewer's answer on the directions list as written, Your pick, the newest standing across a reload, and the answer in the panel; the other direction taking no comment and no step, by pointer or keyboard; Accept spec with no Pick pressed; the Screens index's directions count)
- `tests/runtime-mockup-settle.mjs` (fitting that settles in one pass on the QA fixture's drawn and prototype mockup pages, a prototype's route sizing its frame from its own origin by the shell messages, with a desktop browser's scrollbars shown: no error overlay as the window narrows to phone width and widens again, the review panel opens and closes, the step bar or a press moves the frames through a walkthrough, a prototype's content grows past the screen, and its root is as tall as its viewport inside the body's margin, settling at the screen's height plus that excess; a route with no doctype; content shrinking again inside a root as tall as its viewport and in a route with no doctype; a route its script sizes from its viewport, by innerHeight, a --vh property, or the visual viewport, settling the same, as tall again once loaded at an earlier step, and following content that grows on its own; a load of another origin leaving no gap under its frame; the frames side by side, each scaled whole)

They read `PLAYWRIGHT_CORE` to locate the package:

```sh
PLAYWRIGHT_CORE=/path/to/node_modules/playwright-core node tests/runtime-pin-marker.mjs
```

Install `playwright-core` once per box and point `PLAYWRIGHT_CORE` at it. A captured browser test (`qc.toml`
`[capture] browser = true`) also needs `PLAYWRIGHT_CORE` exported by the gate's caller: the capture gives its sandbox
the pinned browser, not playwright-core (0xTomDaniel/octo-feather#1632). `qc.toml`'s browser demos
(`tests/fixtures/browser-demo.sh`) take it, when `PLAYWRIGHT_CORE` is unset, from the release `qc.toml` pins installed
outside any repo and cache, which the qc sandbox reaches:
`npm install --prefix "${XDG_DATA_HOME:-$HOME/.local/share}/octo-feather/node/playwright-core@1.64.1" playwright-core@1.64.1`. CI
installs its own (`npm install --no-save --prefix /tmp/pw playwright-core` then
`playwright-core install --with-deps chromium`).

All other `runtime-*.mjs` tests run in Node without a browser.

## Runtime copies

`docs/specs/.viz/runtime.js` must be byte-identical to
`skill/review-spec/assets/viz/runtime.js`. This invariant is tested by
`tests/review-spec-scripts.sh`.

Preflight migrates a target's runtime only when it lacks a capability the
runtime's `spec-chat-capabilities` line declares. A runtime change that gives
target pages a capability adds it to that line.

## Design set

`design-set.toml` pins the shared design set (tokens, status marks, line icons, Find field) at one commit.
`scripts/design-set-sync [CLONE]` builds it into the marked design-set regions of `skill/review-spec/assets/viz/runtime.js`
(the chrome CSS, which the review index serves as the same block, the `ICONS` map of the set's line icons the chrome
draws, the `MARKS` map of the set's status marks the review index and the Screens index draw, and the `FIND` map of the
set's Find field, its markup, style, and script, which the review index builds in and no spec page draws; the index
reads each region with the sync's own reader, which `review-serve.py` loads once as `_SYNC`: tests read the set through
it, browser tests through `tests/fixtures/design-set.py`) and of
`skill/shape-spec/assets/style/spec.css` (the document's `--spec-*` values); `--check` only reports. Never edit a
region by hand. Move the set only by changing the pin, then sync and copy both files to `docs/specs/.viz/` and
`docs/specs/.style/`. `tests/design-set.py` checks the copies offline, and against
the pinned commit when `DESIGN_SET_CLONE` names a clone holding it. Nothing fetches the set at run time.

## Spec format

`Spec format: spec-chat`

Canonical specs are `*.spec.html` under `docs/specs/`. The HTML is the spec;
no Markdown counterpart. Shaping uses `skill/shape-spec/`, review uses
`skill/review-spec/`. Specs describe target state only; no current-state
audits, status lines, ticket links, or migration notes. Behavior belongs in
the spec that already owns it.

## Conventions

- Specs and ADRs name no ticket and no pane.
- One mechanism: extend the existing one before adding a second; a second
  needs a stated reason in the spec.
- No tracker behavior enters Spec Chat (skills, runtime, transport, protocol).
- Shaping commits locally only; pushing, PRs, and issue work belong to the
  caller.
- Review spools (`*.review/`) are gitignored.
- Python tests use `unittest`; run from repo root with
  `PYTHONDONTWRITEBYTECODE=1`.
- Node runtime tests use `node:assert/strict` and `node:test` or standalone
  assertion scripts.
- Shell tests use `set -eu` and exit nonzero on failure.
