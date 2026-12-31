const {BSON} = require('mongodb');
const {render} = require('./migration.cjs');
const {spool} = require('./documents.cjs');

const identity = doc => BSON.serialize({_id:doc._id}).toString('base64');
const signature = info => info.info.uuid.toString('hex');

async function mongoStage(client,database,source,plan,run,action,progress=()=>{}) {
  if (!/^[a-f0-9]{32}$/.test(run.id) || !/^[a-f0-9]{64}$/.test(run.binding)) throw Error('Invalid run');
  const db = client.db(database);
  const prefix = 'modernize_'+run.id+'_';
  const checkpoint = db.collection(prefix+'_modernize_checkpoint');
  const collection = name => db.collection(prefix+name);
  const catalog = ()=>db.listCollections({name:{$regex:'^'+prefix}}).toArray();
  const inventory = async()=>Object.fromEntries((await catalog()).map(info=>[info.name,signature(info)]));
  const majority = {w:'majority'};
  const state = async()=>{
    const record = await checkpoint.findOne({_id:run.id});
    if (!record || record.binding!==run.binding || record.scn!==run.scn) throw Error('Checkpoint mismatch');
    // A crash can occur after collection creation but before their UUIDs have been recorded.
    if (!Object.keys(record.objects).length) {
      const entries = await catalog();
      if (record.batches!==0 || entries.length!==record.expected.length ||
          entries.some(info=>!record.expected.includes(info.name) ||
            info.options.validator?.$jsonSchema?.description!==run.binding)) throw Error('Unowned collection');
      record.objects = Object.fromEntries(entries.map(info=>[info.name,signature(info)]));
      await checkpoint.updateOne({_id:run.id,binding:run.binding,objects:{}},{$set:{objects:record.objects}},{writeConcern:majority});
    }
    const current = await inventory();
    if (Object.entries(current).some(([n,v])=>record.objects[n]!==v) ||
        (action!=='rollback' && Object.keys(current).length!==Object.keys(record.objects).length))
      throw Error('Staging ownership mismatch');
    return record;
  };
  if (action==='rollback') {
    const record = await state();
    const remaining = await inventory();
    for (const name of Object.keys(remaining)) {
      if (name===checkpoint.collectionName) continue;
      if ((await inventory())[name]!==record.objects[name]) throw Error('Staging ownership mismatch');
      await db.collection(name).drop({writeConcern:majority});
    }
    await state();
    await checkpoint.drop({writeConcern:majority});
    return {status:'ROLLED_BACK',counts:record.counts};
  }
  const hello = await db.command({hello:1});
  if (!hello.setName && hello.msg!=='isdbgrid') throw Error('MongoDB transactions required');
  const specs = render(plan);
  progress({phase:'assemble'});
  const docs = await spool(source,plan,run);
  try {
    if (action==='migrate') {
      if (Object.keys(await inventory()).length) throw Error('Staging collections already exist');
      progress({phase:'initialize'});
      await client.withSession(session=>session.withTransaction(async()=>{
        const objects = {};
        // DDL inventory is read after commit. Persist the run marker with the staged collections.
        await db.createCollection(checkpoint.collectionName,{session,
          validator:{$jsonSchema:{bsonType:'object',description:run.binding}}});
        for (const spec of specs) {
          const name = prefix+spec.collection;
          const validator = {$jsonSchema:{...spec.validator.$jsonSchema,description:run.binding}};
          await db.createCollection(name,{validator,session});
          for (const fields of spec.uniqueIndexes) {
            const keys = Object.fromEntries(fields.map(f=>[f,1]));
            await db.collection(name).createIndex(keys,{unique:true,session,
              partialFilterExpression:Object.fromEntries(fields.map(f=>[f,{$type:
                plan.tables.find(t=>t.name===spec.collection).fields.find(c=>c.name===f).type}]))});
          }
        }
        await checkpoint.insertOne({_id:run.id,scn:run.scn,binding:run.binding,digest:docs.digest,
          objects,expected:[checkpoint.collectionName,...specs.map(s=>prefix+s.collection)],batches:0,verified:false,counts:Object.fromEntries(specs.map(s=>[s.collection,0]))},{session});
      },{readConcern:{level:'local'},writeConcern:majority}));
    }
    const current = await state();
    progress({expectedDocuments:specs.reduce((total,s)=>total+docs.counts[s.collection],0),
      counts:current.counts,batches:current.batches});
    if (current.digest!==docs.digest) throw Error('Source snapshot changed');
    if (action==='verify' && !current.verified) throw Error('Resume incomplete run before verifying');
    if (!current.verified) {
      for (const {collection:name} of specs) {
        for (const batch of docs.batches(name,current.counts[name])) {
          const offset = current.counts[name];
          const field = 'counts.'+name;
          await client.withSession(session=>session.withTransaction(async()=>{
            const update = await checkpoint.updateOne({_id:run.id,binding:run.binding,verified:false,[field]:offset},
              {$inc:{[field]:batch.length,batches:1}},{session});
            if (update.modifiedCount!==1) throw Error('Checkpoint changed');
            await collection(name).bulkWrite(batch.map(document=>({insertOne:{document}})),{ordered:true,session});
          },{writeConcern:majority}));
          current.counts[name]+=batch.length;
          current.batches++;
          progress({phase:'load',table:name,counts:current.counts,batches:current.batches});
        }
      }
    }
    const reconciled = [];
    for (const {collection:name} of specs) {
      progress({phase:'reconcile',table:name});
      let matched=0;
      for (const batch of docs.batches(name)) {
        const rows = await collection(name).find({_id:{$in:batch.map(d=>d._id)}},{promoteValues:false}).toArray();
        const actual = new Map(rows.map(d=>[identity(d),d]));
        for (const expected of batch) {
          const stored = actual.get(identity(expected));
          if (!stored || !BSON.serialize(expected).equals(BSON.serialize(stored))) throw Error('Document mismatch');
          matched++;
        }
      }
      const staged = await collection(name).countDocuments();
      if (matched!==staged || matched!==current.counts[name]) throw Error('Count mismatch');
      reconciled.push({collection:name,matched,staged,source:docs.counts[name]});
    }
    await state();
    if (!current.verified) await checkpoint.updateOne({_id:run.id,binding:run.binding},
      {$set:{verified:true}},{writeConcern:majority});
    return {status:'VERIFIED',counts:current.counts,batches:current.batches,sourceRows:docs.counts,
      sourceDigest:docs.digest,reconciled};
  } finally { docs.close(); }
}
module.exports = {mongoStage};
