const test = require('node:test');
const assert = require('node:assert/strict');
const {PGlite} = require('@electric-sql/pglite');
const {randomUUID} = require('node:crypto');
const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');
const {stage} = require('../core/staging.cjs');
const {openOracle,extraction} = require('../core/oracle-load.cjs');
const {plan} = require('../core/migration.cjs');
const {execute,parameters} = require('../bin/load.cjs');
const {run} = require('../bin/data.cjs');
const workspace = require('../bin/workspace.cjs');

const column = name => ({name,type:'NUMBER',precision:22,scale:0,nullable:false});
const key = {kind:'primary',columns:['ID']};
const report = {engine:'oracle',schema:'SHOP',objects:[
  {name:'ORDERS',type:'TABLE',columns:[column('ID'),column('PARENT'),{...column('TOTAL'),scale:2},
    {name:'ACTIVE',type:'CHAR'},{name:'CREATED',type:'DATE'}],keys:[key,
    {name:'fk',kind:'foreign',columns:['PARENT'],reference:'CUSTOMERS',referenceSchema:'SHOP',referenceColumns:['ID']}]},
  {name:'CUSTOMERS',type:'TABLE',columns:[column('ID')],keys:[key]}],logic:[]};
const mapping = {ORDERS:{fields:{ACTIVE:{convert:'boolean'}}}};
const draft = plan(report,'postgres',mapping);
const records = {CUSTOMERS:[{ID:'9007199254740993'}],ORDERS:[1,2,3].map(n=>({
  ID:String(n),PARENT:'9007199254740993',TOTAL:'10000000000000001.25',ACTIVE:'Y',CREATED:'2026-05-12T21:45:33'
}))};

function fixture(data=records) {
  return {identity:'only-source',scn:'123456789012345',close:async()=>{},calls:[],
    async *batches(table,scn,skip,size) {
      this.calls.push({table:table.name,scn,skip});
      const rows = data[table.source];
      for (let i=skip;i<rows.length;i+=size) yield rows.slice(i,i+size);
    }};
}
const newRun = ()=>({id:randomUUID().replaceAll('-',''),binding:'a'.repeat(64),scn:'123',size:2});
let db;
test.before(async()=>{db = new PGlite();await db.waitReady;});
test.after(async()=>db.close());

test('Oracle snapshot, ordered keys, quoting, bounded reads and cursor cleanup',async()=>{
  const table = draft.tables[0];
  assert.match(extraction(table,'A"B'),/FROM "A""B"\."ORDERS" AS OF SCN :scn ORDER BY "ID" OFFSET :skip ROWS/);
  let closed = false;
  const driver = {async getConnection(){return {close:async()=>{},async execute(sql,params,options) {
    if (sql.includes('DBMS_FLASHBACK')) return {rows:[['DB','PDB','321']]};
    if (sql.includes('AS OF SCN')) {
      assert.deepEqual(params,{scn:'321',skip:2});
      assert.equal(options.fetchArraySize,2);
      return {resultSet:{getRows:async()=>[['7']],close:async()=>{closed=true;}}};
    }
    return {rows:[]};
  }}}};
  const source = await openOracle('{"user":"user","password":"test","connectString":"local"}',
    {objects:[],schema:'SHOP'},driver);
  for await (const rows of source.batches(draft.tables[1],source.scn,2,2)) {
    assert.deepEqual(rows,[{ID:'7'}]);break;
  }
  assert.ok(closed);
  await assert.rejects(openOracle('{"user":"u","password":"p","connectString":"s"}',report,driver),/schema changed/);
});

test('failed batch rolls back rows and offsets, resume reconciles and installs constraints',async()=>{
  const run = newRun();
  const schema = 'modernize_'+run.id;
  const changed = structuredClone(records);
  changed.ORDERS[2].ID='1';
  await assert.rejects(stage(db,fixture(changed),draft,run,'migrate'),/duplicate key/);
  const rows = (await db.query('SELECT state FROM '+schema+'._modernize_checkpoint')).rows;
  assert.equal(rows[0].state.counts.orders,2);
  const source = fixture();
  const result = await stage(db,source,draft,run,'resume');
  assert.equal(result.status,'VERIFIED');
  assert.equal(result.batches,3);
  assert.equal(source.calls[1].skip,2);
  assert.ok(source.calls.every(c=>c.scn==='123'));
  assert.equal(result.reconciled[0].matched,3);
  const saved = (await db.query('SELECT total::text,active,created::text FROM '+schema+'.orders LIMIT 1')).rows[0];
  assert.deepEqual(saved,{total:'10000000000000001.25',active:true,created:'2026-05-12 21:45:33'});
  await assert.rejects(db.query('DELETE FROM '+schema+'.customers'),/foreign key/);
  await db.query('UPDATE '+schema+'.orders SET total=0 WHERE id=2');
  await assert.rejects(stage(db,source,draft,run,'verify'),/Value mismatch/);
  await db.query('UPDATE '+schema+'.orders SET total=10000000000000001.25');
  await db.query('INSERT INTO '+schema+'.customers VALUES (3)');
  await assert.rejects(stage(db,source,draft,run,'verify'),/Count mismatch/);
});

test('rollback checks binding, refuses unrelated objects and leaves public tables intact',async()=>{
  const run = newRun();
  const schema = 'modernize_'+run.id;
  await db.query('CREATE TABLE public.orders (manual int)');
  await stage(db,fixture(),draft,run,'migrate');
  await assert.rejects(stage(db,null,draft,{...run,binding:'b'.repeat(64)},'rollback'),/ownership/);
  await db.query('CREATE TABLE '+schema+'.manual (v int)');
  await assert.rejects(stage(db,null,draft,run,'rollback'),/ownership/);
  await db.query('DROP TABLE '+schema+'.manual');
  assert.equal((await stage(db,null,draft,run,'rollback')).status,'ROLLED_BACK');
  await db.query('SELECT manual FROM public.orders');
  await assert.rejects(db.query('SELECT * FROM '+schema+'.orders'),/does not exist/);
});

test('orphans fail FK validation, unsafe conversion and unconfirmed execution fail closed',async()=>{
  const rows = structuredClone(records);
  rows.ORDERS[0].PARENT='2';
  await assert.rejects(stage(db,fixture(rows),draft,newRun(),'migrate'),/foreign key/);
  rows.ORDERS[0].ACTIVE='invalid';
  await assert.rejects(stage(db,fixture(rows),draft,newRun(),'migrate'),/Cannot safely convert/);
  assert.throws(()=>parameters(['rollback','--run',newRun().id]),/authorization/);
  assert.throws(()=>parameters(['migrate','--plan',randomUUID(),'--destination','pg','--batch','0']),/Batch range/);
});

test('workspace migration binds reviewed plan, reports and target. Resume uses durable evidence',async t=>{
  const root = fs.mkdtempSync(path.join(os.tmpdir(),'staging-'));
  t.after(()=>{fs.rmSync(root,{recursive:true,force:true});delete process.env.P12_URL;delete process.env.P12_SRC;});
  const file = path.join(root,'project.json'), map = path.join(root,'mapping.json');
  fs.writeFileSync(map,JSON.stringify(mapping));
  fs.writeFileSync(file,JSON.stringify({output:{outputs_dir:path.join(root,'out')},data:{sources:{
    default:{engine:'oracle',schema:'SHOP',env:'P12_SRC'},pg:{engine:'postgres',env:'P12_URL'}}}}));
  process.env.P12_SRC='test-canary';
  process.env.P12_URL='postgres://demo:private@localhost/staging';
  const ws = workspace.discover(['--config',file],true);
  await run(ws,['plan','--target','postgres','--mapping',map],async()=>report);
  const dir = path.join(ws.outputs,'data');
  const id = fs.readdirSync(path.join(dir,'plans'))[0];
  const drivers = {oracle:async()=>fixture(),postgres:async()=>({
    query:(sql,params)=>db.query(sql,params),connect:async()=>assert.ok(fs.existsSync(ws.configLock)),end:async()=>{}
  })};
  const args = ()=>['migrate','--plan',id,'--destination','pg','--mapping',map,'--confirm',id,'--by','Fixture'];
  const go = args=>execute(ws,args,()=>{},drivers);
  await go(args());
  const out = path.join(dir,'runs',fs.readdirSync(path.join(dir,'runs'))[0]);
  const record = JSON.parse(fs.readFileSync(out));
  assert.equal(record.status,'VERIFIED');
  assert.doesNotMatch(JSON.stringify(record),/private|test-canary|10000000000000001/);
  await go(['verify','--run',record.id]);
  process.env.P12_URL='postgres://localhost/different';
  await assert.rejects(go(['verify','--run',record.id]),/Destination changed/);
  process.env.P12_URL='postgres://localhost/staging';
  fs.appendFileSync(path.join(dir,'plans',id,'schema.sql'),'-- changed');
  await assert.rejects(go(args()),/draft changed/);
  await go(['rollback','--run',record.id,'--confirm',record.id,'--by','Fixture']);
  assert.equal(JSON.parse(fs.readFileSync(out)).status,'ROLLED_BACK');
  assert.ok(!fs.existsSync(ws.configLock));
});
