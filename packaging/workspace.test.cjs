const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawnSync} = require('node:child_process');
const {discover,exclusive} = require('../bin/workspace.cjs');

function setup(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(),'workspace test '));
  t.after(() => fs.rmSync(root,{recursive:true,force:true,maxRetries:3}));
  function create(name,output='out') {
    const dir = path.join(root,name);
    fs.mkdirSync(path.join(dir,'legacy'),{recursive:true});
    const file = path.join(dir,'project.config.json');
    const config = {legacy:{language:'COBOL',source_paths:['legacy']},
      target:{backend:'NestJS'},output:{outputs_dir:output},
      parity:{headers:{Authorization:'sensitive-canary'}}};
    fs.writeFileSync(file,JSON.stringify(config));
    return dir;
  }
  function cli(cwd,status,...args) {
    const result = spawnSync(process.execPath,[path.resolve(__dirname,'../bin/modernize.cjs'),...args],
      {cwd,encoding:'utf8',timeout:15000});
    assert.equal(result.status,status,result.stdout + result.stderr);
    return result.stdout + result.stderr;
  }
  return {root,create,cli};
}

test('nearest workspace wins and explicit roots do not fall back to ancestors',t => {
  const {root,create,cli} = setup(t);
  const dir = create('outer');
  const nested = create('outer/inner');
  assert.equal(JSON.parse(cli(path.join(nested,'legacy'),0,'workspace')).project,fs.realpathSync(nested));
  assert.equal(JSON.parse(cli(root,0,'--project','outer','workspace')).project,fs.realpathSync(dir));
  cli(dir,1,'workspace','--project','legacy');
  fs.mkdirSync(path.join(dir,'legacy','.git'));
  cli(path.join(dir,'legacy'),1,'workspace');
});

test('configuration writes validate, redact and preserve unrelated settings', t => {
  const {create,cli} = setup(t);
  const dir = create('demo');
  const file = path.join(dir,'project.config.json');
  const initial = fs.readFileSync(file,'utf8');
  cli(dir,0,'config','check');
  assert.doesNotMatch(cli(dir,0,'config','show'),/sensitive-canary/);
  for (const [key,value] of [['target.backend','unknown'],['__proto__.x','bad'],
    ['legacy.source_paths','[]'],['output.outputs_dir','legacy'],['parity.fixtures','out/tests']])
    cli(dir,1,'config','set',key,value);
  assert.equal(fs.readFileSync(file,'utf8'),initial);
  cli(dir,0,'config','set','target.backend','FastAPI');
  const config = JSON.parse(fs.readFileSync(file));
  assert.equal(config.target.backend,'FastAPI');
  assert.equal(config.parity.headers.Authorization,'sensitive-canary');
  assert.ok(!fs.existsSync(path.join(dir,'out')));
});

test('shared outputs reject foreign profiles, nested writers and concurrent edits', t => {
  const {root,create,cli} = setup(t);
  const a = create('one','../shared');
  const b = create('two','../shared');
  const cwd = process.cwd();
  try {
    process.chdir(a);
    const ws = discover([],true);
    assert.throws(() => exclusive(ws,() => {
      assert.throws(() => exclusive(ws,()=>{}),/busy/);
      assert.match(cli(a,1,'config','set','target.backend','FastAPI'),/busy/);
      throw Error('test abort');
    }),/test abort/);
    assert.ok(!fs.existsSync(ws.configLock));
    assert.ok(!fs.existsSync(path.join(root,'shared','.modernize.lock')));
    assert.match(cli(b,1,'history'),/another workspace/);
    cli(b,0,'config','set','output.outputs_dir','isolated');
    assert.deepEqual(JSON.parse(cli(b,0,'history','--json')),[]);
    cli(b,1,'config','set','output.outputs_dir','../shared');
  } finally { process.chdir(cwd); }
});

test('history isolates archived runs and tolerates an unreadable manifest', t => {
  const {create,cli} = setup(t);
  const dir = create('demo');
  for (const id of ['a'.repeat(32),'b'.repeat(32),'junk']) {
    const folder = path.join(dir,'out','runs',id);
    fs.mkdirSync(folder,{recursive:true});
    fs.writeFileSync(path.join(folder,'manifest.json'),id.startsWith('a') ? JSON.stringify({
      run_id:id,status:'BLOCK',started_at:'2026-01-01',stages:{build:{status:'failed',errors:['private']}}
    }) : '{');
  }
  const rows = JSON.parse(cli(dir,0,'history','--json'));
  assert.equal(rows.length,2);
  assert.equal(rows[0].stages.build,'failed');
  assert.equal(rows[1].status,'UNREADABLE');
  assert.doesNotMatch(cli(dir,0,'history',rows[0].id),/private/);
  cli(dir,1,'history','../other');
  cli(dir,1,'history','c'.repeat(32));
});

test('configuration rejects symlink aliases of the source tree',t => {
  const {create,cli} = setup(t);
  const dir = create('demo','alias');
  fs.symlinkSync(path.join(dir,'legacy'),path.join(dir,'alias'),'junction');
  assert.match(cli(dir,1,'config','check'),/outside sources/);
});

test('moving outputs preserves exclusions for archived and new runs under source', t => {
  const {create,cli} = setup(t);
  const dir = create('root-source');
  const file = path.join(dir,'project.config.json');
  const settings = JSON.parse(fs.readFileSync(file));
  settings.legacy = {language:'COBOL',source_paths:['.'],sensitive_data_paths:['out']};
  fs.writeFileSync(file,JSON.stringify(settings));
  cli(dir,0,'config','set','output.outputs_dir','next-output');
  cli(dir,0,'config','check');
  const updated = JSON.parse(fs.readFileSync(file));
  assert.deepEqual(updated.legacy.sensitive_data_paths,['out','next-output']);
});
