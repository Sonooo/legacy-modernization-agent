const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawnSync} = require('node:child_process');

function project(t) {
  const cwd = fs.mkdtempSync(path.join(os.tmpdir(),'guided setup '));
  t.after(() => fs.rmSync(cwd,{recursive:true,force:true,maxRetries:3}));
  const file = path.join(cwd,'project.config.json');
  function write(name, content='') {
    const target = path.join(cwd,name);
    fs.mkdirSync(path.dirname(target),{recursive:true});
    fs.writeFileSync(target,content);
  }
  function cli(args,answers=[],status=0) {
    const res = spawnSync(process.execPath,[path.resolve('bin/modernize.cjs'),...args],
      {cwd,input:answers.join('\n')+'\n',encoding:'utf8',timeout:10000});
    assert.equal(res.status,status,res.stdout + res.stderr);
    return res.stdout + res.stderr;
  }
  return {write,cli,file,config:() => JSON.parse(fs.readFileSync(file)),
    wizard:(answers,status) => cli(['init','--wizard'],answers,status)};
}

test('monorepo detection ignores dependencies, hidden files and build outputs', t => {
  const {write,cli,file} = project(t);
  write('client/package.json','{"dependencies":{"react":"1"}}');
  write('api/package.json','{"dependencies":{"express":"1","mongoose":"1"}}');
  write('client/App.tsx');
  write('api/server.js','throw Error("do not load")');
  for (const folder of ['node_modules','outputs','dist','.git','modernized']) write(folder+'/ignored.java');
  write('.env','secret');
  const data = JSON.parse(cli(['scan','--json']));
  assert.equal(data.language,'MERN');
  assert.deepEqual(data.languages,{JavaScript:1,TypeScript:1});
  assert.deepEqual(data.databases,['MongoDB']);
  assert.deepEqual(data.frameworks,['Express','React']);
  assert.equal(data.files,4);
  assert.ok(!fs.existsSync(file));
});

test('malformed manifests, detection-only languages and missing folders', t => {
  const {write,cli} = project(t);
  write('src/package.json','{');
  write('src/main.py');
  const data = JSON.parse(cli(['scan','src','--json']));
  assert.deepEqual(data.unsupported,['Python']);
  assert.equal(data.language,null);
  assert.equal(data.warnings.length,1);
  cli(['scan','missing'],[],1);
});

test('service wizard retries, preserves existing files and accepts explicit corrections', t => {
  const {write,wizard,config} = project(t);
  write('legacy/main.cbl');
  write('legacy/.env','never-read');
  const log = wizard(['missing','','invalid','','2','legacy','','outputs','','yes']);
  assert.match(log,/Choose one/);
  assert.doesNotMatch(log,/never-read/);
  assert.equal(config().target.backend,'FastAPI');
  assert.equal(config().legacy.language,'COBOL');
  assert.equal(config().output.outputs_dir,'outputs');
  assert.equal(config().parity.fixtures,'tests/fixtures');
  assert.ok(config().legacy.sensitive_data_paths.includes(path.join('legacy','.env')));
  wizard([],1);
  assert.equal(config().target.backend,'FastAPI');
});

test('generate validates fields and protects existing application files', t => {
  const {write,wizard,config} = project(t);
  write('legacy/model.js');
  write('modernized/manual.ts');
  wizard(['','','','','fresh','bad','Product','id:String','name:String,stock:Number','','','y']);
  assert.equal(config().output.modernized_dir,'fresh');
  assert.equal(config().target.database,'MongoDB');
  assert.deepEqual(config().application.resources[0].fields,{name:'String',stock:'Number'});
});

test('adoption requires separate valid frontend and backend roots', t => {
  const {write,wizard,config} = project(t);
  write('legacy/model.ts');
  write('app/backend/package.json','{}');
  write('app/frontend/package.json','{}');
  wizard(['','MERN','adopt','legacy','missing','app','app','','','y']);
  assert.equal(config().legacy.language,'MERN');
  assert.equal(config().application.mode,'adopt');
  assert.equal(config().output.modernized_dir,'app');
  assert.equal(config().output.outputs_dir,'outputs');
});

test('decline, EOF and explicit cancellation never save', t => {
  const {write,wizard,file} = project(t);
  write('legacy/main.cbl');
  for (const answers of [[':quit'],[''],['','','','','','n']]) {
    assert.match(wizard(answers),/cancelled/);
    assert.ok(!fs.existsSync(file));
  }
});

test('root scan excludes workspace artifacts from future inventory', t => {
  const {write,wizard,config} = project(t);
  write('report.sql');
  wizard(['','','','','','yes']);
  assert.equal(config().legacy.language,'SQL');
  assert.deepEqual(config().legacy.sensitive_data_paths,['outputs','tests/fixtures','project.config.json']);
});

test('noninteractive initialization still writes starter configuration', t => {
  const {cli,config} = project(t);
  cli(['init']);
  assert.deepEqual(config().legacy.source_paths,['./legacy']);
});
