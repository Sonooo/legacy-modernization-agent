const fs = require('node:fs');
const path = require('node:path');
const {randomUUID,createHash} = require('node:crypto');
const {isDeepStrictEqual} = require('node:util');
const workspace = require('./workspace.cjs');
const {plan,render} = require('../core/migration.cjs');
const {openOracle} = require('../core/oracle-load.cjs');
const {stage} = require('../core/staging.cjs');
const hash = data => createHash('sha256').update(data).digest('hex');
const read = file => JSON.parse(fs.readFileSync(file,'utf8'));
const valid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/;

function reviewed(ws,id,mapping,target='postgres') {
  if (!valid.test(id)) throw Error('Invalid plan ID');
  const dir = path.join(ws.outputs,'data','plans',id);
  function input(file) {
    if (!workspace.inside(file,ws.outputs)) throw Error('Evidence outside workspace');
    return fs.readFileSync(file);
  }
  const raw = input(path.join(dir,'plan.json'));
  const record = JSON.parse(raw);
  if (record.id !== id || record.config_sha256 !== ws.hash || !valid.test(record.report_id) ||
      record.target !== target || !(target==='mongodb' ? ['oracle','postgres'].includes(record.engine) : record.engine==='oracle') || !['DRAFT','REVIEW'].includes(record.status))
    throw Error('Expected a current, unblocked Oracle-to-PostgreSQL or relational-to-MongoDB plan matching the destination.');
  const bytes = input(path.join(ws.outputs,'data',record.report_id+'.json'));
  const report = JSON.parse(bytes);
  if (report.id !== record.report_id || report.config_sha256 !== ws.hash || report.engine !== record.engine ||
      report.source !== record.source || hash(bytes)!==record.report_sha256 ||
      hash(JSON.stringify(mapping))!==record.mapping_sha256)
    throw Error('Report or mapping changed. Supply the original --mapping file or regenerate the plan.');
  const built = JSON.parse(JSON.stringify(plan(report,target,mapping)));
  const artifact = target==='mongodb' ? 'collections.json' : 'schema.sql';
  const content = target==='mongodb' ? JSON.stringify(render(built),null,2) : render(built);
  if (built.status==='BLOCK' || Object.keys(built).some(k=>!isDeepStrictEqual(built[k],record[k])) ||
      hash(content) !== record.artifact?.sha256 || hash(input(path.join(dir,artifact))) !== record.artifact.sha256)
    throw Error('Plan or schema draft changed. Regenerate the plan.');
  for (const table of built.tables) {
    if (table.name === '_modernize_checkpoint' || table.fields.some(f=>
      /LOB|BFILE|LONG|RAW|XML|JSON/i.test(f.sourceType) || ['binary','json','manual'].includes(f.transform)))
      throw Error('Dedicated conversion required for reserved names, complex types or LOBs.');
  }
  return {report,built,digest:hash(raw)};
}

function parameters(args) {
  const action = args.shift();
  if (!['migrate','resume','verify','rollback'].includes(action)) throw Error('Unknown migration action');
  const start = action==='migrate';
  const id = workspace.option(args,start?'--plan':'--run');
  const destination = start && workspace.option(args,'--destination');
  const file = start && workspace.option(args,'--mapping');
  const size = start && Number(workspace.option(args,'--batch') || 250);
  const confirm = workspace.option(args,'--confirm');
  const by = workspace.option(args,'--by')?.trim();
  if (args.length || !id || !(start ? valid : /^[0-9a-f]{32}$/).test(id) ||
      (start && (!destination || !Number.isInteger(size) || size<1 || size>1000)))
    throw Error('Supply a valid plan and destination or a run ID. Batch range is 1-1000.');
  if (action!=='verify' && (confirm!==id || !by))
    throw Error('Explicit authorization required: --confirm <same ID> --by <reviewer>');
  return {action,id,destination,size,by,file};
}

function binding(run) {
  const {id,token,planId,planHash,destination,targetHash,scn,sourceHash,size,tables} = run;
  return hash(JSON.stringify({id,token,planId,planHash,destination,targetHash,scn,sourceHash,size,tables}));
}

async function execute(ws,args,validate,drivers={}) {
  const {action,id,destination,size,by,file} = parameters(args);
  const start = action==='migrate';
  const dir = path.join(ws.outputs,'data','runs');
  if (!workspace.inside(dir,ws.outputs)) throw Error('Invalid run directory');
  return workspace.exclusive(ws,async()=>{
    const run = start ? {id:randomUUID().replaceAll('-',''),token:randomUUID(),planId:id,
      destination,size,mapping:file ? read(file) : {},events:[]} : read(path.join(dir,id+'.json'));
    if (!start && (run.id!==id || run.binding!==binding(run) || run.status==='ROLLED_BACK'))
      throw Error('Invalid or rolled-back execution.');
    const profiles = ws.config.data?.sources || {};
    const target = profiles[run.destination];
    if (!['postgres','mongodb'].includes(target?.engine)) throw Error('Select a PostgreSQL or MongoDB destination.');
    const mongo = target.engine==='mongodb';
    const uri = process.env[target.env];
    let targetHash;
    if (mongo) {
      if (!/^mongodb(\+srv)?:\/\//i.test(uri) || !/^[a-zA-Z0-9_-]{1,63}$/.test(target.database || '') ||
          ['admin','local','config'].includes(target.database)) throw Error('Configure a dedicated MongoDB database and URI.');
      const endpoint = uri.split('://')[1].split(/[/?]/)[0].split('@').pop();
      targetHash = hash(JSON.stringify(['mongodb',endpoint,target.database]));
    } else {
      if (!uri || !/^postgres(ql)?:\/\//i.test(uri)) throw Error('Set the destination connection URI.');
      const {hostname,port,pathname,searchParams} = new URL(uri);
      if (['host','hostaddr','port','database','dbname'].some(key=>searchParams.has(key)))
        throw Error('Set destination host, port and database in the URI authority and path.');
      if (!hostname || pathname.length<2) throw Error('Specify a PostgreSQL host and database.');
      targetHash = hash(JSON.stringify([hostname,port,pathname]));
    }
    if (!start && targetHash!==run.targetHash) throw Error('Destination changed.');
    const evidence = action==='rollback' ? null : reviewed(ws,run.planId,run.mapping,target.engine);
    if (!start && evidence && run.planHash!==evidence.digest) throw Error('Plan changed.');
    const tables = evidence?.built.tables.map(t=>t.name) || run.tables;
    const plan = evidence?.built || {tables:tables.map(name=>({name}))};
    const save = patch=>{
      Object.assign(run,patch,{updated:new Date().toISOString()});
      fs.mkdirSync(dir,{recursive:true});
      const output = path.join(dir,run.id+'.json');
      const tmp = output+'.'+randomUUID();
      fs.writeFileSync(tmp,JSON.stringify(run,null,2),{flag:'wx',mode:0o600});
      fs.renameSync(tmp,output);
    };
    let source,client,phase='connect',started=false;
    try {
      if (evidence) {
        const profile = profiles[evidence.report.source];
        if (profile?.engine!==evidence.report.engine ||
            (profile.schema ?? 'public')!==evidence.report.schema) throw Error();
        const open = profile.engine==='oracle' ? drivers.oracle || openOracle :
          drivers.postgresSource || require('../core/postgres-source.cjs').openPostgres;
        source = await open(process.env[profile.env],evidence.report);
        const sourceHash = hash(source.identity);
        if (!start && run.sourceHash!==sourceHash) throw Error();
        if (start) {
          Object.assign(run,{targetHash,sourceHash,scn:source.scn,planHash:evidence.digest,tables});
          run.binding = binding(run);
        }
      }
      client = mongo ? new (require('mongodb').MongoClient)(uri,{serverSelectionTimeoutMS:10000}) :
        drivers.postgres ? await drivers.postgres() :
        new (require('pg').Client)({connectionString:uri,connectionTimeoutMillis:10000,statement_timeout:120000});
      await client.connect();
      phase = action;
      run.events.push({action,by,at:new Date().toISOString()});
      save({status:'RUNNING',reconciled:[],failure:null});
      started = true;
      console.log('Run',run.id,(mongo?'Collection prefix modernize_'+run.id+'_':'Staging schema modernize_'+run.id));
      const load = mongo ? require('../core/mongo-stage.cjs').mongoStage.bind(null,client,target.database) :
        stage.bind(null,client);
      const result = await load(source,plan,run,action,patch=>{
        phase = patch.phase || phase;
        save(patch);
      });
      save({...result,phase:'complete'});
      console.log(result.status,path.join(dir,run.id+'.json'));
    } catch (err) {
      if (started) save({status:'FAILED',failure:phase});
      const code = /^[0-9A-Z]{5}$|^ORA-\d{5}$/.test(err.code) ? ' ('+err.code+')' : '';
      throw Error('Database '+phase+' failed'+code+'. Check permissions, snapshot, schema, conversions and staging integrity.');
    } finally {
      try { if (client) await (mongo ? client.close() : client.end()); } finally { if (source) await source.close(); }
    }
  },validate);
}
module.exports = {execute,reviewed,parameters};
