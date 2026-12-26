#!/usr/bin/env python3
"""Regression tests for explicit state transitions across dashboard, runner,
ending, detached logs, and shipping."""

import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parents[1] / 'skills' / 'auto-optimize-code' / 'scripts'
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(HERE))

import autoopt
import run_iteration
import ship
import stages


BENCH = """import json, sys
from pathlib import Path
seed, out, src = sys.argv[1:]
val = float((Path(src) / 'val').read_text())
(Path(out) / 'metrics.json').write_text(json.dumps({'objective': val}))
"""


def call_script(script, *args, ok=True, env=None):
	proc = subprocess.run([sys.executable, str(SCRIPTS / script), *args],
		text=True, capture_output=True, timeout=60, env=env)
	if ok != (proc.returncode == 0):
		raise AssertionError('{}: {}\n{}{}'.format(script, args, proc.stdout, proc.stderr))
	return proc.stdout if ok else (proc.stdout + proc.stderr)


class StateMachineTests(unittest.TestCase):
	def setUp(self):
		tmp = tempfile.TemporaryDirectory()
		self.addCleanup(tmp.cleanup)
		self.base = Path(tmp.name).resolve()
		self.work = self.base / 'search'
		self.root = self.work / 'autooptimize'

	def make_plain_search(self):
		src = self.base / 'src'
		src.mkdir()
		(src / 'val').write_text('10.0\n')
		bench = self.base / 'bench.py'
		bench.write_text(BENCH)
		call_script('autoopt.py', 'init', str(self.work), '--task', 'test',
			'--no-gpu', '--runs', '2', '--objective', 'time', '--direction',
			'min', '--unit', 's', '--copy', str(bench), '--copy',
			str(src / 'val'), '--command',
			'{} bench.py {{seed}} {{out}} {{src}}'.format(shlex.quote(sys.executable)))
		(self.root / 'spec.md').write_text('# Test\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '0'))
		call_script('autoopt.py', 'new', str(self.work), '--id', '1',
			'--parent', '0', '--title', 'faster', '--category', 'MICRO')
		(self.root / 'iterations' / '1' / 'val').write_text('5.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '1'))

	def test_fix1_dashboard_async_races(self):
		if shutil.which('node') is None:
			self.skipTest('node not available')
		js_path = SCRIPTS / 'dashboard' / 'static' / 'dashboard.js'
		harness = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const code = fs.readFileSync(process.argv[1], 'utf8');
const elems = {};
function makeEl(id) {
  if (!elems[id]) elems[id] = {
    id, textContent: '', innerHTML: '', hidden: false, style: { setProperty(){}, removeProperty(){} },
    dataset: {}, attrs: {}, listeners: {}, children: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    removeAttribute(k) { delete this.attrs[k]; },
    addEventListener(k, fn) { this.listeners[k] = fn; },
    removeEventListener() {},
    replaceChildren(...kids) { this.children = kids; },
    append(...kids) { this.children.push(...kids); },
    appendChild(k) { this.children.push(k); }, prepend(k) { this.children.unshift(k); },
    querySelector() { return null; }, querySelectorAll() { return []; },
    getBoundingClientRect() { return { height: 200, width: 200 }; },
    scrollIntoView() {},
  };
  return elems[id];
}
const root = { querySelector(sel) { return sel.startsWith('#') ? makeEl(sel.slice(1)) : null; },
  querySelectorAll() { return []; }, prepend() {} };
const document = {
  hidden: false, readyState: 'complete',
  body: { dataset: {} },
  getElementById() { return null; },
  createElement(tag) { return makeEl('dyn:' + tag + ':' + Math.random()); },
  addEventListener() {},
};
const sandbox = {
  window: { addEventListener() {} }, document, console: { warn(){}, error(){}, log(){} },
  URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, JSON, BigInt, AbortController,
  setInterval() { return 1; }, clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
  Plotly: { newPlot(){}, react(){}, Plots: { resize(){} } },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
const adapted = code.replace(/import\.meta\.url/g, '"http://localhost/dashboard.js"');
vm.runInContext(adapted + '\n' + `
const origRenderDiff = renderDiff;
renderSummary = renderCharts = renderCompare = renderTradeoffs =
  renderTree = renderSidebar = renderResources = renderTreeNode = renderIterationLog =
  resizePlots = markRowStarts = updatePulse = () => {};
let diffRenders = [];
diffFile = (file) => { diffRenders.push(file.path); return document.createElement('div'); };
renderDiff = origRenderDiff;
this.__test = { state, pollState, loadDiff, loadReadme, setLive, renderDiff,
  startAutoopt: window.startAutoopt, getLastSeen: () => lastSeen, getDiffRenders: () => diffRenders };
`, sandbox);

const t = sandbox.__test;
const defer = () => { let res, rej; const p = new Promise((a, b) => { res = a; rej = b; }); return { p, res, rej }; };

(async () => {
  // 1a + Codex #7: overlapping slow poll #1 resolving BEFORE poll #2 must NOT starve;
  // then poll #3 resolving BEFORE poll #2 must reject poll #2 when poll #2 arrives late.
  const s1 = defer(), s2 = defer(), s3 = defer();
  let stateCalls = 0;
  const d1 = defer(), d2 = defer(), d3 = defer();
  let diffCalls = 0;
  const r1 = defer(), r2 = defer();
  let readmeCalls = 0;
  const l1 = defer(), l2 = defer();
  let liveCalls = 0;

  t.startAutoopt(root, {
    state: () => [s1.p, s2.p, s3.p][stateCalls++],
    resources: () => Promise.resolve({ writer: {} }),
    diff: () => [d1.p, d2.p, d3.p][diffCalls++],
    readme: () => [r1.p, r2.p][readmeCalls++],
    live: () => [l1.p, l2.p][liveCalls++],
  }, {});
  // startAutoopt fired poll #1 (s1). Fire poll #2 (s2) while s1 is still in flight.
  const p2 = t.pollState();
  s1.res({ generated: 100, root: '/w', uptime: 5, iterations: [
    { id: 1, parent: 0, commit: 'c1', status: 'ok', has_readme: true, notes: 'v1' }
  ] });
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(t.state.snapshot.generated, 100, 'slow poll #1 starved while poll #2 in flight');

  // Fire poll #3 (s3) and resolve s3 BEFORE s2; late s2 must be rejected.
  const p3 = t.pollState();
  s3.res({ generated: 300, root: '/w', uptime: 15, iterations: [
    { id: 1, parent: 0, commit: 'c1', status: 'ok', has_readme: true, notes: 'v1' }
  ] });
  await p3;
  assert.strictEqual(t.state.snapshot.generated, 300);
  s2.res({ generated: 200, root: '/w', uptime: 10, iterations: [] });
  await p2;
  assert.strictEqual(t.state.snapshot.generated, 300, 'stale poll #2 regressed snapshot');
  assert.strictEqual(t.getLastSeen().state, 300, 'stale poll #2 regressed lastSeen');

  // 1b + Codex #6: rendering c1 (old.py), then switching row commit to c2 must clear
  // stale diff immediately and redraw with new.py once c2 arrives (not stay stuck on old.py).
  t.state.diffOpen = 1;
  t.renderDiff(); // starts d1 for c1
  d1.res({ files: [{ path: 'old.py', hunks: [] }] });
  await new Promise((r) => setTimeout(r, 10));
  assert.deepStrictEqual([...t.getDiffRenders()], ['old.py']);

  // Advance commit to c2 and trigger renderDiff while d2 is loading; stale c1 must not render as ready.
  t.state.snapshot.iterations[0].commit = 'c2';
  t.renderDiff(); // starts d2 for c2, synchronously clears state.diffs[1]
  assert.strictEqual(t.state.diffs[1], undefined, 'previous commit diff leaked during new load');
  d2.res({ files: [{ path: 'new.py', hunks: [] }] });
  await new Promise((r) => setTimeout(r, 10));
  assert.deepStrictEqual([...t.getDiffRenders()], ['old.py', 'new.py'], 'diff panel stayed stuck on old.py');

  // Out-of-order + Codex R2 #5: stale diff payload (wrong commit) is rejected & retried.
  t.state.snapshot.iterations[0].commit = 'c3';
  t.state.snapshot.iterations.push({ id: 0, parent: null, commit: 'base0', status: 'ok' });
  const ld3 = t.loadDiff({ id: 1, parent: 0, commit: 'c3' });
  d3.res({ commit: 'c2', base: 'base0', files: [{ path: 'stale.py', hunks: [] }] });
  await ld3;
  assert.strictEqual(t.state.diffCache[1].status, 'error', 'stale commit diff was wrongly cached as ready');
  assert.strictEqual(t.state.diffs[1], null);

  // 1b + Codex R2 #5: stale README version is rejected & retried after backoff.
  t.state.snapshot.iterations[0].readme_version = 'ver2';
  const lr1 = t.loadReadme(1);
  r1.res({ text: '# Stale README', version: 'ver1' });
  await lr1;
  assert.strictEqual(t.state.readmes[1], null, 'stale README version was wrongly accepted');
  assert.strictEqual(t.state.readmeCache[1].status, 'error');
  t.state.readmeCache[1].failedAt = Date.now() - 20000;
  const lr2 = t.loadReadme(1);
  r2.res({ text: '# Recovered README', version: 'ver2' });
  await lr2;
  assert.strictEqual(t.state.readmes[1], '# Recovered README');
  assert.strictEqual(t.state.readmeCache[1].status, 'ready');

  // 1c: setLive epoch rejects stale beat failure.
  t.setLive(true);   // fires l1
  t.setLive(false);
  t.setLive(true);   // fires l2
  l2.res();
  l1.rej(new Error('stale beat failure'));
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(t.state.live, true);
  assert.strictEqual(t.state.liveError, null);

  // Codex #7 + R2 #6 remount isolation: old pollState AND old pollResources callbacks
  // are ignored, and new mount fires its own resource poll without being blocked by polling=true.
  const oldPoll = defer(), oldRes = defer();
  t.startAutoopt(root, {
    state: () => oldPoll.p,
    resources: () => oldRes.p,
  }, {});
  const newPoll = defer(), newRes = defer();
  let newResCalls = 0;
  t.startAutoopt(root, {
    state: () => newPoll.p,
    resources: () => { newResCalls++; return newRes.p; },
  }, {});
  assert.strictEqual(newResCalls, 1, 'new mount resource poll blocked by prior mount polling flag');
  newPoll.res({ generated: 50, root: '/new', uptime: 1, iterations: [] });
  newRes.res({ writer: { tag: 'new' } });
  await new Promise((r) => setTimeout(r, 10));
  oldPoll.res({ generated: 999, root: '/old', uptime: 99, iterations: [] });
  oldRes.res({ writer: { tag: 'old' } });
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(t.state.snapshot.root, '/new', 'prior mount state callback clobbered new mount');
  assert.strictEqual(t.state.resources.writer.tag, 'new', 'prior mount resources callback clobbered new mount');

  // Codex R3 #5: against payload_version >= 2, unversioned diff and README payloads are rejected.
  const uDiff = defer(), uReadme = defer();
  t.startAutoopt(root, {
    state: () => Promise.resolve({ generated: 500, payload_version: 2, root: '/v2', uptime: 1,
      iterations: [
        { id: 0, parent: null, commit: 'base0', status: 'ok' },
        { id: 1, parent: 0, commit: 'c9', status: 'ok', has_readme: true, notes: 'n', readme_version: 'rv9' },
      ] }),
    resources: () => Promise.resolve({ writer: {} }),
    diff: () => uDiff.p,
    readme: () => uReadme.p,
  }, {});
  await new Promise((r) => setTimeout(r, 10));
  const lud = t.loadDiff({ id: 1, parent: 0, commit: 'c9' });
  uDiff.res({ files: [{ path: 'legacy.py', hunks: [] }] }); // missing commit/base
  await lud;
  assert.strictEqual(t.state.diffCache[1].status, 'error', 'unversioned diff accepted on v2 snapshot');
  const lur = t.loadReadme(1);
  uReadme.res({ text: '# Legacy unversioned' }); // missing version
  await lur;
  assert.strictEqual(t.state.readmeCache[1].status, 'error', 'unversioned README accepted on v2 snapshot');

  // Codex R3 #6: two SEPARATE module instances sharing window & root; Instance 2's
  // startAutoopt calls Instance 1's __autooptStop, dropping Instance 1's pending poll.
  const sharedWindow = { addEventListener() {} };
  const makeInstance = () => {
    const sb = {
      window: sharedWindow, document, console: { warn(){}, error(){}, log(){} },
      URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, JSON, BigInt, AbortController,
      setInterval() { return 1; }, clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
      Plotly: { newPlot(){}, react(){}, Plots: { resize(){} } },
    };
    sb.globalThis = sb;
    vm.createContext(sb);
    vm.runInContext(adapted + '\n' + `
renderSummary = renderCharts = renderDiff = renderCompare = renderTradeoffs =
  renderTree = renderSidebar = renderResources = renderTreeNode = renderIterationLog =
  resizePlots = markRowStarts = updatePulse = () => {};
`, sb);
    return sb;
  };
  const mod1 = makeInstance();
  const mod2 = makeInstance();
  const m1Poll = defer(), m2Poll = defer();
  mod1.window.startAutoopt(root, {
    state: () => m1Poll.p, resources: () => Promise.resolve({ writer: {} }),
  }, {});
  mod2.window.startAutoopt(root, {
    state: () => m2Poll.p, resources: () => Promise.resolve({ writer: {} }),
  }, {});
  m2Poll.res({ generated: 10, root: '/mod2', uptime: 1, iterations: [] });
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(elems['footer'].textContent.includes('/mod2'));
  m1Poll.res({ generated: 99, root: '/mod1-stale', uptime: 99, iterations: [] });
  await new Promise((r) => setTimeout(r, 10));
  assert.ok(elems['footer'].textContent.includes('/mod2'),
    'separate module instance 1 clobbered instance 2 footer: ' + elems['footer'].textContent);

  // Codex R4 #7: upgrading from a legacy snapshot to payload_version=2 with the SAME
  // (parent, commit) must invalidate the unversioned diff cache and refetch strictly.
  let upgCalls = 0;
  const upgD1 = defer(), upgD2 = defer();
  const upgS1 = defer(), upgS2 = defer();
  let upgSCalls = 0;
  t.startAutoopt(root, {
    state: () => (++upgSCalls === 1 ? upgS1.p : upgS2.p),
    resources: () => Promise.resolve({ writer: {} }),
    diff: () => (++upgCalls === 1 ? upgD1.p : upgD2.p),
  }, {});
  upgS1.res({ generated: 600, root: '/upg', uptime: 1, iterations: [
    { id: 0, parent: null, commit: 'base0', status: 'ok' },
    { id: 1, parent: 0, commit: 'sameC', status: 'ok' },
  ] });
  await new Promise((r) => setTimeout(r, 10));
  const uld1 = t.loadDiff({ id: 1, parent: 0, commit: 'sameC' });
  upgD1.res({ files: [{ path: 'unversioned.py', hunks: [] }] });
  await uld1;
  assert.strictEqual(t.state.diffCache[1].status, 'ready');
  // Now upgrade to payload_version=2 with identical commits.
  const up2 = t.pollState();
  upgS2.res({ generated: 700, payload_version: 2, root: '/upg', uptime: 2, iterations: [
    { id: 0, parent: null, commit: 'base0', status: 'ok' },
    { id: 1, parent: 0, commit: 'sameC', status: 'ok' },
  ] });
  await up2;
  const uld2 = t.loadDiff({ id: 1, parent: 0, commit: 'sameC' });
  upgD2.res({ commit: 'sameC', base: 'base0', files: [{ path: 'verified.py', hunks: [] }] });
  await uld2;
  assert.strictEqual(upgCalls, 2, 'upgrade to v2 did not refetch unversioned diff');
  assert.strictEqual(t.state.diffs[1].files[0].path, 'verified.py');

  // Codex R5 #7: treeResize listeners detach on unmount/abort and clear dragging state.
  let dblCount = 0;
  const resizeHandle = makeEl('tree-resize');
  const resizeSection = makeEl('section-tree');
  resizeSection.style = {
    setProperty(){},
    removeProperty(){ dblCount++; },
  };
  const origAdd = resizeHandle.addEventListener.bind(resizeHandle);
  const dblListeners = new Set();
  resizeHandle.addEventListener = (type, fn, opts) => {
    if (type === 'dblclick') {
      dblListeners.add(fn);
      if (opts && opts.signal) opts.signal.addEventListener('abort', () => dblListeners.delete(fn));
    }
    origAdd(type, fn, opts);
  };
  const mA = makeInstance(), mB = makeInstance();
  mA.window.startAutoopt(root, {
    state: () => new Promise(() => {}), resources: () => new Promise(() => {}),
  }, {});
  mB.window.startAutoopt(root, {
    state: () => new Promise(() => {}), resources: () => new Promise(() => {}),
  }, {});
  for (const fn of dblListeners) fn();
  assert.strictEqual(dblCount, 1, 'outgoing treeResize dblclick listener survived remount: ' + dblCount);

  // Codex R6 #6: within one Live session, an older failed heartbeat arriving after
  // a newer successful heartbeat must NOT disable Live or set liveError.
  const b1 = defer(), b2 = defer();
  let beatCalls = 0;
  let capturedBeatFn = null;
  const beatSb = {
    window: { addEventListener() {} }, document, console: { warn(){}, error(){}, log(){} },
    URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, JSON, BigInt, AbortController,
    setInterval(fn, ms) { if (ms === 3000) capturedBeatFn = fn; return 1; },
    clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
    Plotly: { newPlot(){}, react(){}, Plots: { resize(){} } },
  };
  beatSb.globalThis = beatSb;
  vm.createContext(beatSb);
  vm.runInContext(adapted + '\n' + `
renderSummary = renderCharts = renderDiff = renderCompare = renderTradeoffs =
  renderTree = renderSidebar = renderResources = renderTreeNode = renderIterationLog =
  resizePlots = markRowStarts = updatePulse = () => {};
this.__t = { state, setLive, startAutoopt: window.startAutoopt };
`, beatSb);
  beatSb.__t.startAutoopt(root, {
    state: () => Promise.resolve({ generated: 1, root: '/b', uptime: 1, iterations: [] }),
    resources: () => Promise.resolve({ writer: {} }),
    live: () => [b1.p, b2.p][beatCalls++],
  }, {});
  await new Promise((r) => setTimeout(r, 10));
  beatSb.__t.setLive(true); // fires b1
  capturedBeatFn();          // fires b2 in same session
  b2.res();
  await new Promise((r) => setTimeout(r, 10));
  b1.rej(new Error('delayed earlier beat failure'));
  await new Promise((r) => setTimeout(r, 10));
  assert.strictEqual(beatSb.__t.state.live, true, 'older beat failure killed Live after newer beat succeeded');
  assert.strictEqual(beatSb.__t.state.liveError, null);

  // Codex R6 #7 + R7 #10: remounting clears stale snapshot/resources, resets toggle-live
  // and all five chart preferences, and synchronises aria-pressed.
  assert.strictEqual(elems['toggle-live'].getAttribute('aria-pressed'), 'true');
  beatSb.__t.state.showRuns = true;
  beatSb.__t.state.hideFailed = true;
  beatSb.__t.state.showStair = false;
  beatSb.__t.state.showStages = false;
  beatSb.__t.state.showCI = true;
  beatSb.__t.startAutoopt(root, {
    state: () => new Promise(() => {}),
    resources: () => new Promise(() => {}),
    live: () => Promise.resolve(),
  }, {});
  assert.strictEqual(beatSb.__t.state.snapshot, null, 'stale snapshot leaked across remount');
  assert.strictEqual(beatSb.__t.state.resources, null, 'stale resources leaked across remount');
  assert.strictEqual(beatSb.__t.state.live, false);
  assert.strictEqual(beatSb.__t.state.showRuns, false);
  assert.strictEqual(beatSb.__t.state.hideFailed, false);
  assert.strictEqual(beatSb.__t.state.showStair, true);
  assert.strictEqual(beatSb.__t.state.showStages, true);
  assert.strictEqual(beatSb.__t.state.showCI, false);
  assert.strictEqual(elems['toggle-live'].getAttribute('aria-pressed'), 'false', 'aria-pressed stayed true on remount');
  assert.strictEqual(elems['toggle-runs'].getAttribute('aria-pressed'), 'false');
  assert.strictEqual(elems['toggle-failed'].getAttribute('aria-pressed'), 'true');
  assert.strictEqual(elems['toggle-stair'].getAttribute('aria-pressed'), 'true');
  assert.strictEqual(elems['toggle-stages'].getAttribute('aria-pressed'), 'true');
  assert.strictEqual(elems['toggle-ci'].getAttribute('aria-pressed'), 'false');
  elems['toggle-live'].listeners.click();
  assert.strictEqual(beatSb.__t.state.live, true, 'first click after remount did not turn Live on');

  // Codex R8 #8: remount resets custom polling intervals to defaults, detaches GPU
  // drag-bar listeners, and disconnects ResizeObserver instances on unmount.
  const intervalsSeen = [];
  let roDisconnected = 0;
  const winMouseups = new Set();
  const r8Win = {
    addEventListener(type, fn, opts) {
      if (type === 'mouseup') {
        winMouseups.add(fn);
        if (opts && opts.signal) opts.signal.addEventListener('abort', () => winMouseups.delete(fn));
      }
    },
  };
  const r8Sb = {
    window: r8Win, document, console: { warn(){}, error(){}, log(){} },
    URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, JSON, BigInt, AbortController,
    ResizeObserver: class { observe() {} disconnect() { roDisconnected++; } },
    setInterval(fn, ms) { intervalsSeen.push(ms); return intervalsSeen.length; },
    clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
    Plotly: { newPlot(){}, react(){}, Plots: { resize(){} } },
  };
  r8Sb.globalThis = r8Sb;
  vm.createContext(r8Sb);
  vm.runInContext(adapted + '\n' + `
renderSummary = renderCharts = renderDiff = renderCompare = renderTradeoffs =
  renderTree = renderSidebar = renderResources = renderTreeNode = renderIterationLog =
  resizePlots = markRowStarts = updatePulse = () => {};
this.__r8 = { startAutoopt: window.startAutoopt, wireDragBar };
`, r8Sb);
  const stripEl = makeEl('gpu-strip');
  stripEl.scrollWidth = 400; stripEl.clientWidth = 200; stripEl.scrollLeft = 0;
  const barEl = makeEl('gpu-bar');
  barEl.clientWidth = 200;
  const thumbEl = makeEl('gpu-thumb');
  r8Sb.__r8.startAutoopt(root, {
    state: () => new Promise(() => {}), resources: () => new Promise(() => {}),
  }, { stateInterval: 77, resourceInterval: 88 });
  assert.ok(intervalsSeen.includes(77) && intervalsSeen.includes(88));
  r8Sb.__r8.wireDragBar('gpu-strip', 'gpu-bar', 'gpu-thumb');
  barEl.dataset.dragging = 'true';
  intervalsSeen.length = 0;
  r8Sb.__r8.startAutoopt(root, {
    state: () => new Promise(() => {}), resources: () => new Promise(() => {}),
  }, {});
  assert.ok(intervalsSeen.includes(20000) && intervalsSeen.includes(3000),
    'custom intervals leaked across remount: ' + JSON.stringify(intervalsSeen));
  assert.strictEqual(roDisconnected, 2, 'sizeWatch and drag-bar ResizeObservers were not disconnected on unmount');
  assert.strictEqual(barEl.dataset.dragging, 'false', 'dragging not cleared on unmount');
  assert.strictEqual(winMouseups.size, 0, 'old GPU bar mouseup listener survived unmount');

  // Codex R9 #7: old Plotly callbacks and sizeWatch ResizeObserver do not leak across remounts.
  let roDis2 = 0;
  let plotlyResizes = 0;
  const r9SharedWin = {
    addEventListener() {},
    Plotly: { newPlot(){}, react(){}, purge(){}, Plots: { resize(){ plotlyResizes++; } } },
  };
  const makeR9Module = () => {
    const sb = {
      window: r9SharedWin, document, console: { warn(){}, error(){}, log(){} },
      URL, Date, Math, Number, String, Boolean, Array, Object, Set, Map, Promise, JSON, BigInt, AbortController,
      ResizeObserver: class { observe() {} disconnect() { roDis2++; } },
      setInterval() { return 1; }, clearInterval() {}, setTimeout() { return 1; }, clearTimeout() {},
      Plotly: r9SharedWin.Plotly,
    };
    sb.globalThis = sb;
    vm.createContext(sb);
    vm.runInContext(adapted + '\n' + `
renderSummary = renderCharts = renderDiff = renderCompare = renderTradeoffs =
  renderTree = renderSidebar = renderResources = renderTreeNode = renderIterationLog =
  resizePlots = markRowStarts = updatePulse = () => {};
this.__r9 = { state, draw, wireDragBar, startAutoopt: window.startAutoopt };
`, sb);
    return sb;
  };
  const r9a = makeR9Module();
  const r9b = makeR9Module();
  const plotNode = makeEl('plot-main');
  plotNode._handlers = {};
  plotNode.on = (ev, fn) => { plotNode._handlers[ev] = fn; };
  r9a.__r9.startAutoopt(root, {
    state: () => new Promise(() => {}), resources: () => new Promise(() => {}),
  }, {});
  r9a.__r9.draw('plot-main', [], {}, { selectable: true });
  // Codex R9 #8: wire drag bar on module A, then remount a fresh module B (also mountGen=1)
  // on the same bar; module B must still wire mousedown.
  const bar9 = makeEl('gpu-bar-9');
  bar9.clientWidth = 200;
  const strip9 = makeEl('gpu-strip-9');
  strip9.scrollWidth = 400; strip9.clientWidth = 200; strip9.scrollLeft = 0;
  makeEl('gpu-thumb-9');
  r9a.__r9.wireDragBar('gpu-strip-9', 'gpu-bar-9', 'gpu-thumb-9');
  r9b.__r9.startAutoopt(root, {
    state: () => new Promise(() => {}), resources: () => new Promise(() => {}),
  }, {});
  assert.ok(roDis2 >= 2, 'sizeWatch and drag-bar observers were not disconnected on unmount: ' + roDis2);
  plotNode._handlers.plotly_selected({ points: [{ customdata: 17 }] });
  assert.strictEqual(r9a.__r9.state.selection, null, 'disposed Plotly callback mutated selection');
  assert.strictEqual(r9b.__r9.state.selection, null, 'disposed Plotly callback leaked into new mount');
  r9b.__r9.wireDragBar('gpu-strip-9', 'gpu-bar-9', 'gpu-thumb-9');
  bar9.listeners.mousedown({ clientX: 50, preventDefault(){} });
  assert.strictEqual(bar9.dataset.dragging, 'true', 'fresh module failed to wire reused GPU drag bar');

  console.log('DASHBOARD_ASYNC_OK');
})().catch((err) => { console.error(err); process.exit(1); });
"""
		res = subprocess.run(['node', '-e', harness, str(js_path)],
			capture_output=True, text=True, timeout=30)
		self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
		self.assertIn('DASHBOARD_ASYNC_OK', res.stdout)

		# Codex R6 #8: RunScanner.readmes() detects README content change even when mtime is unchanged.
		sys.path.insert(0, str(SCRIPTS / 'dashboard'))
		import scan
		self.make_plain_search()
		rd = self.root / 'iterations' / '1' / 'README.md'
		rd.write_text('# First README\n')
		st = os.stat(rd)
		scanner = scan.RunScanner(str(self.root))
		seen = {}
		first = scanner.readmes(seen)
		self.assertIn(1, first)
		seen[1] = first[1][0]
		rd.write_text('# Second README\n')
		os.utime(rd, (st.st_atime, st.st_mtime))
		second = scanner.readmes(seen)
		self.assertIn(1, second)
		self.assertEqual(second[1][1], '# Second README\n')

	def test_fix2a_iteration_lock_before_commit_worktree(self):
		self.make_plain_search()
		iter1 = self.root / 'iterations' / '1'
		before_commit = autoopt.load_meta(self.root, 1)['commit']
		(iter1 / 'val').write_text('3.0\n')
		with run_iteration.iteration_lock(str(iter1), 'A1'):
			out = call_script('run_iteration.py', str(iter1), ok=False)
		self.assertIn('already active', out)
		self.assertEqual(autoopt.load_meta(self.root, 1)['commit'], before_commit)

	def test_fix2b_confirmed_promotion_cli_retry_and_recovery(self):
		self.make_plain_search()
		count_file = self.base / 'val_count'
		val_script = self.base / 'val.py'
		val_script.write_text(
			"import json, sys; from pathlib import Path\n"
			"cnt = Path(" + repr(str(count_file)) + ")\n"
			"cnt.write_text(str(int(cnt.read_text()) + 1 if cnt.exists() else 1))\n"
			"out = Path(sys.argv[sys.argv.index('--out') + 1])\n"
			"out.mkdir(parents=True, exist_ok=True)\n"
			"(out / 'validation.json').write_text(json.dumps({'ok': True, 'measures': {'err': 0}}))\n"
		)
		cfg = autoopt.load_config(self.root)
		cfg['promote'] = 'auto'
		cfg['keep'] = {'confirm': 'paired', 'min_gain_pct': 1.0}
		cfg['checks'] = {'time': 'cat {src}/val'}
		cfg['external_validation'] = {
			'command': '{} {} --round {{round}} --iteration {{iteration}} --out {{out}}'.format(
				shlex.quote(sys.executable), shlex.quote(str(val_script))),
			'measures': ['err'], 'note': 'check', 'approved': True,
		}
		autoopt.write_json(self.root / 'config.json', cfg)
		iter1 = self.root / 'iterations' / '1'
		# First CLI run: confirms via paired timing, promotes A1, runs validation once.
		call_script('run_iteration.py', str(iter1))
		res1 = autoopt.load_result(self.root, 1)
		res1['profile_seconds'] = 4.25
		autoopt.write_json(iter1 / 'result.json', res1)
		self.assertEqual(res1['keep']['verdict'], 'pass')
		self.assertTrue(res1['keep']['promoted'])
		self.assertEqual(int(count_file.read_text()), 1)

		# Second full CLI retry: must preserve verdict='pass', profile_seconds,
		# and NOT re-run validation (Codex #2).
		call_script('run_iteration.py', str(iter1))
		res2 = autoopt.load_result(self.root, 1)
		self.assertEqual(res2['keep']['verdict'], 'pass')
		self.assertEqual(res2.get('profile_seconds'), 4.25)
		self.assertTrue(res2['keep']['promoted'])
		self.assertEqual(res2['keep']['round_closed'], 1)
		self.assertTrue(res2['keep']['validation']['ok'])
		self.assertEqual(int(count_file.read_text()), 1)

		# Simulate crash after `validate` wrote its file but before `keep.validation`
		# was written to result.json: CLI retry must reuse persisted validation without re-running.
		res2['keep'].pop('validation')
		autoopt.write_json(iter1 / 'result.json', res2)
		call_script('run_iteration.py', str(iter1))
		res3 = autoopt.load_result(self.root, 1)
		self.assertTrue(res3['keep']['validation']['ok'])
		self.assertEqual(int(count_file.read_text()), 1)

		# Codex R3 #4: a malformed/failed validation attempt leaving ok=None without a
		# valid persisted record must NOT suppress recovery once the validator is fixed.
		val_path = Path(autoopt.validation_path(str(self.root), 1))
		val_path.unlink()
		res3['keep']['validation'] = {'round': 1, 'ok': None, 'exit': 1}
		autoopt.write_json(iter1 / 'result.json', res3)
		call_script('run_iteration.py', str(iter1))
		res4 = autoopt.load_result(self.root, 1)
		self.assertIs(res4['keep']['validation']['ok'], True)
		self.assertEqual(int(count_file.read_text()), 2)

		# Codex R4 #5: if persisted validation flips to ok=False, retry must update
		# keep.validation.ok to False (not retain stale ok=True); legacy records
		# lacking command_template with a different expanded command are not reused.
		persisted_val = json.loads(val_path.read_text())
		persisted_val['ok'] = False
		autoopt.write_json(val_path, persisted_val)
		call_script('run_iteration.py', str(iter1))
		res5 = autoopt.load_result(self.root, 1)
		self.assertIs(res5['keep']['validation']['ok'], False)
		self.assertEqual(int(count_file.read_text()), 2)
		# Legacy record without command_template whose expanded command differs -> re-runs.
		persisted_val.pop('command_template', None)
		persisted_val['command'] = 'different-validator --out /tmp/x'
		autoopt.write_json(val_path, persisted_val)
		call_script('run_iteration.py', str(iter1))
		res6 = autoopt.load_result(self.root, 1)
		self.assertIs(res6['keep']['validation']['ok'], True)
		self.assertEqual(int(count_file.read_text()), 3)

		# Non-promoted ancestor must not inherit another round or overwrite its validation.
		call_script('autoopt.py', 'new', str(self.work), '--id', '2',
			'--parent', '1', '--title', 'mid', '--category', 'MICRO')
		(self.root / 'iterations' / '2' / 'val').write_text('4.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '2'), '--no-promote')
		call_script('autoopt.py', 'new', str(self.work), '--id', '3',
			'--parent', '2', '--title', 'best', '--category', 'MICRO')
		(self.root / 'iterations' / '3' / 'val').write_text('2.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '3'), '--no-promote')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '3')
		# A2 is in lineage(A3) but NOT in state['roots'].
		res_mid = autoopt.load_result(self.root, 2)
		res_mid['keep'] = {'verdict': 'pass', 'why': 'better'}
		autoopt.write_json(self.root / 'iterations' / '2' / 'result.json', res_mid)
		run_iteration.promote_on_keep(
			str(self.root), cfg, autoopt.load_meta(self.root, 2), res_mid, no_promote=False)
		reloaded_mid = autoopt.load_result(self.root, 2)
		self.assertNotIn('promoted', reloaded_mid['keep'])
		self.assertEqual(int(count_file.read_text()), 3)

		# Codex R9 #5: validating a pruned checkout (missing `.git`) must refuse
		# rather than certifying replacement files against the recorded commit.
		pruned_work = self.base / 'pruned-val'
		pruned_root = pruned_work / 'autooptimize'
		shutil.copytree(self.work, pruned_work)
		(pruned_root / 'iterations' / '1' / '.git').unlink()
		(pruned_root / 'iterations' / '1' / 'val').write_text('33.0\n')
		out_pruned = call_script('autoopt.py', 'validate', str(pruned_work),
			'--id', '1', '--out', str(self.base / 'val-pruned'), ok=False)
		self.assertIn('no live git checkout', out_pruned)

		# Codex R9 #4: interrupting `--rerun` at aggregate() after fresh seeds ran
		# persists a rotated `runs/.measurement_id`, so an ordinary retry produces
		# a new measurement_id and re-runs paired confirmation instead of reusing stale state.
		mid_before_rr = autoopt.load_result(self.root, 1)['measurement_id']
		with patch.object(run_iteration, 'aggregate',
				side_effect=KeyboardInterrupt('interrupted at aggregate')), \
				self.assertRaises(KeyboardInterrupt):
			run_iteration.main([str(iter1), '--rerun'])
		self.assertEqual(autoopt.load_result(self.root, 1)['measurement_id'], mid_before_rr)
		call_script('run_iteration.py', str(iter1))
		res_after_interrupted_rr = autoopt.load_result(self.root, 1)
		self.assertNotEqual(res_after_interrupted_rr['measurement_id'], mid_before_rr)
		self.assertEqual(res_after_interrupted_rr['keep']['verdict'], 'pass')

		# Codex R2 #1: `--rerun` on already-promoted paired winner must complete
		# paired confirmation (never stay stuck at pending-confirm) and preserve history.
		call_script('run_iteration.py', str(iter1), '--rerun')
		res_rerun = autoopt.load_result(self.root, 1)
		self.assertEqual(res_rerun['keep']['verdict'], 'pass')
		self.assertEqual(res_rerun['keep']['paired']['verdict'], 'B better')
		self.assertTrue(res_rerun['keep']['promoted'])
		self.assertEqual(res_rerun['keep']['round_closed'], 1)

		# Codex R8 #1: `validate --approve` is serialised under _end_lock and
		# reloads config.json so it never clobbers a concurrent shipping decision.
		with autoopt._end_lock(str(self.root)):
			out_app_lock = call_script('autoopt.py', 'validate', str(self.work),
				'--approve', ok=False)
		self.assertIn('already running', out_app_lock)

		# Codex R8 #5: uncommitted edits to tracked files in checkout refuse validate.
		iter1_wt = self.root / 'iterations' / '1'
		orig_val1 = (iter1_wt / 'val').read_text()
		(iter1_wt / 'val').write_text('7.0\n')
		val_out_dirty = self.base / 'val-dirty'
		with self.assertRaises(SystemExit):
			autoopt.validate(type('A', (), {'root': str(self.work), 'id': 1,
				'round': None, 'out': str(val_out_dirty), 'dry_run': False,
				'approve': False, 'reason': None, 'by': None})())
		self.assertFalse((val_out_dirty / 'record.json').exists())
		(iter1_wt / 'val').write_text(orig_val1)

		# Codex R7 #4: checkout HEAD differing from measured commit BEFORE validate refuses.
		orig_head1 = autoopt.git('-C', str(iter1_wt), 'rev-parse', 'HEAD').strip()
		(iter1_wt / 'val').write_text('7.0\n')
		autoopt.git('-C', str(iter1_wt), '-c', 'user.name=T', '-c', 'user.email=t@t',
			'commit', '-qam', 'unmeasured-before-validate')
		val_out_head = self.base / 'val-head-mismatch'
		with self.assertRaises(SystemExit):
			autoopt.validate(type('A', (), {'root': str(self.work), 'id': 1,
				'round': None, 'out': str(val_out_head), 'dry_run': False,
				'approve': False, 'reason': None, 'by': None})())
		self.assertFalse((val_out_head / 'record.json').exists())
		autoopt.git('-C', str(iter1_wt), 'reset', '--hard', '-q', orig_head1)

		# Codex R7 #5: concurrent validate targeting the same out dir is refused by .validate.lock.
		val_out_lock = self.base / 'val-lock'
		val_out_lock.mkdir()
		import fcntl
		with open(val_out_lock / '.validate.lock', 'a+') as lk:
			fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
			try:
				with self.assertRaises(SystemExit):
					autoopt.validate(type('A', (), {'root': str(self.work), 'id': 1,
						'round': None, 'out': str(val_out_lock), 'dry_run': False,
						'approve': False, 'reason': None, 'by': None})())
			finally:
				fcntl.flock(lk, fcntl.LOCK_UN)

		# Codex R6 #2: concurrent commit change during `validate` must NOT stamp
		# the old validation result onto the new commit.
		real_run_shell = autoopt.run_shell
		def advance_during_validate(cmd, cwd):
			code, out = real_run_shell(cmd, cwd)
			res_p = self.root / 'iterations' / '1' / 'result.json'
			rec = json.loads(res_p.read_text())
			rec['commit'] = 'deadbeef' * 5
			autoopt.write_json(res_p, rec)
			return code, out
		saved_res1 = (self.root / 'iterations' / '1' / 'result.json').read_text()
		val_out = self.base / 'val-race'
		with patch.object(autoopt, 'run_shell', side_effect=advance_during_validate), \
				self.assertRaises(SystemExit):
			autoopt.validate(type('A', (), {'root': str(self.work), 'id': 1,
				'round': None, 'out': str(val_out), 'dry_run': False,
				'approve': False, 'reason': None, 'by': None})())
		self.assertFalse((val_out / 'record.json').exists())
		(self.root / 'iterations' / '1' / 'result.json').write_text(saved_res1)

		# Confirmed winner A1 / A3 can end cleanly.
		for i in (0, 1, 2, 3):
			(self.root / 'iterations' / str(i) / 'README.md').write_text('# A{}\n'.format(i))
		call_script('autoopt.py', 'end', str(self.work), '--id', '1', '--reason', 'done')

	def test_fix2c_pending_confirm_refused_by_promote_and_end(self):
		self.make_plain_search()
		res1 = autoopt.load_result(self.root, 1)
		res1['keep'] = {'verdict': 'pending-confirm', 'screen_verdict': 'pass', 'why': 'screen'}
		autoopt.write_json(self.root / 'iterations' / '1' / 'result.json', res1)
		out_promote = call_script('autoopt.py', 'promote', str(self.work), '--id', '1', ok=False)
		self.assertIn('pending-confirm', out_promote)
		(self.root / 'iterations' / '1' / 'README.md').write_text('# A1\n')
		out_end = call_script('autoopt.py', 'end', str(self.work), '--id', '1', '--reason', 'done', ok=False)
		self.assertIn('pending-confirm', out_end)

	def test_fix2d_interrupted_rerun_never_mixes_or_ships(self):
		self.make_plain_search()
		iter1 = str(self.root / 'iterations' / '1')
		(self.root / 'iterations' / '1' / 'README.md').write_text('# A1\n')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '1')
		call_script('autoopt.py', 'end', str(self.work), '--reason', 'done')
		config = autoopt.load_config(str(self.root))
		started = []

		def measure(command, iteration, seed, run_dir, *rest):
			started.append(seed)
			if len(started) == 2:
				raise KeyboardInterrupt('cancelled in the second seed')
			os.makedirs(run_dir, exist_ok=True)
			(Path(run_dir) / 'metrics.json').write_text('{"objective": 20.0}')
			return 0, 0.1

		with patch.object(run_iteration, 'execute', side_effect=measure):
			with self.assertRaises(KeyboardInterrupt):
				run_iteration.main([iter1, '--rerun', '--no-promote'])

			# result.json still holds the old numbers: nothing may ship on them.
			self.assertIn('never finished', autoopt.winner_mismatch(
				str(self.root)) or '')
			self.assertIn('never finished', autoopt.measured_problem(
				str(self.root), config, 1) or '')

			# The retry measures the second seed again and keeps the first.
			run_iteration.main([iter1, '--no-promote'])

		self.assertEqual(len(started), 3)
		result = autoopt.load_result(str(self.root), 1)
		self.assertEqual(result['objective']['values'], [20.0, 20.0])
		self.assertIsNone(autoopt.measured_problem(str(self.root), config, 1))

		# A directory from before `.measurement_id` was recorded is accepted.
		(self.root / 'iterations' / '1' / 'runs' / '.measurement_id').unlink()
		self.assertIsNone(autoopt.measured_problem(str(self.root), config, 1))

	def test_fix2d_rerun_cancelled_while_clearing_markers(self):
		self.make_plain_search()
		iter1 = str(self.root / 'iterations' / '1')
		real_unlink = os.unlink

		def cancel_after_marker(path, *rest, **options):
			real_unlink(path, *rest, **options)
			if os.path.basename(path) == 'commit':
				raise KeyboardInterrupt('cancelled after the first marker')

		def measure(command, iteration, seed, run_dir, *rest):
			os.makedirs(run_dir, exist_ok=True)
			(Path(run_dir) / 'metrics.json').write_text('{"objective": 20.0}')
			return 0, 0.1

		with patch.object(os, 'unlink', side_effect=cancel_after_marker), \
				self.assertRaises(KeyboardInterrupt):
			run_iteration.main([iter1, '--rerun', '--no-promote'])

		with patch.object(run_iteration, 'execute', side_effect=measure) as ran:
			run_iteration.main([iter1, '--no-promote'])
			self.assertEqual(ran.call_count, 2)
			self.assertEqual(autoopt.load_result(str(self.root), 1)['objective'][
				'values'], [20.0, 20.0])

			# The clearing is finished: the next retry reuses both seeds.
			run_iteration.main([iter1, '--no-promote'])
			self.assertEqual(ran.call_count, 2)

	def test_fix2d_rerun_cancelled_around_the_new_measurement_id(self):
		self.make_plain_search()
		iter1 = str(self.root / 'iterations' / '1')
		real_replace = os.replace

		def measure(command, iteration, seed, run_dir, *rest):
			os.makedirs(run_dir, exist_ok=True)
			(Path(run_dir) / 'metrics.json').write_text('{"objective": 20.0}')
			return 0, 0.1

		for after in (True, False):
			# One seed measured at 5, and none after it.
			call_script('run_iteration.py', iter1, '--runs', '1', '--rerun',
				'--no-promote')

			def cancel(source, target, after=after):
				ours = os.path.basename(target) == '.measurement_id'
				if after or not ours:
					real_replace(source, target)
				if ours:
					raise KeyboardInterrupt('cancelled at the new id')

			with patch.object(os, 'replace', side_effect=cancel), \
					self.assertRaises(KeyboardInterrupt):
				run_iteration.main([iter1, '--rerun', '--no-promote'])

			before = autoopt.load_result(str(self.root), 1)['measurement_id']
			with patch.object(run_iteration, 'execute', side_effect=measure):
				run_iteration.main([iter1, '--no-promote'])
			result = autoopt.load_result(str(self.root), 1)
			self.assertEqual(result['objective']['values'], [20.0, 20.0])
			self.assertNotEqual(result['measurement_id'], before)

	def test_fix2e_leased_child_acknowledges_before_a_busy_lock(self):
		self.make_plain_search()
		iteration = self.root / 'iterations' / '1'
		mark = self.base / 'started'
		env = dict(os.environ, AUTOOPT_LEASE_MARK=str(mark))

		with run_iteration.iteration_lock(str(iteration), 'A1'):
			call_script('run_iteration.py', str(iteration), ok=False, env=env)
		self.assertTrue(mark.exists())

		mark.unlink()
		with autoopt._lifecycle_lock(str(self.root)):
			call_script('autoopt.py', 'end', str(self.work), '--reason', 'done',
				ok=False, env=env)
		self.assertTrue(mark.exists())

	def test_fix3_end_two_phase_resume_lock_and_gpu_lease(self):
		self.make_plain_search()
		(self.root / 'iterations' / '0' / 'README.md').write_text('# A0\n')
		(self.root / 'iterations' / '1' / 'README.md').write_text('# A1\n')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '1')
		# Concurrent `end` and `end --reopen` refused while _end_lock is held.
		with autoopt._end_lock(str(self.root)):
			out1 = call_script('autoopt.py', 'end', str(self.work), '--reason', 'done', ok=False)
			out2 = call_script('autoopt.py', 'end', str(self.work), '--reopen', ok=False)
		self.assertIn('already running', out1)
		self.assertIn('already running', out2)
		# Codex R4 #3: `end` refused while a runner holds the shared lifecycle lock (e.g. active rerun).
		with autoopt._lifecycle_lock(str(self.root), exclusive=False):
			out_active = call_script('autoopt.py', 'end', str(self.work), '--reason', 'done', ok=False)
		self.assertIn('runner is currently active', out_active)
		# Codex R5 #6: `new`, `brief`, and `loop` refused while `end` holds exclusive lifecycle lock.
		with autoopt._lifecycle_lock(str(self.root), exclusive=True):
			out_new = call_script('autoopt.py', 'new', str(self.work), '--id', '9',
				'--parent', '1', '--title', 'late', '--category', 'MICRO', ok=False)
			out_loop = call_script('autoopt.py', 'loop', str(self.work), ok=False)
		self.assertIn('ending or reopening', out_new)
		self.assertIn('ending or reopening', out_loop)

		# Codex #1: GPU-backed `end` releases _end_lock before hold_lease re-executes.
		cfg = autoopt.load_config(self.root)
		cfg['gpu'] = True
		cfg['gpu_command'] = 'env CUDA_VISIBLE_DEVICES=0'
		cfg['checks'] = {'time': 'cat {src}/val'}
		autoopt.write_json(self.root / 'config.json', cfg)
		runner_script = self.base / 'run_gpu_end.py'
		runner_script.write_text(
			"import sys; sys.path.insert(0, " + repr(str(SCRIPTS)) + ")\n"
			"import autoopt\n"
			"autoopt.macos_gpu_guard = lambda c: None\n"
			"sys.exit(autoopt.main(sys.argv[1:]))\n"
		)
		clean_env = {k: v for k, v in os.environ.items() if k != 'CUDA_VISIBLE_DEVICES'}
		proc = subprocess.run(
			[sys.executable, str(runner_script), 'end', str(self.work), '--reason', 'done'],
			env=clean_env, capture_output=True, text=True, timeout=60)
		self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
		ended = autoopt.load_ended(str(self.root))
		self.assertEqual(ended['phase'], 'complete')

		# Simulate crash mid-end (phase='finalizing'): stages.py reports RUNNING,
		# require_ended & ship.apply refuse, and re-running `end` resumes cleanly.
		ended['phase'] = 'finalizing'
		ended['cleanup'] = None
		ended['dashboard'] = None
		autoopt.write_json(self.root / 'ended.json', ended)
		rows = dict((n, st) for n, st, _, _ in stages.collect(str(self.work)))
		self.assertEqual(rows['final'], stages.RUNNING)
		self.assertEqual(rows['ship'], stages.NOT_STARTED)
		stage, kind, text = stages.next_action(str(self.work), stages.collect(str(self.work)))
		self.assertEqual((stage, kind), ('final', 'agent'))
		self.assertIn('autoopt.py end', text)
		# Codex #4: shipping refused while phase='finalizing'.
		cfg['gpu'] = False
		cfg['after'] = dict(cfg.get('after') or {}, ship='apply')
		autoopt.write_json(self.root / 'config.json', cfg)
		out_apply = call_script('ship.py', 'apply', str(self.work), '--yes', ok=False)
		self.assertIn('finalising', out_apply)
		self.assertEqual((self.base / 'src' / 'val').read_text(), '10.0\n')
		# Codex R5 #1: resuming `end` refuses if winner measurement diverged from ended.json,
		# and both `new --after-end` and `run_iteration.py` refuse during phase='finalizing'.
		res1_path = self.root / 'iterations' / '1' / 'result.json'
		res1_saved = res1_path.read_text()
		res1_bad = json.loads(res1_saved)
		res1_bad['objective']['median'] = 9.0
		autoopt.write_json(res1_path, res1_bad)
		out_res_div = call_script('autoopt.py', 'end', str(self.work), '--reason', 'done', ok=False)
		self.assertIn('changed during finalisation', out_res_div)
		res1_path.write_text(res1_saved)
		out_new_fin = call_script('autoopt.py', 'new', str(self.work), '--id', '2',
			'--parent', '1', '--title', 'after', '--category', 'MICRO', '--after-end', ok=False)
		self.assertIn('finalising', out_new_fin)
		out_run_fin = call_script('run_iteration.py', str(self.root / 'iterations' / '1'),
			'--no-promote', '--rerun', ok=False)
		self.assertIn('finalising', out_run_fin)
		# Codex R6 #3 + R7 #9: interrupting dashboard export after cleanup checkpoints
		# the cleanup accounting; interrupting ended_markdown keeps phase='finalizing'.
		before_md = (self.root / 'ended.md').read_text()
		with patch.object(autoopt, 'end_cleanup',
				return_value={'files_removed': 4, 'worktrees_removed': 1, 'bytes_freed': 44}), \
				patch.object(autoopt, 'run_dashboard',
				side_effect=KeyboardInterrupt('interrupted during dashboard export')), \
				self.assertRaises(KeyboardInterrupt):
			autoopt.end(type('A', (), {'root': str(self.work), 'id': None,
				'reason': 'done', 'reopen': False, 'background': False,
				'accept_worse': False})())
		self.assertEqual(autoopt.load_ended(str(self.root))['phase'], 'finalizing')
		self.assertEqual(autoopt.load_ended(str(self.root))['cleanup']['files_removed'], 4)
		with patch.object(autoopt, 'ended_markdown',
				side_effect=KeyboardInterrupt('interrupted during markdown')), \
				self.assertRaises(KeyboardInterrupt):
			autoopt.end(type('A', (), {'root': str(self.work), 'id': None,
				'reason': 'done', 'reopen': False, 'background': False,
				'accept_worse': False})())
		self.assertEqual(autoopt.load_ended(str(self.root))['phase'], 'finalizing')
		self.assertEqual((self.root / 'ended.md').read_text(), before_md)

		# Re-running `end` resumes cleanup and completes phase, keeping checkpointed cleanup counts.
		call_script('autoopt.py', 'end', str(self.work), '--reason', 'done')
		resumed = autoopt.load_ended(str(self.root))
		self.assertEqual(resumed['phase'], 'complete')
		self.assertEqual(resumed['cleanup']['files_removed'], 4)
		self.assertIsNotNone(resumed['dashboard'])
		# Create & measure --after-end A2 now that search is complete, then verify promote refused during finalizing.
		call_script('autoopt.py', 'new', str(self.work), '--id', '2',
			'--parent', '1', '--title', 'after', '--category', 'MICRO', '--after-end')
		(self.root / 'iterations' / '2' / 'val').write_text('2.5\n')
		(self.root / 'iterations' / '2' / 'extra.py').write_text('v = 2\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '2'), '--no-promote')
		resumed['phase'] = 'finalizing'
		autoopt.write_json(self.root / 'ended.json', resumed)
		out_prom_fin = call_script('autoopt.py', 'promote', str(self.work), '--id', '2', ok=False)
		self.assertIn('finalising', out_prom_fin)
		resumed['phase'] = 'complete'
		autoopt.write_json(self.root / 'ended.json', resumed)

		# Codex R3 #2 + R7 #1: interrupted --after-end promote before record_winner_change()
		# stores the approved measurement identity, blocks concurrent runners via
		# `.run.lock`, refuses if the measurement diverges before recovery, and
		# recovers idempotently when intact.
		with run_iteration.iteration_lock(str(self.root / 'iterations' / '2'), 'A2'):
			out_prom_busy = call_script('autoopt.py', 'promote', str(self.work), '--id', '2', ok=False)
		self.assertIn('run_iteration.py', out_prom_busy)
		with patch.object(autoopt, 'record_winner_change',
				side_effect=KeyboardInterrupt('interrupted before winner update')):
			prom_args = type('A', (), {'root': str(self.work), 'id': 2})()
			with self.assertRaises(KeyboardInterrupt):
				autoopt.promote(prom_args)
		self.assertEqual(autoopt.load_state(str(self.root))['root'], 2)
		self.assertEqual(autoopt.pending_winner_id(
			autoopt.load_state(str(self.root)).get('pending_winner_change')), 2)
		self.assertEqual(autoopt.load_ended(str(self.root))['winner']['id'], 1)
		# R7 #1: if A2's measurement changes while pending_winner_change is open,
		# retrying promote --id 2 refuses rather than recording the replacement measurement.
		res2_path = self.root / 'iterations' / '2' / 'result.json'
		res2_saved = res2_path.read_text()
		res2_bad = json.loads(res2_saved)
		res2_bad['objective']['median'] = 9.0
		autoopt.write_json(res2_path, res2_bad)
		out_prom_div = call_script('autoopt.py', 'promote', str(self.work), '--id', '2', ok=False)
		self.assertIn('changed', out_prom_div)
		res2_path.write_text(res2_saved)
		# Codex R4 #1: shipping refused and stages.py points to promote --id 2 while pending_winner_change is set.
		out_ship_pending = call_script('ship.py', 'apply', str(self.work), '--yes', ok=False)
		self.assertIn('pending_winner_change', out_ship_pending)
		rows_p = dict((n, st) for n, st, _, _ in stages.collect(str(self.work)))
		self.assertEqual(rows_p['final'], stages.RUNNING)
		self.assertEqual(rows_p['ship'], stages.NOT_STARTED)
		# Codex R4 #2: unmeasured edit on A2 during pending_winner_change is rejected on retry.
		bare_repo = str(self.root / 'repo.git')
		tip2 = autoopt.git('-C', bare_repo, 'rev-parse', 'autoopt/2').strip()
		unmeasured_sha = autoopt.git('-C', bare_repo, '-c', 'user.name=T',
			'-c', 'user.email=t@t', 'commit-tree', tip2 + '^{tree}', '-p', tip2,
			'-m', 'unmeasured2').strip()
		autoopt.git('-C', bare_repo, 'update-ref', 'refs/heads/autoopt/2', unmeasured_sha)
		out_unm = call_script('autoopt.py', 'promote', str(self.work), '--id', '2', ok=False)
		self.assertIn('commit', out_unm.lower())
		autoopt.git('-C', bare_repo, 'update-ref', 'refs/heads/autoopt/2', tip2)
		# Codex R4 #6: even if ended.json already names A2 while ended.md is stale (still A1),
		# retrying promote --id 2 regenerates ended.md and clears pending_winner_change.
		ended_mid = autoopt.load_ended(str(self.root))
		ended_mid['winner'] = autoopt.winner_record(str(self.root), cfg, 2)
		autoopt.write_json(self.root / 'ended.json', ended_mid)
		(self.root / 'ended.md').write_text('# stale A1 summary\n')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '2')
		self.assertEqual(autoopt.load_ended(str(self.root))['winner']['id'], 2)
		self.assertNotIn('stale A1 summary', (self.root / 'ended.md').read_text())
		self.assertIsNone(autoopt.load_state(str(self.root)).get('pending_winner_change'))
		# Restore A1 as winner for the remaining apply tests below.
		ended_now = autoopt.load_ended(str(self.root))
		ended_now['winner'] = autoopt.winner_record(str(self.root), cfg, 1)
		autoopt.write_json(self.root / 'ended.json', ended_now)
		st = autoopt.load_state(str(self.root))
		st['root'] = 1
		autoopt.save_state(str(self.root), st)

		# Codex R3 #3: result turning into `error` right as _end_lock is entered is refused.
		call_script('autoopt.py', 'new', str(self.work), '--id', '3',
			'--parent', '1', '--title', 'err-race', '--category', 'MICRO', '--after-end')
		(self.root / 'iterations' / '3' / 'val').write_text('2.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '3'), '--no-promote')
		real_end_lock = autoopt._end_lock
		def corrupt_on_lock(r):
			res_p = Path(r) / 'iterations' / '3' / 'result.json'
			rec = json.loads(res_p.read_text())
			rec['status'] = 'error'
			autoopt.write_json(res_p, rec)
			return real_end_lock(r)
		with patch.object(autoopt, '_end_lock', side_effect=corrupt_on_lock), \
				self.assertRaises(SystemExit):
			autoopt.promote(type('A', (), {'root': str(self.work), 'id': 3})())
		self.assertEqual(autoopt.load_state(str(self.root))['root'], 1)

		# Codex R3 #1: advancing branch autoopt/1 after planning refuses apply --yes.
		real_apply_plan = ship.apply_plan
		def advance_branch_after_plan(*a, **kw):
			plan = real_apply_plan(*a, **kw)
			wt = self.root / 'iterations' / '1'
			(wt / 'val').write_text('0.001\n')
			autoopt.git('-C', str(wt), '-c', 'user.name=T', '-c', 'user.email=t@t',
				'commit', '-qam', 'unmeasured')
			return plan
		orig_val = (self.base / 'src' / 'val').read_text()
		before_tip = autoopt.git('-C', str(self.root / 'repo.git'), 'rev-parse', 'autoopt/1').strip()
		with patch.object(ship, 'apply_plan', side_effect=advance_branch_after_plan), \
				self.assertRaises(SystemExit):
			ship.apply(type('A', (), {'work': str(self.work), 'id': None,
				'to': None, 'by_hand': False, 'yes': True})())
		self.assertEqual((self.base / 'src' / 'val').read_text(), orig_val)
		# Reset autoopt/1 back to measured commit for the remaining apply tests.
		autoopt.git('-C', str(self.root / 'iterations' / '1'), 'reset', '--hard', '-q', before_tip)

		# Codex R4 #4: intervening user edit to destination after apply_plan() refuses
		# without overwriting the destination or acquiring an 'apply' reopen hold.
		def user_edit_after_plan(*a, **kw):
			plan = real_apply_plan(*a, **kw)
			(self.base / 'src' / 'val').write_text('user-edited\n')
			return plan
		with patch.object(ship, 'apply_plan', side_effect=user_edit_after_plan), \
				self.assertRaises(SystemExit):
			ship.apply(type('A', (), {'work': str(self.work), 'id': None,
				'to': None, 'by_hand': False, 'yes': True})())
		self.assertEqual((self.base / 'src' / 'val').read_text(), 'user-edited\n')
		self.assertNotIn('apply', [h['by'] for h in autoopt.reopen_holds(str(self.root))])
		(self.base / 'src' / 'val').write_text(orig_val)

		# Codex #5: KeyboardInterrupt immediately after os.replace retains 'apply' hold.
		real_replace = os.replace
		replaced = {'done': False}
		def interrupt_after_replace(src, dst):
			real_replace(src, dst)
			if str(dst) == str(self.base / 'src' / 'val'):
				replaced['done'] = True
				raise KeyboardInterrupt('cancelled right after replace')
		args = type('A', (), {'work': str(self.work), 'id': None, 'to': None,
			'by_hand': False, 'yes': True})()
		with patch.object(os, 'replace', side_effect=interrupt_after_replace), \
				self.assertRaises(KeyboardInterrupt):
			ship.apply(args)
		self.assertTrue(replaced['done'])
		self.assertEqual((self.base / 'src' / 'val').read_text(), '5.0\n')
		self.assertIn('apply', [h['by'] for h in autoopt.reopen_holds(str(self.root))])
		# Codex R2 #4: even when files already hold the change (writes=[]), apply records
		# hold_reopen inside _end_lock so reopen cannot race it.
		# Codex R5 #5: modifying an already-matching destination after apply_plan() refuses.
		autoopt.hold_reopen(str(self.root), 'apply', None)
		def edit_already_after_plan(*a, **kw):
			plan = real_apply_plan(*a, **kw)
			(self.base / 'src' / 'val').write_text('tampered\n')
			return plan
		with patch.object(ship, 'apply_plan', side_effect=edit_already_after_plan), \
				self.assertRaises(SystemExit):
			ship.apply(type('A', (), {'work': str(self.work), 'id': None,
				'to': None, 'by_hand': False, 'yes': True})())
		self.assertNotIn('apply', [h['by'] for h in autoopt.reopen_holds(str(self.root))])
		(self.base / 'src' / 'val').write_text('5.0\n')
		call_script('ship.py', 'apply', str(self.work), '--yes')
		self.assertIn('apply', [h['by'] for h in autoopt.reopen_holds(str(self.root))])
		self.assertTrue((self.work / 'ship' / 'applied.json').is_file())

		# Codex R5 #3 + #4: interrupted addition leaves no partial file (temp file + os.link),
		# and applying replacement winner A2 that adds extra.py, then A4 that modifies
		# extra.py (still classified as 'add' vs A0) replaces extra.py cleanly.
		call_script('autoopt.py', 'promote', str(self.work), '--id', '2')
		with patch.object(os, 'link', side_effect=KeyboardInterrupt('interrupted before link')), \
				self.assertRaises(KeyboardInterrupt):
			ship.apply(type('A', (), {'work': str(self.work), 'id': None,
				'to': str(self.base / 'src'), 'by_hand': False, 'yes': True})())
		self.assertFalse((self.base / 'src' / 'extra.py').exists())
		self.assertEqual([p.name for p in (self.base / 'src').glob('*.ship-tmp')], [])
		call_script('ship.py', 'apply', str(self.work), '--to', str(self.base / 'src'), '--yes')
		self.assertEqual((self.base / 'src' / 'extra.py').read_text(), 'v = 2\n')
		call_script('autoopt.py', 'new', str(self.work), '--id', '4',
			'--parent', '2', '--title', 'edit-added', '--category', 'MICRO', '--after-end')
		(self.root / 'iterations' / '4' / 'extra.py').write_text('v = 4\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '4'), '--no-promote')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '4')
		call_script('ship.py', 'apply', str(self.work), '--to', str(self.base / 'src'), '--yes')
		self.assertEqual((self.base / 'src' / 'extra.py').read_text(), 'v = 4\n')

		# Codex R9 #2: active runner holding shared _lifecycle_lock blocks `ship.py apply --yes`.
		with autoopt._lifecycle_lock(str(self.root), exclusive=False):
			out_apply_busy = call_script('ship.py', 'apply', str(self.work),
				'--to', str(self.base / 'src'), '--yes', ok=False)
		self.assertIn('runner is currently active', out_apply_busy)

		# Codex R9 #3: mutating `autoopt/0` without measuring must not let `apply`
		# overwrite user edits to the original file.
		orig_val_now = (self.base / 'src' / 'val').read_text()
		base_tip0 = autoopt.git('-C', str(self.root / 'repo.git'), 'rev-parse', 'autoopt/0').strip()
		(self.base / 'src' / 'val').write_text('13.0\n')
		wt0 = self.root / 'iterations' / '0'
		(wt0 / 'val').write_text('13.0\n')
		autoopt.git('-C', str(wt0), '-c', 'user.name=T', '-c', 'user.email=t@t',
			'commit', '-qam', 'unmeasured-base')
		out_mut_base = call_script('ship.py', 'apply', str(self.work),
			'--to', str(self.base / 'src'), '--yes', ok=False)
		self.assertIn('commit', out_mut_base.lower())
		self.assertEqual((self.base / 'src' / 'val').read_text(), '13.0\n')
		autoopt.git('-C', str(wt0), 'reset', '--hard', '-q', base_tip0)
		(self.base / 'src' / 'val').write_text(orig_val_now)

		# Codex R7 #3: changing shipping config (`after.ship`) is serialised under _end_lock.
		with autoopt._end_lock(str(self.root)):
			out_cfg_ship = call_script('autoopt.py', 'config', str(self.work),
				'--set', 'after.ship=none', '--reason', 'withdraw', ok=False)
		self.assertIn('already running', out_cfg_ship)

		# Codex R7 #6 + R8 #3: cached retry of recorded winner without `--rerun`
		# preserves measurement identity (`finished` + `measurement_id`) even across
		# a timestamp boundary, so `ship.py apply --yes` still succeeds.
		res4_p = self.root / 'iterations' / '4' / 'result.json'
		res4 = autoopt.read_json(res4_p)
		res4['finished'] = '2020-01-01T00:00:00Z'
		autoopt.write_json(res4_p, res4)
		ended4 = autoopt.load_ended(str(self.root))
		ended4['winner']['finished'] = '2020-01-01T00:00:00Z'
		autoopt.write_json(self.root / 'ended.json', ended4)
		mid_before = res4['measurement_id']
		call_script('run_iteration.py', str(self.root / 'iterations' / '4'), '--no-promote')
		res4_after = autoopt.load_result(str(self.root), 4)
		self.assertEqual(res4_after['finished'], '2020-01-01T00:00:00Z')
		self.assertEqual(res4_after['measurement_id'], mid_before)
		call_script('ship.py', 'apply', str(self.work), '--to', str(self.base / 'src'), '--yes')

		# Codex R8 #4: fresh `--rerun` on the SAME commit with the SAME median and
		# SAME timestamp still produces a distinct `measurement_id` and triggers mismatch.
		call_script('run_iteration.py', str(self.root / 'iterations' / '4'), '--rerun', '--no-promote')
		res4_same = autoopt.load_result(str(self.root), 4)
		self.assertNotEqual(res4_same['measurement_id'], mid_before)
		res4_same['finished'] = '2020-01-01T00:00:00Z'
		autoopt.write_json(res4_p, res4_same)
		self.assertIsNotNone(autoopt.winner_mismatch(str(self.root), 4))
		# Restore original recorded measurement_id/finished for the remaining tests below.
		res4_same['measurement_id'] = mid_before
		autoopt.write_json(res4_p, res4_same)
		(self.root / 'iterations' / '4' / 'runs' / '.measurement_id').write_text(
			mid_before + '\n')

		# Codex R6 #4 + R7 #8: interrupted `end --reopen` before archiving ended.json leaves
		# phase='reopening', blocks shipping/end, and retry finishes cleanly without
		# leaking pending_winner_change or after.ship (dashboard start stubbed so no
		# background publisher outlives the temp directory).
		reopen_base = self.base / 'reopen-crash'
		reopen_root = reopen_base / 'autooptimize'
		shutil.copytree(self.work, reopen_base)
		if (reopen_root / 'reopen-lock.json').exists():
			(reopen_root / 'reopen-lock.json').unlink()
		st_r = autoopt.load_state(str(reopen_root))
		st_r['pending_winner_change'] = 2
		autoopt.save_state(str(reopen_root), st_r)
		cfg_r = autoopt.load_config(str(reopen_root))
		cfg_r['after'] = dict(cfg_r.get('after') or {}, ship='apply')
		autoopt.write_json(reopen_root / 'config.json', cfg_r)
		real_rep = os.replace
		def fail_archive(src, dst):
			if str(src).endswith('ended.json'):
				raise KeyboardInterrupt('interrupted before archiving ended.json')
			return real_rep(src, dst)
		with patch.object(os, 'replace', side_effect=fail_archive), \
				patch.object(autoopt, 'run_dashboard', return_value=(0, '')), \
				self.assertRaises(KeyboardInterrupt):
			autoopt.end_reopen(str(reopen_root), cfg_r)
		self.assertEqual(autoopt.load_ended(str(reopen_root))['phase'], 'reopening')
		out_ship_reop = call_script('ship.py', 'apply', str(reopen_base), '--yes', ok=False)
		self.assertIn('reopening', out_ship_reop)
		out_end_reop = call_script('autoopt.py', 'end', str(reopen_base), '--reason', 'done', ok=False)
		self.assertIn('reopening', out_end_reop)
		rows_reop = dict((n, st) for n, st, _, _ in stages.collect(str(reopen_base)))
		self.assertEqual(rows_reop['final'], stages.RUNNING)
		_, _, nxt_reop = stages.next_action(str(reopen_base), stages.collect(str(reopen_base)))
		self.assertIn('--reopen', nxt_reop)
		with patch.object(autoopt, 'run_dashboard', return_value=(0, '')):
			autoopt.end_reopen(str(reopen_root), autoopt.load_config(str(reopen_root)))
		self.assertIsNone(autoopt.load_ended(str(reopen_root)))
		self.assertIsNone(autoopt.load_state(str(reopen_root)).get('pending_winner_change'))
		self.assertEqual((autoopt.load_config(str(reopen_root)).get('after') or {}).get('ship'), 'ask')

		# Codex R6 #1: modifying and rerunning the recorded winner after `end`
		# must refuse `ship.py apply --yes` and invalidate `inputs_digest`.
		digest_before_rerun = ship.inputs_digest(str(self.work), [], {})
		(self.root / 'iterations' / '4' / 'val').write_text('7.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '4'), '--rerun', '--no-promote')
		self.assertNotEqual(ship.inputs_digest(str(self.work), [], {}), digest_before_rerun)
		out_div = call_script('ship.py', 'apply', str(self.work),
			'--to', str(self.base / 'src'), '--yes', ok=False)
		self.assertIn('changed', out_div)

	def test_fix4_start_detached_truncates_stale_exit_line(self):
		self.root.mkdir(parents=True)
		log = self.root / 'end.log'
		log.write_text('previous failure\nexit 1\n')
		pid = autoopt.start_detached('sleep 5', str(log), str(self.root))
		try:
			jobs = dict((p, (st, code)) for p, st, code in autoopt.background_jobs(str(self.root)))
			self.assertEqual(jobs[str(log)], ('running', None))
			# Codex R6 #5 + R7 #7: overlapping start_detached on an active log is
			# refused via inherited flock even if `.pid` and `background.jsonl` are absent.
			(self.root / 'end.log.pid').unlink()
			with self.assertRaises(SystemExit):
				autoopt.start_detached('echo second', str(log), str(self.root))
		finally:
			try:
				os.killpg(pid, signal.SIGKILL)
			except OSError:
				pass
		# Codex R7 #7 + R8 #6: if registration fails after Popen, the child is terminated
		# and reaped, `stages.log_running` returns False (not stuck waiting), and a
		# subsequent start_detached cleanly owns the log.
		log2 = self.root / 'regfail.log'
		with patch.object(autoopt, 'write_json', side_effect=OSError('disk full')), \
				self.assertRaises(OSError):
			autoopt.start_detached('sleep 5', str(log2), str(self.root))
		self.assertFalse(stages.log_running(str(log2)))
		# Codex R9 #9: reusing a log that has an obsolete dead entry in background.jsonl
		# still reports `running` while its flock is held (before new registration appends).
		import fcntl
		log3 = self.root / 'reuse.log'
		log3.write_text('')
		with open(self.root / 'background.jsonl', 'a') as bgf:
			bgf.write(json.dumps({'log': str(log3), 'pid': 999999, 'started': autoopt.now()}) + '\n')
		lk3 = os.open(str(log3) + '.lock', os.O_CREAT | os.O_RDWR, 0o666)
		try:
			fcntl.flock(lk3, fcntl.LOCK_EX | fcntl.LOCK_NB)
			jobs3 = dict((p, (st, code)) for p, st, code in autoopt.background_jobs(str(self.root)))
			self.assertEqual(jobs3[str(log3)], ('running', None))
			self.assertTrue(stages.log_running(str(log3)))
		finally:
			os.close(lk3)

		pid2 = autoopt.start_detached('echo ok', str(log2), str(self.root))
		try:
			pass
		finally:
			try:
				os.killpg(pid2, signal.SIGKILL)
			except OSError:
				pass

	def test_fix5_ship_branch_exact_tip_recovery_and_post_hold(self):
		repo = self.base / 'orig'
		repo.mkdir()
		(repo / 'val').write_text('10.0\n')
		autoopt.git('init', '-q', '-b', 'main', str(repo))
		autoopt.git('-C', str(repo), 'add', '.')
		autoopt.git('-C', str(repo), '-c', 'user.name=T', '-c', 'user.email=t@local',
			'commit', '-qm', 'init')
		bench = self.base / 'bench.py'
		bench.write_text(BENCH)
		call_script('autoopt.py', 'init', str(self.work), '--task', 'test',
			'--no-gpu', '--runs', '2', '--objective', 'time', '--direction',
			'min', '--unit', 's', '--repo', str(repo), '--copy', str(bench),
			'--command', '{} {} {{seed}} {{out}} {{src}}'.format(
				shlex.quote(sys.executable),
				shlex.quote(str(self.root / 'harness' / 'bench.py'))))
		(self.root / 'spec.md').write_text('# Test\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '0'))
		call_script('autoopt.py', 'new', str(self.work), '--id', '1',
			'--parent', '0', '--title', 'faster', '--category', 'MICRO')
		(self.root / 'iterations' / '1' / 'src' / 'val').write_text('5.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '1'))
		(self.root / 'iterations' / '0' / 'README.md').write_text('# A0\n')
		(self.root / 'iterations' / '1' / 'README.md').write_text('# A1\n')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '1')
		call_script('autoopt.py', 'end', str(self.work), '--reason', 'done')
		call_script('autoopt.py', 'config', str(self.work), '--set', 'after.ship=branch',
			'--set', 'after.branch_prefix=no', '--reason', 'ship branch')

		# A missing repository or an unusable name changed nothing, so neither
		# holds the search closed.
		autoopt.git('-C', str(repo), 'branch', 'team/topic')
		names = ['bad..name', 'main/faster', 'team']
		# `git init` records whether the file system ignores case.
		if autoopt.git('-C', str(repo), 'config', '--default', 'false',
				'--type=bool', 'core.ignorecase').strip() == 'true':
			names += ['Main/faster', 'TEAM']
		for words in [('--repo', str(self.base / 'moved'), '--name', 'faster')] \
				+ [('--name', name) for name in names]:
			call_script('ship.py', 'branch', str(self.work), *words, '--yes', ok=False)
			self.assertEqual(list(autoopt.reopen_holds(str(self.root))), [])

		call_script('ship.py', 'branch', str(self.work), '--name', 'faster', '--yes')

		# Simulate crash between `git fetch` and `branch.json` write: hold has exact tip.
		branch_json = self.work / 'ship' / 'branch.json'
		orig_tip = json.loads(branch_json.read_text())['tip']
		branch_json.unlink()
		out_reopen = call_script('autoopt.py', 'end', str(self.work), '--reopen', ok=False)
		self.assertIn('cannot be reopened', out_reopen)

		# Codex #8: an extra empty commit with the same tree must be rejected!
		autoopt.git('-C', str(repo), 'checkout', '-q', 'faster')
		autoopt.git('-C', str(repo), '-c', 'user.name=T', '-c', 'user.email=t@local',
			'commit', '--allow-empty', '-qm', 'unrelated')
		autoopt.git('-C', str(repo), 'checkout', '-q', 'main')
		out_changed = call_script('ship.py', 'branch', str(self.work), '--name', 'faster', '--yes', ok=False)
		self.assertIn('already has a branch', out_changed)
		self.assertIn('branch', [h['by'] for h in autoopt.reopen_holds(str(self.root))])

		# Restore exact fetched tip -> recovery succeeds idempotently.
		autoopt.git('-C', str(repo), 'branch', '-f', 'faster', orig_tip)
		call_script('ship.py', 'branch', str(self.work), '--name', 'faster', '--yes')
		self.assertTrue(branch_json.is_file())
		self.assertEqual(json.loads(branch_json.read_text())['tip'], orig_tip)

		# Once recorded, a duplicate call with the same branch name is still refused.
		out_dup = call_script('ship.py', 'branch', str(self.work), '--name', 'faster', '--yes', ok=False)
		self.assertIn('already has a branch', out_dup)

		# Codex R2 #3: mutating refs/pr/1 in repo.git after pr_commits() must not
		# cause ship.py branch to fetch the mutated ref instead of made['tip'].
		bare = self.root / 'repo.git'
		real_pr_commits = autoopt.pr_commits
		def mutate_ref_after_pr_commits(*a, **kw):
			made = real_pr_commits(*a, **kw)
			autoopt.git('-C', str(bare), 'update-ref', 'refs/pr/1', made['base'])
			return made
		branch_args = type('A', (), {'work': str(self.work), 'id': None,
			'name': 'pinned-tip', 'repo': None, 'yes': True})()
		with patch.object(autoopt, 'pr_commits', side_effect=mutate_ref_after_pr_commits):
			ship.branch(branch_args)
		pinned_rec = json.loads((self.work / 'ship' / 'branch.json').read_text())
		actual_pinned = autoopt.git('-C', str(repo), 'rev-parse', 'refs/heads/pinned-tip').strip()
		self.assertEqual(actual_pinned, pinned_rec['tip'])
		self.assertNotEqual(actual_pinned, pinned_rec['base'])

		# Codex #3: once post_command starts, a failure RETAINS the reopen hold
		# (an issue or branch push may already exist on GitHub); a render failure
		# before post_command does NOT acquire the hold.
		autoopt.write_json(self.work / 'ship' / 'rehearsal.json', {
			'digest': 'd1', 'ok': True, 'branches': {}, 'documents': ['bugs']})
		args = type('A', (), {'work': str(self.work), 'approved': True,
			'digest': 'd1', 'branch': [], 'other_owner': False})()
		with patch.object(ship, 'render_document', return_value=(1, 'lint fail')), \
				patch.object(ship, 'github', return_value=({}, ['bugs'], 'owner/repo')), \
				patch.object(autoopt, 'hold_reopen') as hold_mock, \
				patch.object(autoopt, 'ship_posted', return_value=None), \
				patch.object(ship, 'inputs_digest', return_value='d1'), \
				self.assertRaises(SystemExit):
			ship.post(args)
		self.assertEqual(hold_mock.call_count, 0)

		# Codex R5 #2: concurrent ship.post is serialised under _end_lock.
		with autoopt._end_lock(str(self.root)), \
				patch.object(ship, 'github', return_value=({}, ['bugs'], 'owner/repo')), \
				patch.object(ship, 'inputs_digest', return_value='d1'), \
				patch.object(ship, 'call') as post_call_mock, \
				self.assertRaises(SystemExit):
			ship.post(args)
		self.assertEqual(post_call_mock.call_count, 0)

		with patch.object(ship, 'call', return_value=(1, 'comment failed after issue opened')), \
				patch.object(ship, 'render_document', return_value=(0, 'ok')), \
				patch.object(ship, 'github', return_value=({}, ['bugs'], 'owner/repo')), \
				patch.object(autoopt, 'hold_reopen') as hold_mock, \
				patch.object(autoopt, 'ship_posted', return_value=None), \
				patch.object(ship, 'inputs_digest', return_value='d1'), \
				self.assertRaises(SystemExit):
			ship.post(args)
		self.assertEqual(hold_mock.call_count, 1)
		self.assertEqual(hold_mock.call_args.args[1:], ('step 5', 'GitHub documents posted'))

		# Codex R7 #2: changing a document input during `ship.py rehearse` must
		# refuse rather than stamping a digest for unreviewed content.
		bugs_dir = Path(ship.folder(str(self.work), 'bugs'))
		bugs_dir.mkdir(parents=True, exist_ok=True)
		(bugs_dir / 'prose.md').write_text('original prose\n')
		(bugs_dir / 'body.md').write_text('<!-- title: Bug -->\noriginal prose\n')
		(bugs_dir / 'body.title').write_text('Bug\n')
		def tamper_after_preview(*a, **kw):
			(bugs_dir / 'prose.md').write_text('tampered after preview\n')
			return (0, 'preview ok')
		reh_args = type('A', (), {'work': str(self.work), 'branch': []})()
		with patch.object(ship, 'render_document', return_value=(0, 'ok')), \
				patch.object(ship, 'call', side_effect=tamper_after_preview), \
				patch.object(ship, 'github', return_value=({}, ['bugs'], 'owner/repo')), \
				patch.object(ship, 'prefix_problem', return_value=None), \
				self.assertRaises(SystemExit):
			ship.rehearse(reh_args)

		# Codex R8 #7: changing `after.branch_prefix` between preview and _end_lock
		# refuses default-named `ship.py branch --yes`.
		def flip_prefix_after_pr_commits(*a, **kw):
			made = real_pr_commits(*a, **kw)
			c = autoopt.load_config(str(self.root))
			c['after'] = dict(c.get('after') or {}, branch_prefix='yes')
			autoopt.write_json(self.root / 'config.json', c)
			return made
		def_branch_args = type('A', (), {'work': str(self.work), 'id': None,
			'name': None, 'repo': None, 'yes': True})()
		with patch.object(autoopt, 'pr_commits', side_effect=flip_prefix_after_pr_commits), \
				self.assertRaises(SystemExit):
			ship.branch(def_branch_args)
		c_fix = autoopt.load_config(str(self.root))
		c_fix['after'] = dict(c_fix.get('after') or {}, branch_prefix='no')
		autoopt.write_json(self.root / 'config.json', c_fix)

		# Codex R8 #2: committing an unmeasured file onto an intermediate ancestor
		# branch (`autoopt/1` while A2 is winner) must refuse `ship.py branch --yes`.
		call_script('autoopt.py', 'new', str(self.work), '--id', '2',
			'--parent', '1', '--title', 'faster2', '--category', 'MICRO', '--after-end')
		checkout2 = Path(autoopt.checkout_dir(str(self.root), 2, autoopt.load_config(str(self.root))))
		(checkout2 / 'val').write_text('3.0\n')
		(self.root / 'iterations' / '2' / 'notes.md').write_text(
			''.join('## {}\nx\n\n'.format(s) for s in autoopt.NOTES_REQUIRED)
			+ '## Change\nname: lower val\nLower val to 3.0.\n\n'
			+ '## Commit message\nLower val to 3.0\n\nWhat changed, and what stays the same.\n')
		(self.root / 'iterations' / '2' / 'README.md').write_text('# A2\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '2'), '--no-promote')
		call_script('autoopt.py', 'promote', str(self.work), '--id', '2')
		checkout1 = Path(autoopt.checkout_dir(str(self.root), 1, autoopt.load_config(str(self.root))))
		orig_tip1 = autoopt.git('-C', str(bare), 'rev-parse', 'autoopt/1').strip()
		(checkout1 / 'unmeasured.txt').write_text('sneaky\n')
		autoopt.git('-C', str(checkout1), 'add', 'unmeasured.txt')
		autoopt.git('-C', str(checkout1), '-c', 'user.name=T', '-c', 'user.email=t@t',
			'commit', '-qm', 'unmeasured-intermediate')
		out_inter = call_script('ship.py', 'branch', str(self.work), '--name', 'inter-bad', '--yes', ok=False)
		self.assertIn('commit', out_inter.lower())
		autoopt.git('-C', str(checkout1), 'reset', '--hard', '-q', orig_tip1)

		# Codex R9 #6: an open optimization PR carrying an earlier winner (A1) must
		# NOT mark ship COMPLETE or be skipped by `ship.post` once A2 is promoted.
		opt_dir = Path(ship.folder(str(self.work), 'optimization'))
		opt_dir.mkdir(parents=True, exist_ok=True)
		autoopt.write_json(opt_dir / 'pr.json', {
			'id': 1, 'url': 'https://github.com/owner/repo/pull/99'})
		cfg_gh = autoopt.load_config(str(self.root))
		orig_remote = (cfg_gh.get('repo') or {}).get('remote_url')
		cfg_gh.setdefault('repo', {})['remote_url'] = 'https://github.com/owner/repo.git'
		cfg_gh['after'] = dict(cfg_gh.get('after') or {}, ship='github',
			ship_documents=['optimization'], branch_prefix='no')
		autoopt.write_json(self.root / 'config.json', cfg_gh)
		rows_stale_pr = dict((n, st) for n, st, _, _ in stages.collect(str(self.work)))
		self.assertEqual(rows_stale_pr['ship'], stages.RUNNING)
		autoopt.write_json(self.work / 'ship' / 'rehearsal.json', {
			'digest': 'dopt', 'ok': True, 'branches': {}, 'documents': ['optimization']})
		opt_post_args = type('A', (), {'work': str(self.work), 'approved': True,
			'digest': 'dopt', 'branch': [], 'other_owner': False})()
		with patch.object(ship, 'github', return_value=({}, ['optimization'], 'owner/repo')), \
				patch.object(ship, 'inputs_digest', return_value='dopt'), \
				self.assertRaises(SystemExit):
			ship.post(opt_post_args)
		(opt_dir / 'pr.json').unlink()
		if orig_remote is None:
			cfg_gh['repo'].pop('remote_url', None)
		else:
			cfg_gh['repo']['remote_url'] = orig_remote
		cfg_gh['after']['ship'] = 'branch'
		autoopt.write_json(self.root / 'config.json', cfg_gh)

		# Codex R9 #2: active runner holding shared _lifecycle_lock blocks `ship.py branch --yes`.
		with autoopt._lifecycle_lock(str(self.root), exclusive=False):
			out_br_busy = call_script('ship.py', 'branch', str(self.work),
				'--name', 'busy-branch', '--yes', ok=False)
		self.assertIn('runner is currently active', out_br_busy)

		# Codex R9 #1: remeasuring an intermediate ancestor (A1 while A2 is winner)
		# must change `ship.inputs_digest` so an old rehearsal digest is rejected.
		digest_before_inter = ship.inputs_digest(str(self.work), [], {})
		(checkout1 / 'unreviewed.txt').write_text('sneaky-remeasured\n')
		autoopt.git('-C', str(checkout1), 'add', 'unreviewed.txt')
		call_script('run_iteration.py', str(self.root / 'iterations' / '1'), '--rerun', '--no-promote')
		self.assertNotEqual(ship.inputs_digest(str(self.work), [], {}), digest_before_inter)

		# Codex R6 #1 + R7 #11: modifying the real repository checkout (src/val) and
		# rerunning recorded winner A2 after `end` changes both commit and median and
		# refuses `ship.py branch --yes`.
		before_r2 = autoopt.load_result(str(self.root), 2)
		(checkout2 / 'val').write_text('7.0\n')
		call_script('run_iteration.py', str(self.root / 'iterations' / '2'), '--rerun', '--no-promote')
		after_r2 = autoopt.load_result(str(self.root), 2)
		self.assertNotEqual(after_r2['commit'], before_r2['commit'])
		self.assertEqual(after_r2['objective']['median'], 7.0)
		out_br_div = call_script('ship.py', 'branch', str(self.work), '--name', 'diverged', '--yes', ok=False)
		self.assertIn('changed', out_br_div)


if __name__ == '__main__':
	result = unittest.TextTestRunner(verbosity=2).run(
		unittest.defaultTestLoader.loadTestsFromTestCase(StateMachineTests))
	failed = len(result.failures) + len(result.errors)
	skipped = len(result.skipped)
	passed = result.testsRun - failed - skipped
	suffix = ', {} skipped'.format(skipped) if skipped else ''
	print('{} passed, {} failed{}'.format(passed, failed, suffix))
	sys.exit(int(bool(failed)))
