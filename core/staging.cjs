const {preview} = require('./transforms.cjs');
const {isDeepStrictEqual} = require('node:util');
const quote = value => '"' + value.replaceAll('"','""') + '"';
const list = names => names.map(quote).join(', ');
const metadata = '_modernize_checkpoint';

async function transaction(db,action) {
  await db.query('BEGIN');
  try {
    await db.query("SET LOCAL lock_timeout='5s'");
    const value = await action();
    await db.query('COMMIT');
    return value;
  } catch (error) {
    await db.query('ROLLBACK').catch(()=>{});
    throw error;
  }
}

function batch(table,rows) {
  const params = [];
  const tuples = rows.map(row=>'('+table.fields.map(f=>{
    params.push(row[f.name]);
    return '$'+params.length+'::'+f.type;
  }).join(', ')+')');
  return {params,values:'VALUES '+tuples.join(', '),columns:list(table.fields.map(f=>f.name))};
}

// The database checkpoint is authoritative even if the process dies before writing local evidence.
async function stage(db,source,plan,run,action,progress=()=>{}) {
  if (!/^[a-f0-9]{32}$/.test(run.id) || !/^[a-f0-9]{64}$/.test(run.binding) ||
      !Number.isInteger(run.size) || run.size<1 || run.size>1000) throw Error('Invalid run');
  const schema = 'modernize_'+run.id;
  const relation = name => quote(schema)+'.'+quote(name);
  const marker = relation(metadata);
  const tableNames = plan.tables.map(t=>t.name);
  if (tableNames.includes(metadata)) throw Error('Reserved checkpoint name');
  const oids = async () => (await db.query(
    "SELECT relname, oid::text AS id FROM pg_catalog.pg_class WHERE relnamespace=$1::regnamespace AND relkind='r' ORDER BY oid",
    [schema])).rows.map(row=>[row.relname,row.id]);
  async function stateForUpdate() {
    const rows = (await db.query('SELECT state FROM '+marker+' FOR UPDATE')).rows;
    const state = rows[0]?.state;
    if (rows.length !== 1 || state.binding !== run.binding || state.scn !== run.scn ||
        !isDeepStrictEqual(state.objects,await oids())) throw Error('Staging ownership mismatch');
    return state;
  }
  const save = state => db.query('UPDATE '+marker+' SET state=$1::jsonb',[JSON.stringify(state)]);
  if (action === 'migrate') {
    await transaction(db,async()=>{
      await db.query('CREATE SCHEMA '+quote(schema));
      await db.query('CREATE TABLE '+marker+' (state jsonb NOT NULL)');
      for (const table of plan.tables) {
        const fields = table.fields.map(f=>quote(f.name)+' '+f.type+(f.nullable?'':' NOT NULL'));
        for (const k of table.keys) fields.push((k.kind==='primary'?'PRIMARY KEY':'UNIQUE')+' ('+list(k.columns)+')');
        await db.query('CREATE TABLE '+relation(table.name)+' ('+fields.join(', ')+')');
      }
      const initial = {binding:run.binding,scn:run.scn,objects:await oids(),verified:false,batches:0,
        counts:Object.fromEntries(tableNames.map(n=>[n,0]))};
      await db.query('INSERT INTO '+marker+' VALUES ($1::jsonb)',[JSON.stringify(initial)]);
    });
  }
  if (action === 'rollback') {
    return transaction(db,async()=>{
      await db.query('LOCK TABLE '+[metadata,...tableNames].map(relation).join(', ')+' IN ACCESS EXCLUSIVE MODE');
      const state = await stateForUpdate();
      await db.query('DROP TABLE '+[metadata,...tableNames].map(relation).join(', ')+' RESTRICT');
      await db.query('DROP SCHEMA '+quote(schema)+' RESTRICT');
      return {status:'ROLLED_BACK',counts:state.counts};
    });
  }
  const current = await transaction(db,stateForUpdate);
  if (action === 'verify' && !current.verified) throw Error('Resume unfinished migration first');
  if (action !== 'verify' && !current.verified) {
    for (const name of plan.loadOrder) {
      const table = plan.tables.find(t=>t.name===name);
      let skip = current.counts[name];
      progress({phase:'load',table:name,counts:current.counts,batches:current.batches});
      const size = Math.min(run.size,Math.floor(60000/table.fields.length));
      for await (const raw of source.batches(table,run.scn,skip,size)) {
        const data = batch(table,raw.map(row=>preview(plan,table.source,row)));
        const updated = await transaction(db,async()=>{
          const state = await stateForUpdate();
          if (state.verified || state.counts[name] !== skip) throw Error('Checkpoint changed');
          await db.query('INSERT INTO '+relation(name)+' ('+data.columns+') '+data.values,data.params);
          state.counts[name] += raw.length;
          state.batches++;
          await save(state);
          return state;
        });
        skip = updated.counts[name];
        Object.assign(current,updated);
        progress({counts:updated.counts,batches:updated.batches});
      }
    }
  }
  return transaction(db,async()=>{
    const state = await stateForUpdate();
    await db.query('LOCK TABLE '+tableNames.map(relation).join(', ')+' IN SHARE MODE');
    const reconciled = [];
    for (const table of plan.tables) {
      progress({phase:'reconcile',table:table.name});
      const target = relation(table.name);
      let count = 0;
      const size = Math.min(run.size,Math.floor(60000/table.fields.length));
      for await (const raw of source.batches(table,run.scn,0,size)) {
        const data = batch(table,raw.map(row=>preview(plan,table.source,row)));
        const compare = table.fields.map(f=>'s.'+quote(f.name)+' IS NOT DISTINCT FROM t.'+quote(f.name)).join(' AND ');
        const primary = table.keys.find(k=>k.kind==='primary').columns;
        const join = primary.map(n=>'s.'+quote(n)+'=t.'+quote(n)).join(' AND ');
        const result = await db.query('SELECT COUNT(*) AS matched FROM ('+data.values+') AS s('+data.columns+
          ') JOIN '+target+' t ON '+join+' WHERE '+compare,data.params);
        if (Number(result.rows[0].matched) !== raw.length) throw Error('Value mismatch');
        count += raw.length;
      }
      const stored = Number((await db.query('SELECT COUNT(*) AS total FROM '+target)).rows[0].total);
      if (stored !== count || count !== state.counts[table.name]) throw Error('Count mismatch');
      reconciled.push({table:table.name,source:count,staged:stored,matched:count});
    }
    if (!state.verified) {
      progress({phase:'constraints',table:null});
      for (const fk of plan.relationships) {
        await db.query('ALTER TABLE '+relation(fk.child)+' ADD FOREIGN KEY ('+list(fk.columns)+
          ') REFERENCES '+relation(fk.parent)+' ('+list(fk.references)+')');
      }
      state.verified = true;
      await save(state);
    }
    return {status:'VERIFIED',counts:state.counts,batches:state.batches,reconciled};
  });
}

module.exports = {stage};
