#!/usr/bin/env node
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {createHash} = require('node:crypto');
const {spawnSync, execFileSync} = require('node:child_process');
const pkg = require('../package.json');
const workspace = require('./workspace.cjs');
const root = path.resolve(__dirname, '..');
const usage = 'modernize ' + pkg.version + '  |  Run from your project directory\n\n' +
  '  scan [dir] [--json]  Inspect source technologies without writing files\n' +
  '  init                 Guided setup in a terminal (starter config when piped)\n' +
  '  init --wizard        Force guided setup, including scripted answers\n' +
  '  init --example       Create the order demo in an empty directory\n' +
  '  init --defaults      Write a starter COBOL configuration without prompts\n' +
  '  data --help          Check connections, discover schemas, profile or assess migration readiness\n' +
  '  dashboard            Open the local progress dashboard [--port PORT] [--no-open]\n' +
  '  workspace            Show project, configuration and output locations\n' +
  '  config show|check    Inspect or validate project settings\n' +
  '  config set KEY VALUE Update a supported setting without overwriting other keys\n' +
  '  history [ID] [--json] Browse previous attempts and stage outcomes\n' +
  '  setup [--browser]    Prepare Python and dependencies, optionally install Chromium\n' +
  '  doctor               Check bundled runtime and engine dependencies\n' +
  '  run                  Plan, pause for review, then build and validate\n' +
  '  resume [RUN_ID]      Recheck inputs and reuse verified stages\n' +
  '  verify RUN_ID        Verify archived evidence\n' +
  '  audit                Inspect a configured application\n' +
  '  parity               Compare scenarios against a build\n' +
  '  validate             Evaluate coverage and release checks\n' +
  '  review ...           Guided business review (list, show, answer, map, deprecate, approve)\n' +
  '  governance ...       SBOM, manifest signing, verification, redacted audit export & retention\n' +
  '  status               Show the latest release decision\n\n' +
  'Use --project DIR to select a workspace, or --config FILE for a custom profile.\n' +
  'Use modernize run --help for lifecycle flags. Exit 2 means approval pending on a valid run.';

function findSystemPython() {
  const candidates = [process.env.PYTHON, 'python3', 'python'].filter(Boolean);
  for (const bin of candidates) {
    const check = spawnSync(bin, ['-c', 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)'], {stdio:'ignore'});
    if (check.status === 0) return bin;
  }
  throw Error('Python 3.10+ is required for this command. Install Python or set PYTHON, or use the bundled platform tarball from GitHub Releases.');
}

function interpreter() {
  if (!pkg.python) return findSystemPython();
  const sha = pkg.python.sha256;
  const base = path.join(os.homedir(), '.modernize', 'runtimes');
  const dest = path.join(base, sha);
  const python = path.join(dest, 'python', process.platform === 'win32' ? 'python.exe' : 'bin/python3');
  if (!fs.existsSync(python)) {
    const archive = path.join(root, 'runtime.tar.gz');
    if (createHash('sha256').update(fs.readFileSync(archive)).digest('hex') !== sha)
      throw Error('Python archive failed integrity check. Reinstall this package.');
    fs.mkdirSync(base, {recursive:true, mode:0o700});
    const tmp = fs.mkdtempSync(path.join(base, 'unpack-'));
    try {
      execFileSync('tar', ['-xzf', archive, '-C', tmp], {stdio:'inherit'});
      fs.renameSync(tmp, dest);
    } catch (err) {
      if (!fs.existsSync(python)) throw err;
    } finally {
      fs.rmSync(tmp, {force:true, recursive:true});
    }
  }
  return python;
}

function init(args) {
  if (args.length > 1 || (args.length && args[0] !== '--example'))
    throw Error('Usage: modernize init [--wizard|--example|--defaults]');
  const demo = args.length === 1;
  const config = {
    legacy:{language:'COBOL', source_paths:[demo ? './examples' : './legacy'],
      db_script_paths:demo ? ['./examples/db'] : [], sensitive_data_paths:[], encoding:'utf-8'},
    target:{backend:'NestJS'}, parity:{fixtures:'./tests/fixtures'},
    output:{outputs_dir:'./outputs'}
  };
  const files = demo ? ['examples/ORDER-VALIDATION.cbl','examples/db/VALIDATE_ORDER.sql',
    'tests/fixtures/order_validation.json'] : [];
  for (const name of ['project.config.json', ...new Set(files.map(f => f.split('/')[0]))]) {
    if (fs.existsSync(name)) throw Error('Already exists: ' + name + '. Use a fresh directory.');
  }
  for (const name of files) {
    fs.mkdirSync(path.dirname(name),{recursive:true});
    fs.copyFileSync(path.join(root,name),name,fs.constants.COPYFILE_EXCL);
  }
  fs.writeFileSync('project.config.json', JSON.stringify(config,null,2) + '\n', {flag:'wx'});
  console.log('Created project.config.json. ' + (demo ? '' : 'Edit paths, language and target. ') +
    'Next: modernize run');
}

async function main(argv) {
  const project = workspace.option(argv,'--project');
  const [cmd,...args] = argv;
  if (project) process.chdir(project);
  if (cmd === 'data') {
    const data = require('./data.cjs');
    if (!args.length || args.includes('--help')) return console.log(data.usage);
    return data.run(workspace.discover(args,project),args);
  }
  if (cmd === 'scan') return require('./discovery.cjs').showScan(args);
  if (!cmd && process.stdin.isTTY && process.stdout.isTTY && !fs.existsSync('project.config.json'))
    return require('./onboarding.cjs').wizard();
  if (cmd === 'init' && (args.length === 1 && args[0] === '--wizard' ||
      !args.length && process.stdin.isTTY && process.stdout.isTTY))
    return require('./onboarding.cjs').wizard();
  if (cmd === 'init' && args.length === 1 && args[0] === '--defaults') return init([]);
  if (!cmd || ['help','--help','-h'].includes(cmd)) return console.log(usage);
  if (cmd === '--version') return console.log(pkg.version);
  if (cmd === 'init') return init(args);
  if (cmd === 'dashboard') {
    const help = args.includes('--help') || args.includes('-h');
    const ws = help ? null : workspace.discover(args,project);
    const script = path.join(root,'modernize_dashboard','server.py');
    const python = interpreter();
    const child = spawnSync(python,['-I',script,...args,...(ws ? ['--config',ws.file] : [])],{stdio:'inherit'});
    if (child.error) throw child.error;
    process.exitCode = child.status ?? 130;
    return;
  }
  const scripts = new Map([['run','run_lifecycle'],['resume','run_lifecycle'],['verify','run_lifecycle'],
    ['audit','application'],['parity','parity_runner'],['validate','coverage_gate'],
    ['review','business_review'],['governance','governance']]);
  const setup = cmd === 'setup' || cmd === 'doctor';
  if (!setup && !scripts.has(cmd) && !['workspace','history','config','status'].includes(cmd))
    throw Error('Unknown command. Try modernize --help');
  if (setup && args.length && !(cmd === 'setup' && args.length === 1 && args[0] === '--browser'))
    throw Error('Usage: modernize doctor | setup [--browser]');
  const help = args.includes('--help') || args.includes('-h');
  const noWorkspace = setup || cmd === 'governance' || (scripts.has(cmd) && help);
  const ws = noWorkspace ? null : workspace.discover(args,project,
    cmd === 'config' && args[0] === 'set' && args[1] === 'output.outputs_dir');
  if (cmd === 'workspace') return console.log(JSON.stringify({...ws.identity,outputs:ws.outputs},null,2));
  if (cmd === 'config') return workspace.configCommand(ws,args);
  if (cmd === 'history') return workspace.history(ws,args);
  if (cmd === 'status') {
    const file = path.join(ws.outputs,'reports','release.json');
    if (!fs.existsSync(file)) throw Error('No release report. Start with modernize run.');
    const report = JSON.parse(fs.readFileSync(file,'utf8'));
    return console.log(report.decision, file, report.config_sha256 === ws.hash ? '' : '(previous config)');
  }
  if (cmd === 'verify' && !/^[a-f0-9]{32}$/.test(args[0])) throw Error('Usage: modernize verify RUN_ID');
  if (cmd === 'resume') args.unshift('--resume');
  if (cmd === 'verify') args.unshift('--verify-run');
  if (cmd === 'review' && ws && !args.includes('--config')) args.unshift('--config',ws.file);
  else if (ws && cmd !== 'review') args.push('--config',ws.file);
  const python = interpreter();
  const env = {...process.env, PYTHONUTF8:'1', PYTHONDONTWRITEBYTECODE:'1', PYTHONNOUSERSITE:'1'};
  delete env.PYTHONPATH;
  delete env.PYTHONHOME;
  if (setup) {
    console.log('Node', process.version);
    for (const [dep,version] of Object.entries(pkg.dependencies)) {
      const actual = require(dep + '/package.json').version;
      if (actual !== version) throw Error('Unexpected version of ' + dep + '. Reinstall the CLI.');
      console.log(dep,actual);
    }
    console.log(pkg.python ? 'Bundled Python' : 'System Python', python);
  }
  if (setup && args.includes('--browser')) {
    console.log('Installing Chromium in the Playwright browser cache...');
    const cli = path.join(path.dirname(require.resolve('playwright-core/package.json')),'cli.js');
    execFileSync(process.execPath,[cli,'install','chromium'],{env,stdio:'inherit'});
  }
  if (setup) {
    const browser = require('playwright-core').chromium.executablePath();
    console.log(fs.existsSync(browser) ? 'Chromium: ' + browser :
      'Optional browser: use installed Chrome or modernize setup --browser');
  }
  const params = setup ? ['-c','import sys,sqlite3,ssl;print(sys.version)'] :
    [path.join(root,'scripts',scripts.get(cmd) + '.py'), ...args];
  const execute = () => spawnSync(python, params, {env,stdio:'inherit'});
  const result = ws && cmd !== 'verify' && !args.includes('--verify-run')
    ? workspace.exclusive(ws,execute) : execute();
  if (result.error) throw result.error;
  process.exitCode = result.status ?? 130;
}

main(process.argv.slice(2)).catch(err => {
  console.error('modernize:', err.message);
  process.exitCode = 1;
});
