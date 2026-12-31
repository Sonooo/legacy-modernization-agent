const test = require('node:test');
const assert = require('node:assert/strict');
const {connect,relational,mongo} = require('../core/database.cjs');
const {assess,options,run} = require('../bin/data.cjs');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');

function config(profile={}) {
  return {data:{sources:{default:{engine:'postgres',env:'P10_UNIT_TEST_URL',...profile}}}};
}

test('profile validation rejects inline credentials, invalid scopes, limits and targets', () => {
  assert.equal(options(config(),['profile']).schema,'public');
  for (const profile of [{engine:'mysql'},{engine:'mongodb'},{engine:'oracle'},
    {password:'secret'},{env:'bad-name'},{sample:0},{sample:1001}])
    assert.throws(()=>options(config(profile),['profile']));
  for (const args of [['assess'],['assess','--target','mysql'],['profile','--sample','2.5'],
    ['check','--source','__proto__'],['migrate']]) assert.throws(()=>options(config(),args));
});

test('Oracle discovery uses binds, preserves composite key order and avoids LOB sampling',async () => {
  const calls = [];
  let closed = false;
  const driver = {async getConnection() {
    return {async execute(sql,binds) {
      calls.push([sql,binds]);
      let rows = [];
      if (sql.includes('all_tables')) rows = [['ORDER"S','TABLE'],['TOTALS','VIEW']];
      if (sql.includes('all_tab_columns')) rows = [['ORDER"S','A','NUMBER','N',38,2],
        ['ORDER"S','B','DATE','N'],['ORDER"S','NOTE','CLOB','Y']];
      if (sql.includes('all_constraints')) rows = [['ORDER"S','PK','P','A'],['ORDER"S','PK','P','B']];
      if (sql.includes('all_objects')) rows = [[null,'CALC','FUNCTION']];
      if (sql.includes('ROWNUM')) rows = [['10000000000000000001',new Date(0)],['1',new Date(1)]];
      return {rows};
    },async close(){closed = true;}};
  }};
  const result = await connect({engine:'oracle',schema:'SHOP',limit:1,action:'assess'},
    JSON.stringify({user:'test',password:'hidden',connectString:'localhost'}),driver);
  assert.ok(closed);
  assert.equal(calls[0][0],'SET TRANSACTION READ ONLY');
  assert.deepEqual(calls[2][1],['SHOP','SHOP']);
  assert.match(calls.at(-1)[0],/SELECT "A","B" FROM "SHOP"\."ORDER""S" WHERE ROWNUM <= :1/);
  assert.deepEqual(calls.at(-1)[1],[2]);
  const table = result.objects[0];
  assert.deepEqual(table.keys[0].columns,['A','B']);
  assert.equal(table.truncated,true);
  assert.deepEqual(table.skipped,['NOTE']);
  assert.doesNotMatch(JSON.stringify(result),/10000000000000000001|hidden/);
  const report = assess(result,'mongodb');
  assert.equal(report.status,'REVIEW');
  assert.match(JSON.stringify(report),/Decimal128/);
  assert.match(JSON.stringify(report),/time of day/);
});

test('PostgreSQL reads metadata only during inspection and blocks keyless tables',async () => {
  const result = await relational(async (sql,params)=>{
    assert.match(sql,/^SELECT /);
    assert.doesNotMatch(sql,/ LIMIT /);
    if (params.length) assert.deepEqual(params,['demo']);
    if (sql.includes('information_schema.tables')) return [['orders','BASE TABLE']];
    if (sql.includes('pg_indexes')) return [['orders','status_idx']];
    return [];
  },{engine:'postgres',schema:'demo',action:'inspect'});
  assert.deepEqual(result.objects[0].indexes,['status_idx']);
  assert.equal(assess(result,'mongodb').status,'BLOCK');
  assert.equal(assess({logic:[],objects:[]},'postgres').status,'BLOCK');
});

test('PostgreSQL profiles preserve zeroes and distinguish blank, null and duplicate values',async () => {
  const result = await relational(async sql=>{
    if (sql.includes('information_schema.tables')) return [['orders','BASE TABLE']];
    if (sql.includes('information_schema.columns')) return [['orders','label','text','YES']];
    if (sql.includes('pg_constraint')) return [['orders','pk','p','label']];
    if (sql.includes('LIMIT')) return [['0'],['0'],[' '],[null]];
    return [];
  },{engine:'postgres',schema:'public',action:'profile',limit:4});
  assert.deepEqual(result.objects[0].columns[0].profile,{blank:1,nulls:1,missing:0,maxLength:1,distinct:2});
  assert.equal(assess(result,'oracle').status,'REVIEW');
});

test('MongoDB infers bounded types and missing fields without persisting values',async () => {
  const db = {
    command:async cmd => assert.deepEqual(cmd,{ping:1}),
    listCollections:()=>({toArray:async()=>[{name:'orders',type:'collection'},{name:'system.skip'}]}),
    collection:()=>({
      listIndexes:()=>({toArray:async()=>[{name:'_id_',key:{_id:1}}]}),
      find:()=>({limit(n){
        assert.equal(n,4);
        return {toArray:async()=>[{qty:1,customer:{name:'secret'}},{qty:'two',customer:null},{qty:null},{hidden:1}]};
      }})
    })
  };
  const report = await mongo(db,{action:'profile',limit:3});
  assert.equal(report.objects.length,1);
  const [qty,customer] = report.objects[0].columns;
  assert.deepEqual(qty.types,['number','string']);
  assert.equal(customer.profile.missing,1);
  assert.equal(customer.profile.nulls,1);
  assert.doesNotMatch(JSON.stringify(report),/secret|hidden/);
  assert.equal(assess(report,'postgres').status,'REVIEW');
});

test('driver failures close all connections and suppress raw error details',async t=>{
  let closed=0;
  const fail = async()=>{throw Error('sensitive-canary');};
  const close = async()=>{closed++;};
  await assert.rejects(connect({engine:'postgres'},'postgres://localhost/demo',{Client:class {
    connect = async()=>{}; query = fail; end = close;
  }}));
  await assert.rejects(connect({engine:'mongodb'},'mongodb://localhost/demo',{MongoClient:class {
    db(){return {command:fail};} close=close;
  }}));
  await assert.rejects(connect({engine:'oracle'},'{"user":"u","password":"p","connectString":"s"}',
    {getConnection:async()=>({execute:fail,close})}));
  assert.equal(closed,3);
  process.env.P10_UNIT_TEST_URL = 'test';
  t.after(()=>delete process.env.P10_UNIT_TEST_URL);
  await assert.rejects(run({config:config()},['check'],fail),/^Error: Database operation failed\. Check connectivity, credentials, scope and read permissions\.$/);
});

test('assessment saves independent workspace reports with bounded summaries',async t=>{
  const root = fs.mkdtempSync(path.join(os.tmpdir(),'data-test-'));
  t.after(()=>fs.rmSync(root,{recursive:true,force:true}));
  const file = path.join(root,'profile.json');
  fs.writeFileSync(file,JSON.stringify({...config(),output:{outputs_dir:path.join(root,'reports')}}));
  const ws = require('../bin/workspace.cjs').discover(['--config',file],true);
  process.env.P10_UNIT_TEST_URL = 'secret';
  t.after(()=>delete process.env.P10_UNIT_TEST_URL);
  const adapter = async()=>({objects:[{name:'x',type:'TABLE',columns:[],keys:[{kind:'primary'}],sampled:1}],logic:[]});
  for (let i=0;i<2;i++) await run(ws,['assess','--target','mongodb'],adapter);
  const dir = path.join(root,'reports','data');
  assert.equal(fs.readdirSync(dir).length,2);
  const data = fs.readFileSync(path.join(dir,fs.readdirSync(dir)[0]),'utf8');
  assert.doesNotMatch(data,/secret/);
  assert.equal(JSON.parse(data).readiness.status,'READY_FOR_PLANNING');
});
