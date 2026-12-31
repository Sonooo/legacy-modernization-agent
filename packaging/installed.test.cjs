const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawnSync, execFileSync} = require('node:child_process');
const pkg = require('../package.json');

test('offline install, isolated interpreter and real lifecycle', t => {
  const name = [pkg.name, process.platform, process.arch, pkg.version].join('-');
  const archive = path.resolve('dist', name + '.tgz');
  const work = fs.mkdtempSync(path.join(os.tmpdir(),'modernize cli '));
  t.after(() => fs.rmSync(work,{recursive:true,force:true,maxRetries:4}));
  assert.ok(fs.existsSync(archive), 'Run npm run pack:cli first');
  execFileSync(process.execPath,[process.env.npm_execpath,'install','--offline','--ignore-scripts',
    '--no-audit','--no-fund','--prefix',work,archive],{cwd:work,stdio:'inherit'});
  const win = process.platform === 'win32';
  const env = {...process.env, HOME:work, USERPROFILE:work};
  for (const key of Object.keys(env)) if (/^path$/i.test(key)) delete env[key];
  const tools = path.join(work,'tools');
  fs.mkdirSync(tools);
  const tar = win ? path.join(process.env.SystemRoot,'System32','tar.exe') : '/usr/bin/tar';
  if (!win) {
    fs.symlinkSync(tar,path.join(tools,'tar'));
    const gzip = ['/usr/bin/gzip','/bin/gzip'].find(p => fs.existsSync(p));
    if (gzip) fs.symlinkSync(gzip,path.join(tools,'gzip'));
    fs.symlinkSync(process.execPath,path.join(tools,'node'));
  }
  env.PATH = [path.join(work,'node_modules','.bin'),win ? path.dirname(process.execPath) : tools,
    win ? path.dirname(tar) : tools].join(path.delimiter);
  assert.equal(spawnSync('python',['-V'],{env,cwd:work}).error?.code,'ENOENT');
  let cwd = work;
  let input = '';
  function cli(status,...args) {
    const res = spawnSync(win ? process.env.ComSpec : 'modernize',
      win ? ['/d','/c','modernize',...args] : args,{cwd,env,input,encoding:'utf8',timeout:90000});
    const log = res.stdout + res.stderr;
    assert.equal(res.status,status,log);
    return log;
  }
  const installed = path.join(work,'node_modules',name.slice(0,-pkg.version.length-1));
  for (const module of ['documents','mongo-stage','postgres-source'])
    assert.ok(fs.existsSync(path.join(installed,'core',module+'.cjs')));
  const runtime = path.join(installed,'runtime.tar.gz');
  const size = fs.statSync(runtime).size;
  fs.appendFileSync(runtime,'corruption');
  assert.match(cli(1,'doctor'),/failed integrity check/);
  fs.truncateSync(runtime,size);
  assert.match(cli(0,'setup'),/Bundled Python/);
  cli(1,'setup','--unknown');
  assert.match(cli(0,'doctor'),/3\.13\.18/);
  assert.match(cli(0,'--help'),/resume/);
  assert.match(cli(0,'data','--help'),/assess/);
  const db = path.join(work,'database.json');
  fs.writeFileSync(db,JSON.stringify({data:{sources:{default:{engine:'postgres',env:'P10_TEST_URL'}}}}));
  env.P10_TEST_URL = 'postgres://sample:secret-canary@127.0.0.1:1/demo';
  const failure = cli(1,'data','check','--config','database.json');
  assert.match(failure,/Database operation failed/);
  assert.doesNotMatch(failure,/secret-canary/);
  const reportId = require('node:crypto').randomUUID();
  fs.mkdirSync(path.join(work,'outputs','data'),{recursive:true});
  const snapshot = {id:reportId,source:'synthetic',engine:'postgres',action:'inspect',
    config_sha256:require('node:crypto').createHash('sha256').update(fs.readFileSync(db)).digest('hex'),
    objects:[{name:'ORDERS',type:'BASE TABLE',columns:[{name:'ID',type:'integer'}],
      keys:[{kind:'primary',columns:['ID']}]}]};
  fs.writeFileSync(path.join(work,'outputs','data',reportId+'.json'),JSON.stringify(snapshot));
  const draft = JSON.parse(cli(0,'data','plan','--report',reportId,'--target','mongodb','--json','--config','database.json'));
  assert.equal(draft.artifact.file,'collections.json');
  const unapproved = cli(1,'data','migrate','--plan',draft.id,'--destination','default','--config','database.json');
  assert.match(unapproved,/authorization required/);
  const wrong = cli(1,'data','migrate','--plan',draft.id,'--destination','default','--confirm',draft.id,
    '--by','SyntheticTest','--config','database.json');
  assert.match(wrong,/Oracle-to-PostgreSQL/);
  fs.writeFileSync(path.join(work,'row.json'),'{"ID":42}');
  const converted = JSON.parse(cli(0,'data','preview','--plan',draft.id,'--table','ORDERS','--row','row.json','--config','database.json'));
  assert.deepEqual(converted,{_id:{$numberLong:'42'}});
  assert.match(cli(0,'dashboard','--help'),/--no-open/);
  for (const asset of ['index.html','style.css','app.js'])
    assert.ok(fs.existsSync(path.join(installed,'modernize_dashboard',asset)));
  cli(1,'bogus');
  cli(1,'verify');
  cwd = path.join(work,'wizard workspace');
  fs.mkdirSync(path.join(cwd,'legacy'),{recursive:true});
  fs.copyFileSync(path.join(installed,'examples','ORDER-VALIDATION.cbl'),path.join(cwd,'legacy','order.cbl'));
  assert.equal(JSON.parse(cli(0,'scan','--json')).language,'COBOL');
  input = ['','','2','','','y',''].join('\n');
  assert.match(cli(0,'init','--wizard'),/Saved project/);
  input = '';
  cli(0,'config','check');
  cwd = path.join(cwd,'legacy');
  cli(2,'run');
  const first = JSON.parse(cli(0,'history','--json'));
  assert.equal(first[0].status,'PAUSED');
  assert.equal(first[0].current_config,true);
  cli(0,'config','set','target.backend','NestJS');
  assert.equal(JSON.parse(cli(0,'history','--json'))[0].current_config,false);
  assert.match(cli(0,'status'),/PAUSED/);
  for (const backend of ['NestJS','FastAPI']) {
    cwd = path.join(work,backend + ' workspace');
    fs.mkdirSync(cwd);
    cli(0,'init','--example');
    cli(1,'init','--example');
    const read = file => JSON.parse(fs.readFileSync(path.join(cwd,file)));
    const write = (file,data) => fs.writeFileSync(path.join(cwd,file),JSON.stringify(data));
    const config = read('project.config.json');
    config.target.backend = backend;
    write('project.config.json',config);
    cli(2,'run');
    assert.match(cli(0,'status'),/PAUSED/);
    const rules = read('outputs/rules/rules.json');
    assert.equal(rules.rules.length,14);
    for (const rule of rules.rules) rule.coverage_status = 'migrated';
    write('outputs/rules/rules.json',rules);
    cli(0,'run','--approve','--by','SyntheticTest');
    assert.match(cli(0,'status'),/RELEASE/);
    cli(0,'resume');
    const report = read('outputs/reports/release.json');
    assert.equal(report.parity.matching,3);
    const runs = JSON.parse(cli(0,'history','--json'));
    assert.equal(runs.length,3);
    assert.ok(runs.every(run => run.id !== first[0].id));
    assert.equal(runs[0].id, report.run_id);
    assert.equal(runs[0].resumed_from, runs[1].id);
    cli(0,'verify',report.run_id);
    cli(0,'validate');
    fs.appendFileSync(path.join(cwd,'outputs','runs',report.run_id,'reports','release.md'),'tampered');
    cli(1,'verify',report.run_id);
    cli(1,'verify','0'.repeat(32));
  }
});
