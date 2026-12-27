// Real-browser checks of the saved shell: one question per page load, releases,
// a silent or faulty server and the change-over from the previous worker. The
// server only imitates static files and what server/app.py fills in.
const playwright = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const assert = require('node:assert/strict');
const web = path.resolve(__dirname, '../../web');
const worker = fs.readFileSync(path.join(web, 'sw.js'), 'utf8');
const inventory = worker.match(/const SHELL = \[[\s\S]*?\];/)[0];
const shell = [...inventory.matchAll(/"([^"]+)"/g)].map((match) => match[1]);
const previousWorker = fs.readFileSync(path.join(__dirname, 'fixtures/network-first-worker.js'), 'utf8').replace('const SHELL = [];', inventory);
const types = { '.js': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.webmanifest': 'application/manifest+json', '.svg': 'image/svg+xml', '.png': 'image/png' };
const engine = process.env.JOBTRACKER_BROWSER_ENGINE || 'chromium';
const TRACKER = '/phone/jobtracker/', WEIGHT = '/phone/weight/';

// The files on the server are of `disk` while a copy is not followed by a restart.
let release, disk, serve, faults = {}, onHit, hits = [];
// While the VPN sleeps nothing is answered. Once it wakes, the waiting requests are.
let silence = null, wake = () => {};
const sleepVpn = () => { silence = new Promise((resolve) => { wake = () => { silence = null; resolve(); }; }); };
// Every text file tells which release it came from, so a page can show a mixture.
function body(name, from = disk || release) {
  const file = path.join(web, name.endsWith('/') ? `${name}index.html` : name);
  if (!file.startsWith(web + path.sep) || !fs.existsSync(file)) return null;
  if (name === '/sw.js') return { named: serve === 'named' && fill(release), source: worker, previous: previousWorker }[serve];
  const type = path.extname(file);
  if (type === '.js') return `${fs.readFileSync(file, 'utf8')}\n;(globalThis.releases ??= []).push("${from}");`;
  if (type === '.css') return `${fs.readFileSync(file, 'utf8')}\n:root { --release: ${from}; }`;
  if (type === '.html') return fs.readFileSync(file, 'utf8').replace('<html ', `<html data-release="${from}" `);
  return fs.readFileSync(file);
}
function fill(name) {
  const digests = shell.map((file) => [file, crypto.createHash('sha256').update(body(file, name)).digest('hex').slice(0, 16)]);
  return worker.replace('"jobtracker-source"', `"jobtracker-${name}"`).replace('const DIGESTS = {};', `const DIGESTS = ${JSON.stringify(Object.fromEntries(digests))};`);
}
// A fault is a status with another page, a redirect, a header that forbids saving, or another text, status or type.
const server = http.createServer(async (req, res) => {
  const name = req.url.split('?')[0];
  hits.push(name); onHit?.(name);
  if (silence) await silence;
  if (faults[name] === 'redirect') { res.writeHead(302, { Location: '/api/private' }); res.end(); return; }
  if (typeof faults[name] === 'number') { res.writeHead(faults[name], { 'Content-Type': 'text/html' }); res.end('<p>not the file</p>'); return; }
  const content = faults[name]?.text ?? (name === '/api/private' ? 'private' : body(name));
  if (content === null) { res.writeHead(404); res.end(); return; }
  res.writeHead(faults[name]?.status ?? 200, { 'Content-Type': faults[name]?.type ?? types[path.extname(name)] ?? (name.endsWith('/') ? 'text/html' : 'text/javascript'), 'Cache-Control': 'no-cache', ...(faults[name] === 'vary' ? { Vary: '*' } : {}) });
  res.end(content);
});

(async () => {
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve));
  const url = `http://127.0.0.1:${server.address().port}`;
  const browser = await playwright[engine].launch({ headless: true, ...(engine === 'chromium' && process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE } : {}) });
  const errors = [];
  let context, page;
  async function until(check, argument) {
    for (const end = Date.now() + 20000; !await page.evaluate(check, argument);) {
      // Look only now: opening a cache that the new worker just removed creates it again.
      if (Date.now() > end) assert.fail(`waited too long for ${argument}: ${JSON.stringify([await shells(), await workers()])}`);
      await page.waitForTimeout(50);
    }
  }
  // The releases of the saved text files, for each shell on this phone.
  const shells = () => page.evaluate(async () => Object.fromEntries(await Promise.all((await caches.keys()).map(async (name) => {
    const cache = await caches.open(name);
    const texts = await Promise.all((await cache.keys()).map(async (key) => (await cache.match(key)).text()));
    return [name, [...new Set(texts.flatMap((text) => text.match(/(?<=data-release="|push\("|--release: )\w+(?=["; ])/g) || []))].join()];
  }))));
  // Installing, waiting, active and in charge of this page.
  const workers = () => page.evaluate(async () => {
    const { installing, waiting, active } = await navigator.serviceWorker.getRegistration() || {};
    return [installing, waiting, active, navigator.serviceWorker.controller].map((worker) => worker?.state);
  });
  // The worker of this release is in charge and its complete shell is the only one.
  const settled = (name) => until(async ([wanted, count]) => {
    const registration = await navigator.serviceWorker.getRegistration();
    return registration?.active?.state === 'activated' && !registration.installing && !registration.waiting && navigator.serviceWorker.controller &&
      (await caches.keys()).join() === wanted && (await (await caches.open(wanted)).keys()).length === count;
  }, [`jobtracker-${name}`, shell.length]);
  // Ask the browser for the new worker now and wait until no installation runs.
  const update = () => page.evaluate(async () => {
    const registration = await navigator.serviceWorker.getRegistration();
    await registration.update();
    while (registration.installing || registration.waiting) await new Promise((resolve) => setTimeout(resolve, 50));
  });

  // A cold start: the page is new and the time runs until its first screen works.
  async function start(profile = TRACKER) {
    await page?.close();
    hits = []; page = await context.newPage();
    page.on('pageerror', (error) => errors.push(error.message));
    const began = Date.now();
    await page.goto(`${url}${profile}?from=home`);
    await page.waitForSelector('#setup:not(.hidden)');
    const elapsed = Date.now() - began;
    assert.equal(await page.locator('#setup h1').textContent(), profile === WEIGHT ? 'Weight' : 'JobTracker', 'each profile keeps its own shell');
    const found = await page.evaluate(() => [document.documentElement.dataset.release, ...globalThis.releases,
      ...[...document.styleSheets].map((sheet) => sheet.cssRules[sheet.cssRules.length - 1].style.getPropertyValue('--release').trim())]);
    assert.ok(found.length > 45, `all files report their release: ${found.length}`);
    assert.equal(new Set(found).size, 1, `one release per page: ${found}`);
    return { elapsed, release: found[0], files: hits.filter((name) => name !== '/sw.js') };
  }
  async function newPhone(how = 'named') {
    wake(); await context?.close();
    release = 'one'; disk = null; serve = how; faults = {}; onHit = null; page = null;
    context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    await context.newPage(); // WebKit may drop the storage of a context without pages
  }
  async function install(how = 'named') {
    await newPhone(how);
    await start();
    await settled({ named: 'one', source: 'source', previous: 'v34' }[how]);
  }
  async function offline(expected) {
    await context.setOffline(true);
    for (const profile of [WEIGHT, TRACKER]) assert.equal((await start(profile)).release, expected, 'offline start');
    await context.setOffline(false);
  }

  // An unchanged start asks one question and no shell file. Nothing else is saved.
  await install();
  let next = await start();
  assert.deepEqual(next.files, [], 'an unchanged shell is not requested again');
  assert.ok(hits.length <= 2, 'one version question and the check of the browser itself');
  assert.deepEqual(await page.evaluate(async () => (await (await caches.open('jobtracker-one')).keys()).map((request) => request.url.slice(location.origin.length)).sort()), [...shell].sort());
  for (const headers of [{ Range: 'bytes=0-0' }, { Authorization: 'Bearer synthetic' }]) {
    hits = [];
    await page.evaluate((sent) => fetch('/app.js', { headers: sent }), headers);
    assert.deepEqual(hits, ['/app.js'], `${Object.keys(headers)} goes past the worker`);
  }

  // A server that never answers costs one deadline, not one per import level.
  sleepVpn();
  for (const profile of [TRACKER, WEIGHT]) {
    next = await start(profile);
    assert.equal(next.release, 'one');
    assert.deepEqual(next.files, []);
    assert.ok(next.elapsed >= 1900 && next.elapsed < 3900, `one deadline for ${profile}: ${next.elapsed} ms`);
  }
  wake();
  await offline('one');

  // The first start after a release shows it. While the new worker cannot install,
  // the old shell stays whole and nothing of the new one is saved.
  for (const fault of [500, 200, 'redirect', { text: '' }, 'vary', { type: 'text/plain' }, { status: 503 }]) {
    release = 'two'; faults = { '/legacy.js': fault };
    for (const profile of [TRACKER, WEIGHT]) assert.equal((await start(profile)).release, 'two', 'the first start after a release shows it');
    await update();
    assert.deepEqual(await shells(), { 'jobtracker-one': 'one' }, `nothing is saved after ${JSON.stringify(fault)}`);
    await offline('one');
  }
  // Files replaced halfway the installation are not saved as one release either.
  faults = {}; let switches = 0;
  onHit = (name) => { if (name === '/legacy.js') release = `halfway${++switches}`; };
  await update();
  assert.ok(switches > 0);
  assert.deepEqual(await shells(), { 'jobtracker-one': 'one' }, 'a release halfway the installation');
  onHit = null; release = 'three';
  assert.equal((await start()).release, 'three');
  await settled('three');
  await offline('three');

  // A copy without a restart: the server still names this release, its files are of
  // another one. A complete shell does not notice, a file that is gone waits.
  await start();
  const savedModule = () => page.evaluate(async () => {
    const saved = await caches.match('/shared/dom.js');
    return saved ? (await saved.text()).match(/push\("(\w+)"\);$/)?.[1] || 'another file' : 'missing';
  });
  for (const fault of [200, { text: '' }, { type: 'text/plain' }, { status: 503 }, 'copy']) {
    await page.evaluate(async () => (await caches.open('jobtracker-three')).delete('/shared/dom.js'));
    if (fault === 'copy') disk = 'four'; else faults = { '/shared/dom.js': fault };
    hits = [];
    await page.reload();
    await page.waitForLoadState('load');
    assert.deepEqual(hits.filter((name) => name !== '/sw.js'), ['/shared/dom.js']);
    assert.equal(await savedModule(), 'missing', `not saved in place of a lost file: ${JSON.stringify(fault)}`);
    faults = {}; disk = null; errors.length = 0;
    assert.deepEqual((await start()).files, ['/shared/dom.js'], 'a lost file comes back at the next good start');
    assert.equal(await savedModule(), 'three');
    await offline('three');
    assert.deepEqual((await start()).files, []);
  }

  // A server that stops telling the version cannot keep a phone on an old release.
  release = 'four'; faults = { '/sw.js': 500 };
  assert.equal((await start()).release, 'four', 'no version in the answer');
  assert.deepEqual(await shells(), { 'jobtracker-three': 'three' });
  faults = {}; serve = 'source';
  assert.equal((await start()).release, 'four', 'the name in the source is not a version');
  await settled('source');
  release = 'five';
  for (const profile of [TRACKER, WEIGHT]) assert.equal((await start(profile)).release, 'five', 'a worker without a version asks the network');
  await offline('five');
  serve = 'named';
  assert.equal((await start()).release, 'five');
  await settled('five');

  // A new phone during a copy that stops halfway: the page still gets good files, its
  // installation another module. Nothing of it may stay once the files are back.
  for (const copy of ['module', 'all']) {
    await newPhone();
    let asked = 0;
    onHit = (name) => {
      if (name !== '/app.js' || !asked++) return;
      if (copy === 'all') disk = 'two'; else faults = { '/app.js': { text: 'import { later } from "/shared/dom.js";' } };
    };
    await start();
    for (const end = Date.now() + 20000; asked < 2;) { assert.ok(Date.now() < end); await page.waitForTimeout(50); }
    await until(async () => !await navigator.serviceWorker.getRegistration(), 'the failed installation');
    assert.deepEqual(await shells(), {}, 'files of another release are not saved under this name');
    onHit = null; faults = {}; disk = null;
    assert.equal((await start()).release, 'one');
    await until(() => !!navigator.serviceWorker.controller, 'the first good installation');
    await offline('one');
    // WebKit keeps the registration only from the second good start on, with the previous worker as well.
    await start();
    await settled('one');
    assert.deepEqual((await start()).files, []);
  }

  // Phones with the previous worker: their first start after this release still
  // runs through that worker, a later one through this one. And back again.
  await install('previous');
  await offline('one');
  release = 'two'; serve = 'named';
  assert.equal((await start()).release, 'two', 'the previous worker asks the network first');
  await settled('two');
  sleepVpn();
  next = await start(WEIGHT);
  assert.equal(next.release, 'two'); assert.deepEqual(next.files, []);
  wake();
  release = 'three'; serve = 'previous';
  assert.equal((await start()).release, 'three', 'a rollback to the previous worker is a release as well');
  await settled('v34');
  await offline('three');

  assert.deepEqual(errors, []);
  await browser.close(); server.closeAllConnections(); server.close();
  console.log(JSON.stringify({ shellRelease: 'passed', engine, covered: ['one version question per start', 'silent server costs one deadline',
    'first start after a release', 'wrong, redirected, unsaved and interrupted installation', 'profiles offline', 'repair of a lost file', 'files of another release under this name',
    'server without a version', 'previous worker, change-over and rollback'] }));
})().catch((error) => { console.error(error); process.exit(1); });
