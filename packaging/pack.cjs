// Stage only distributable sources. Never pack the developer's workspace.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const {execFileSync} = require('node:child_process');
const {Readable} = require('node:stream');
const {pipeline} = require('node:stream/promises');
const root = path.resolve(__dirname, '..');
const output = path.join(root, 'dist');
const platform = process.platform + '-' + process.arch;
const spec = require('./runtimes.json')[platform];
const pkg = require('../package.json');

async function pack() {
  if (!spec || (process.platform === 'linux' && !process.report.getReport().header.glibcVersionRuntime))
    throw Error('Unsupported runtime platform: ' + platform);
  fs.mkdirSync(output, {recursive:true});
  const stage = fs.mkdtempSync(path.join(os.tmpdir(), 'modernize-pack-'));
  const npm = (...args) => execFileSync(process.execPath, [process.env.npm_execpath, ...args],
    {cwd:stage, stdio:'inherit'});
  const copy = (name, dest = name) => {
    const source = path.join(root, name);
    if (!fs.lstatSync(source).isFile()) throw Error('Expected regular file: ' + name);
    fs.mkdirSync(path.dirname(path.join(stage, dest)), {recursive:true});
    fs.copyFileSync(source, path.join(stage, dest));
  };
  try {
    const cache = path.join(output, spec.sha256 + '.tar.gz');
    const archive = path.join(stage, 'runtime.tar.gz');
    if (fs.existsSync(cache)) fs.copyFileSync(cache, archive);
    else {
      const response = await fetch(spec.url);
      if (!response.ok) throw Error('Runtime download failed: ' + response.status);
      await pipeline(Readable.fromWeb(response.body), fs.createWriteStream(archive));
    }
    if (crypto.createHash('sha256').update(fs.readFileSync(archive)).digest('hex') !== spec.sha256)
      throw Error('Incorrect Python archive digest. Check ' + cache);
    if (!fs.existsSync(cache)) fs.copyFileSync(archive, cache);
    for (const file of require('./engine-files.json')) copy(file);
    for (const file of ['README.md','LICENSE','CHANGELOG.md','bin/modernize.cjs','bin/workspace.cjs','bin/data.cjs','bin/load.cjs','bin/plan.cjs','bin/discovery.cjs','bin/onboarding.cjs','scripts/application.py','scripts/run_lifecycle.py',
      'scripts/coverage_gate.py','scripts/parity_runner.py','scripts/business_review.py','scripts/governance.py','examples/ORDER-VALIDATION.cbl',
      'examples/db/VALIDATE_ORDER.sql','tests/fixtures/order_validation.json','package-lock.json',
      'package.json','docs/end-to-end.md','docs/migration-planning.md','docs/oracle-postgres.md','docs/relational-mongodb.md','docs/roadmap.md']) copy(file);
    for (const file of ['server.py','operations.py','index.html','style.css','app.js']) copy('modernize_dashboard/'+file);
    copy('package-lock.json','engine-lock.json');
    npm('ci','--omit=dev','--ignore-scripts','--prefer-offline','--no-audit','--no-fund');
    const manifest = {
      name:pkg.name + '-' + platform, version:pkg.version,
      description:pkg.description, license:pkg.license,
      homepage:pkg.homepage, repository:pkg.repository, bugs:pkg.bugs, keywords:pkg.keywords,
      os:[process.platform], cpu:[process.arch], engines:{node:'>=24'},
      ...(process.platform === 'linux' ? {libc:['glibc']} : {}),
      bin:{modernize:'bin/modernize.cjs'}, dependencies:pkg.dependencies,
      bundledDependencies:Object.keys(pkg.dependencies), python:spec
    };
    fs.writeFileSync(path.join(stage,'package.json'), JSON.stringify(manifest,null,2));
    npm('pack','--ignore-scripts','--silent','--pack-destination',output);
  } finally {
    fs.rmSync(stage,{recursive:true,force:true,maxRetries:3});
  }
}

pack().catch(error => { console.error(error.message); process.exitCode = 1; });
