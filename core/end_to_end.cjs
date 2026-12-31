/** Execute one paired scenario in disposable local environments. Never log payloads. */
const {isDeepStrictEqual: equal} = require('node:util');
const {createHash} = require('node:crypto');
const fs = require('node:fs');
const {performance} = require('node:perf_hooks');

function requireCheck(ok, name) {
  if (!ok) throw new Error('check:' + name);
}

function origin(value) {
  const url = new URL(value);
  requireCheck(url.protocol === 'http:' && url.hostname === '127.0.0.1' &&
    value === url.origin, 'loopback origin required');
  return value;
}

function local(base, path) {
  const url = new URL(path, base);
  requireCheck(path.startsWith('/') && url.origin === base && !url.username && !url.password,
    'invalid local path');
  return url;
}

function digest(value) {
  return createHash('sha256').update(JSON.stringify(value, (_, v) =>
    v && typeof v === 'object' && !Array.isArray(v)
      ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
      : v)).digest('hex');
}

async function snapshot(database, specs) {
  if (!specs.length) return [];
  let read, close;
  if (database.mongo) {
    const {MongoClient, BSON} = require('mongodb');
    requireCheck(/^mongodb:\/\/127\.0\.0\.1:\d+\/\w+$/.test(database.mongo), 'local MongoDB required');
    const client = new MongoClient(database.mongo, {directConnection: true, serverSelectionTimeoutMS: 3000});
    read = async name => BSON.EJSON.serialize(await client.db().collection(name).find().limit(10001).toArray());
    close = () => client.close();
  } else {
    const db = new (require('node:sqlite').DatabaseSync)(database.sqlite, {readOnly: true});
    read = name => db.prepare('SELECT * FROM "' + name + '" LIMIT 10001').all();
    close = () => db.close();
  }
  try {
    const result = [];
    for (const {table, key} of specs) {
      requireCheck(/^[A-Za-z_]\w*$/.test(table) && key, 'invalid table or key');
      const rows = await read(table);
      requireCheck(rows.length <= 10000, 'fixture database too large');
      const indexed = new Map();
      for (const row of rows) {
        const id = JSON.stringify(row[key]);
        requireCheck(row[key] != null && !indexed.has(id), 'missing or duplicate key');
        indexed.set(id, row);
      }
      result.push(Object.fromEntries([...indexed].sort(([a], [b]) => a.localeCompare(b))));
    }
    return result;
  } finally {
    await close();
  }
}

async function api(target, scenario, path, runtime) {
  const {method, headers, body} = scenario.request;
  const url = local(target.api, path);
  requireCheck(/^(GET|POST|PUT|PATCH|DELETE)$/.test(method), 'invalid HTTP method');
  const response = await fetch(url, {
    method, headers: {'content-type': 'application/json', ...headers},
    body: JSON.stringify(body), redirect: 'error', signal: AbortSignal.timeout(8000)
  });
  runtime.revision = response.headers.get('x-application-sha256');
  const content = await response.text();
  const selected = {};
  for (const h of new Set(['content-type', ...(scenario.headers || [])])) {
    selected[h] = response.headers.get(h);
    requireCheck(selected[h] !== null || (h === 'content-type' && !content), 'missing response header');
  }
  return {status: response.status, headers: selected,
    body: content && selected['content-type']?.includes('json') ? JSON.parse(content) : content};
}

async function workflow(target, scenario, path, executablePath, runtime) {
  const {chromium} = require('playwright-core');
  const cached = chromium.executablePath();
  const binary = executablePath || (fs.existsSync(cached) && cached);
  const browser = await chromium.launch(binary ? {executablePath: binary} : {channel: 'chrome'});
  try {
    const page = await browser.newPage({serviceWorkers: 'block'});
    page.setDefaultTimeout(5000);
    const failures = [];
    page.on('pageerror', () => failures.push('script'));
    page.on('response', r => {
      if (r.status() >= 400 && ['document','fetch','xhr','script'].includes(r.request().resourceType()))
        failures.push('response');
    });
    await page.context().route('**/*', route => {
      if ([target.web, target.api].includes(new URL(route.request().url()).origin)) return route.continue();
      failures.push('external request');
      return route.abort();
    });
    await page.context().routeWebSocket('**/*', socket => socket.close());
    const navigation = await page.goto(local(target.web, path).href);
    runtime.revision = await navigation.headerValue('x-application-sha256');
    const assertions = [];
    for (const step of scenario.browser.steps) {
      if (step.fill) await page.locator(step.fill).fill(step.value);
      else if (step.click) await page.locator(step.click).click();
      else if (step.expect && typeof step.text === 'string') {
        const locator = page.locator(step.expect);
        await locator.waitFor({state: 'visible'});
        await page.waitForFunction(({expect, text}) =>
          document.querySelector(expect)?.innerText.trim() === text, step);
        assertions.push([new URL(page.url()).pathname, (await locator.innerText()).trim()]);
      } else requireCheck(false, 'invalid browser step');
    }
    requireCheck(assertions.length && !failures.length, 'browser workflow');
    return {assertions, final: new URL(page.url()).pathname};
  } finally {
    await browser.close();
  }
}

async function run({config, scenario}) {
  const targets = [config.legacy, config.modern];
  const action = scenario.request || scenario.browser;
  const specs = scenario.database || [];
  requireCheck(config.isolated === true && !!scenario.request !== !!scenario.browser,
    'isolated targets and exactly one action required');
  for (const t of targets) {
    origin(t.api);
    t.web = origin(t.web || t.api);
  }
  requireCheck(![targets[0].api, targets[0].web].some(v => [targets[1].api, targets[1].web].includes(v)),
    'shared environment');
  if (specs.length) {
    const ids = targets.map(t => t.database.mongo || fs.realpathSync(t.database.sqlite));
    requireCheck(ids[0] !== ids[1], 'shared database');
  }
  const paths = [action.path, action.modern_path || action.path];
  targets.forEach((t, i) => local(scenario.request ? t.api : t.web, paths[i]));
  requireCheck(!scenario.request || Number.isInteger(scenario.expected_status), 'expected status required');
  requireCheck(!scenario.browser || scenario.browser.steps?.some(s => s.expect && s.text?.trim()),
    'visible browser assertion required');
  requireCheck(specs.every(s => ['insert', 'update', 'delete', 'none'].includes(s.change)),
    'expected database change required');
  const measure = async (t, i) => {
    const start = performance.now();
    const runtime = {};
    const result = scenario.request ? await api(t, scenario, paths[i], runtime)
      : await workflow(t, scenario, paths[i], config.executable, runtime);
    const revision = /^[a-f0-9]{64}$/.test(runtime.revision) ? runtime.revision : null;
    return {result, revision, ms: performance.now() - start};
  };
  const snapshots = () => Promise.all(targets.map(t => snapshot(t.database, specs)));
  const before = await snapshots();
  requireCheck(equal(...before), 'database seed mismatch');
  const legacy = await measure(targets[0], 0);
  const modern = await measure(targets[1], 1);
  const after = await snapshots();
  const failures = [];
  if (scenario.request && legacy.result.status !== scenario.expected_status) failures.push('expected status');
  for (const key of Object.keys(legacy.result)) {
    if (!equal(legacy.result[key], modern.result[key])) failures.push(key);
  }
  if (!equal(...after)) failures.push('database state');
  const changes = specs.map(({table, change, integration}, i) => {
    const a = before[0][i], b = after[0][i];
    const kinds = new Set();
    for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
      if (!Object.hasOwn(a, k)) kinds.add('insert');
      else if (!Object.hasOwn(b, k)) kinds.add('delete');
      else if (!equal(a[k], b[k])) kinds.add('update');
    }
    if (!kinds.size) kinds.add('none');
    if (kinds.size !== 1 || !kinds.has(change)) failures.push('unexpected change in ' + table);
    return {table, change, integration};
  });
  const evidence = (m, i) => ({
    path: local(targets[i].api, paths[i]).pathname, revision: m.revision, status: m.result.status,
    response: digest(m.result), before: digest(before[i]), after: digest(after[i]), ms: m.ms
  });
  return {failures, legacy: evidence(legacy, 0), modern: evidence(modern, 1), changes,
    role: scenario.role, method: scenario.request?.method || 'PAGE',
    assertions: legacy.result.assertions?.map(([path]) => path)};
}

run(JSON.parse(fs.readFileSync(0, 'utf8'))).catch(error => ({
  failures: [error.message.startsWith('check:') ? error.message.slice(6) :
    error.name === 'TimeoutError' ? 'browser timeout' : 'execution failed']
})).then(report => process.stdout.write(JSON.stringify(report)));
