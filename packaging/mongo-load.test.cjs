const test = require('node:test');
const assert = require('node:assert/strict');
const {MongoClient,Long} = require('mongodb');
const {MongoMemoryReplSet} = require('mongodb-memory-server-core');
const {randomUUID} = require('node:crypto');
const {plan,render} = require('../core/migration.cjs');
const {spool} = require('../core/documents.cjs');
const {mongoStage} = require('../core/mongo-stage.cjs');
const {openPostgres} = require('../core/postgres-source.cjs');

const column = name=>({name,type:'bigint',nullable:false});
const pk = {kind:'primary',columns:['ID']};
const report = {engine:'postgres',schema:'public',logic:[],objects:[
  {name:'ORDERS',type:'BASE TABLE',keys:[pk],columns:[{name:'LABEL',type:'text'},column('ID')]},
  {name:'LINES',type:'BASE TABLE',keys:[{kind:'primary',columns:['ORDER_ID','ITEM']},
    {kind:'foreign',name:'fk',columns:['ORDER_ID'],referenceSchema:'public',reference:'ORDERS',referenceColumns:['ID']}],
    columns:[column('ORDER_ID'),column('ITEM'),{name:'TOTAL',type:'numeric',precision:24,scale:2}]}
]};
const edits = {LINES:{embed:{foreignKey:'fk',as:'items',maxItems:3}}};
const draft = plan(report,'mongodb',edits);
function source() {
  return {ORDERS:[1,2,3].map(n=>({ID:String(n),LABEL:'order '+n})),
    LINES:[1,2].map(n=>({ORDER_ID:'1',ITEM:String(n),TOTAL:'912345678912345678.01'})),
    async *batches(t,scn,skip,size) {
      const rows=this[t.source];
      for (let i=skip;i<rows.length;i+=size) yield rows.slice(i,i+size);
    }};
}
const run = ()=>({id:randomUUID().replaceAll('-',''),binding:'b'.repeat(64),scn:'123',size:2});

test('embedded validators, composite document IDs, exact numeric types and empty arrays',async()=>{
  const specs=render(draft);
  assert.equal(specs.length,1);
  assert.equal(specs[0].validator.$jsonSchema.properties.items.maxItems,3);
  const docs = await spool(source(),draft,run());
  try {
    const [first,second]=[...docs.batches('orders')][0];
    assert.equal(first.items.length,2);
    assert.equal(first.items[1]._id.item.toString(),'2');
    assert.equal(first.items[0].total.toString(),'912345678912345678.01');
    assert.deepEqual(second.items,[]);
  } finally {docs.close();}
});

test('unsafe embedding, orphans and unbounded arrays fail closed',async()=>{
  for (const embed of [{as:'label',foreignKey:'fk',maxItems:2},{as:'x',foreignKey:'bad',maxItems:1},
    {as:'x',foreignKey:'fk',maxItems:0}]) assert.equal(plan(report,'mongodb',{LINES:{embed}}).status,'BLOCK');
  const recursive = structuredClone(report);
  recursive.objects[0].keys.push({kind:'foreign',name:'self',columns:['ID'],referenceSchema:'public',
    reference:'ORDERS',referenceColumns:['ID']});
  assert.equal(plan(recursive,'mongodb',{ORDERS:{embed:{as:'nested',foreignKey:'self',maxItems:1}}}).status,'BLOCK');
  const orphan=source();
  orphan.LINES[0].ORDER_ID='8';
  await assert.rejects(spool(orphan,draft,run()),/Orphaned/);
  const dated = structuredClone(report);
  dated.objects[0].columns.push({name:'STARTED',type:'DATE'});
  const utcPlan = plan(dated,'mongodb',{ORDERS:{fields:{STARTED:{convert:'utc'}}}});
  const converted = require('../core/documents.cjs').document(utcPlan,utcPlan.tables[0],
    {ID:'1',STARTED:'2025-01-01T12:30:00'});
  assert.equal(converted.started.toISOString(),'2025-01-01T12:30:00.000Z');
  const many=source();
  many.LINES.push(...many.LINES);
  const docs=await spool(many,draft,run());
  try {assert.throws(()=>[...docs.batches('orders')],/limit/);} finally {docs.close();}
});

test('PostgreSQL reader pins a read-only transaction and orders bounded cursor reads',async()=>{
  const calls=[];
  let fetched=false;
  class Client {
    async connect(){}
    async end(){}
    async query(q) {
      const sql=q.text || q;
      calls.push(sql);
      if (sql.includes('current_database')) return {rows:[['test','me','123']]};
      if (sql.startsWith('FETCH') && !fetched) { fetched=true;return {rows:[['text','3']]}; }
      return {rows:[]};
    }
  }
  const reader=await openPostgres('postgres://localhost/test',{schema:'public',objects:[]},{Client});
  for await (const rows of reader.batches(draft.tables[0],'123',0,2)) assert.equal(rows[0].ID,'3');
  assert.match(calls[0],/REPEATABLE READ READ ONLY/);
  assert.match(calls.join('\n'),/ORDER BY "ID"/);
  assert.ok(calls.includes('CLOSE source_rows'));
  await reader.close();
});

test('MongoDB replica set commits checkpoints, rejects drift and reconciles nested documents', {timeout:180000}, async t=>{
  const server=await MongoMemoryReplSet.create({binary:{version:'7.0.14'},replSet:{count:1,ip:'127.0.0.1'}});

  const client=new MongoClient(server.getUri());
  await client.connect();
  t.after(async()=>{await client.close();await server.stop();});
  const db=client.db('demo');
  const job=run();
  const prefix='modernize_'+job.id+'_';
  const load=(action,rows=source(),progress)=>mongoStage(client,'demo',rows,draft,job,action,progress);
  await assert.rejects(load('migrate',source(),event=>{
    if(event.batches===1) throw Error('interrupted');
  }),/interrupted/);
  const orders=db.collection(prefix+'orders');
  assert.equal(await orders.countDocuments(),2);
  const drift=source();
  drift.LINES[0].TOTAL='1.02';
  await assert.rejects(load('resume',drift),/snapshot changed/);
  const result=await load('resume');
  assert.equal(result.status,'VERIFIED');
  assert.equal(result.batches,2);
  assert.equal(result.reconciled[0].matched,3);
  assert.equal(result.sourceRows.lines,2);
  await load('verify');
  await orders.updateOne({_id:Long.ONE},{$set:{'items.0.item':Long.fromNumber(77)}});
  await assert.rejects(load('verify'),/Document mismatch/);
  await db.createCollection(prefix+'manual');
  await assert.rejects(load('rollback'),/ownership/);
  await db.collection(prefix+'manual').drop();
  await db.createCollection('unrelated');
  await load('rollback');
  assert.equal((await db.listCollections({name:'unrelated'}).toArray()).length,1);
  const refs=plan(report,'mongodb');
  const refRun=run();
  const loaded=await mongoStage(client,'demo',source(),refs,refRun,'migrate');
  assert.equal(loaded.reconciled.length,2);
  const invalid=source();
  invalid.ORDERS[2].ID='1';
  const failed=run();
  await assert.rejects(mongoStage(client,'demo',invalid,plan({...report,objects:[report.objects[0]]},'mongodb'),failed,'migrate'),/duplicate key/);
  const checkpoint=await db.collection('modernize_'+failed.id+'__modernize_checkpoint').findOne({});
  assert.equal(checkpoint.counts.orders,2);
  assert.equal(loaded.counts.lines,2);
});
