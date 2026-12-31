const test = require('node:test');
const assert = require('node:assert/strict');
const {plan,render,conversion} = require('../core/migration.cjs');
const {preview} = require('../core/transforms.cjs');
const {relational} = require('../core/database.cjs');
const {run} = require('../bin/data.cjs');
const path = require('node:path');
const fs = require('node:fs');
const os = require('node:os');

function table(name,fields) {
  return {name,type:'TABLE',sampled:3,columns:fields.map(name=>({name,type:'NUMBER',precision:18,scale:0})),
    keys:[{kind:'primary',columns:[fields[0]]}]};
}

function source() {
  const orders = table('ORDERS',['ID','CLIENT_ID','TOTAL','IS_PAID']);
  orders.columns[2].scale = 2;
  orders.columns[3].type = 'CHAR';
  orders.keys.push({name:'fk',kind:'foreign',columns:['CLIENT_ID'],reference:'CLIENT',
    referenceColumns:['ID'],referenceSchema:'SHOP'});
  return {engine:'oracle',schema:'SHOP',objects:[orders,table('CLIENT',['ID'])]};
}

const edits = {CLIENT:{name:'customers'},ORDERS:{fields:{
  CLIENT_ID:{name:'customer_id'},IS_PAID:{convert:'boolean'}
}}};

test('normalized names, approved overrides and dependency-first DDL',()=>{
  const result = plan(source(),'postgres',edits);
  assert.deepEqual(result.loadOrder,['customers','orders']);
  assert.equal(result.relationships[0].cardinality,'many-to-one');
  const sql = render(result);
  assert.match(sql,/"total" NUMERIC\(18,2\)/);
  assert.match(sql,/FOREIGN KEY \("customer_id"\) REFERENCES "customers" \("id"\)/);
  assert.ok(sql.lastIndexOf('CREATE TABLE') < sql.indexOf('ALTER TABLE'));
  assert.doesNotMatch(sql,/DROP|DELETE/);
  assert.equal(conversion({type:'DATE'},'oracle','postgres').type,'TIMESTAMP');
});

test('preview preserves exact decimals, rejects silent rounding and invalid flags',()=>{
  const result = plan(source(),'postgres',edits);
  const row = {ID:'9007199254740993',CLIENT_ID:7,TOTAL:'120.05',IS_PAID:'Y'};
  assert.deepEqual(preview(result,'ORDERS',row),
    {id:row.ID,customer_id:'7',total:'120.05',is_paid:true});
  for (const bad of [{ID:null},{ID:[1]},{ID:9007199254740992},{TOTAL:'1.233'},{IS_PAID:'maybe'},{extra:5}])
    assert.throws(()=>preview(result,'ORDERS',{...row,...bad}));
});

test('MongoDB references use mapped _id, preserve oversized decimals and enforce validators',()=>{
  const input = source();
  input.objects[0].columns[2].precision=38;
  const result = plan(input,'mongodb',edits);
  const [orders] = render(result);
  assert.deepEqual(result.relationships[0].references,['_id']);
  assert.equal(result.relationships[0].strategy,'reference');
  assert.deepEqual(orders.validator.$jsonSchema.required,['_id']);
  const row = preview(result,'ORDERS',{ID:1,TOTAL:'12345678901234567890123456789012345.12'});
  assert.equal(typeof row.total,'string');
  assert.deepEqual(row._id,{$numberDecimal:'1'});
});

test('MongoDB to Oracle allows mixed fields only with an explicit resolution',()=>{
  const input = {engine:'mongodb',objects:[{type:'collection',name:'clientRecords',indexes:[{name:'_id_'}],
    columns:[{name:'_id',types:['ObjectId']},{name:'postCode',types:['number','string']}]}]};
  assert.equal(render(plan(input,'oracle')),null);
  const result = plan(input,'oracle',{clientRecords:{fields:{postCode:{convert:'text'}}}});
  assert.match(render(result),/"client_records"/);
  assert.match(render(result),/"post_code" CLOB/);
});

test('collisions, invalid names, unknown overrides and incomplete relationship evidence fail closed',()=>{
  const input = source();
  assert.throws(()=>plan(input,'postgres',{ORDERS:{fields:{typo:{name:'wrong'}}}}));
  for (const name of ['id','bad";DROP TABLE x','']) {
    assert.equal(render(plan(input,'postgres',{ORDERS:{fields:{TOTAL:{name}}}})),null);
  }
  input.objects[0].keys[1].referenceSchema='OTHER';
  assert.equal(plan(input,'postgres').status,'BLOCK');
  delete input.objects[0].keys[1].referenceColumns;
  assert.equal(render(plan(input,'postgres')),null);
});

test('catalog captures ordered composite key pairs and handles cycles after load',async()=>{
  for (const engine of ['postgres','oracle']) {
    const report = await relational(async sql=>{
      if (/FROM (all_tables|information_schema.tables)/.test(sql)) return [['A','TABLE'],['B','TABLE']];
      if (/FROM (all_tab_columns|information_schema.columns)/.test(sql))
        return ['A','B'].flatMap(t=>['X','Y'].map(n=>[t,n,'INTEGER','N']));
      if (/FROM (all_constraints|pg_constraint)/.test(sql)) {
        assert.match(sql,engine==='postgres'?/confkey\[k.pos/:/b.position=k.position/);
        return ['A','B'].flatMap(t=>[['X','Y'],['Y','X']].flatMap(([n,r])=>[
          [t,'pk','P',n],[t,'fk','F',n,t==='A'?'B':'A',r,'SHOP']]));
      }
      return [];
    },{schema:'SHOP',engine,action:'inspect'});
    const result = plan({...report,engine,schema:'SHOP'},'postgres');
    assert.equal(result.status,'REVIEW');
    assert.match(JSON.stringify(result.findings),/Cycle/);
    assert.match(render(result),/REFERENCES "b" \("y", "x"\)/);
  }
});

test('live profile and offline replan produce isolated reports and reject stale evidence',async t=>{
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'planning-'));
  t.after(()=>{delete process.env.P11_TEST;fs.rmSync(dir,{recursive:true,force:true});});
  const file = path.join(dir,'config.json');
  fs.writeFileSync(file,JSON.stringify({output:{outputs_dir:path.join(dir,'out')},
    data:{sources:{default:{engine:'oracle',schema:'SHOP',env:'P11_TEST'}}}}));
  const current = ()=>require('../bin/workspace.cjs').discover(['--config',file],true);
  const ws = current();
  process.env.P11_TEST = 'sensitive-canary';
  await run(ws,['plan','--target','postgres'],async()=>source());
  delete process.env.P11_TEST;
  const folder = path.join(ws.outputs,'data');
  const id = fs.readdirSync(folder).find(n=>n.endsWith('.json')).slice(0,-5);
  const args = ()=>['plan','--report',id,'--target','mongodb'];
  await run(ws,args());
  const plans = path.join(folder,'plans');
  assert.equal(fs.readdirSync(plans).length,2);
  for (const name of fs.readdirSync(plans)) {
    const record = fs.readFileSync(path.join(plans,name,'plan.json'),'utf8');
    assert.doesNotMatch(record,/sensitive-canary/);
    assert.ok(fs.existsSync(path.join(plans,name,JSON.parse(record).artifact.file)));
  }
  fs.appendFileSync(file,' ');
  await assert.rejects(run(current(),args()),/Stale/);
  await assert.rejects(run(current(),['plan','--report','../other','--target','postgres']));
});

test('inferred references are review suggestions only',()=>{
  const input = source();
  input.objects[0].keys.pop();
  const result = plan(input,'postgres');
  assert.equal(result.relationships.length,0);
  assert.equal(result.suggestions[0].parent,'CLIENT');
  assert.equal(result.suggestions[1].conversion,'boolean');
  assert.doesNotMatch(render(result),/FOREIGN KEY/);
});
