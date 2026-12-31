const fs = require('node:fs');
const path = require('node:path');
const {randomUUID} = require('node:crypto');
const workspace = require('./workspace.cjs');
const {connect} = require('../core/database.cjs');

const usage = 'modernize data check|inspect|profile|assess --source NAME [--target postgres|mongodb|oracle] [--sample 100] [--json]\n' +
  'modernize data plan (--report ID | --source NAME) --target postgres|mongodb|oracle [--mapping FILE] [--json]\n' +
  'modernize data preview --plan ID --table NAME --row FILE\n' +
  'modernize data migrate --plan ID --destination NAME [--mapping FILE] [--batch 250] --confirm ID --by REVIEWER\n' +
  'modernize data resume|rollback --run ID --confirm ID --by REVIEWER\n' +
  'modernize data verify --run ID';
const engines = ['oracle','postgres','mongodb'];

function options(config,args) {
  const action = args.shift();
  const source = workspace.option(args,'--source') || 'default';
  const target = workspace.option(args,'--target');
  const sample = workspace.option(args,'--sample');
  const json = args.length === 1 && args[0] === '--json';
  if (!['check','inspect','profile','assess'].includes(action) || (args.length && !json) ||
      !/^[\w-]+$/.test(source) || (action === 'assess' ? !engines.includes(target) : target))
    throw Error(usage);
  const profiles = config.data?.sources || {};
  if (!Object.hasOwn(profiles,source)) throw Error('Configure data.sources.' + source + ' in the project configuration.');
  const profile = profiles[source];
  if (!profile || typeof profile !== 'object') throw Error('Invalid database profile.');
  const {engine,env,schema,database} = profile;
  if (!engines.includes(engine) || typeof env !== 'string' || !/^[A-Za-z_]\w*$/.test(env || '') ||
      Object.keys(profile).some(k => !['engine','env','schema','database','sample'].includes(k)))
    throw Error('Use engine, env, schema or database, and optional sample only. Keep credentials in the environment.');
  const scope = engine === 'mongodb' ? database : schema ?? (engine === 'postgres' ? 'public' : null);
  if (typeof scope !== 'string' || !scope.trim()) throw Error('Specify a schema or MongoDB database.');
  const size = sample ?? profile.sample ?? 100;
  if (!/^\d+$/.test(String(size))) throw Error('Sample size must be 1-1000.');
  const limit = Number(size);
  if (!Number.isInteger(limit) || limit < 1 || limit > 1000) throw Error('Sample size must be 1-1000.');
  return {source,engine,action,target,limit,json,env,...(engine === 'mongodb' ? {database} : {schema:scope})};
}

function assess(snapshot,target) {
  const findings = [];
  function add(severity,object,reason) { findings.push({severity,object,reason}); }
  if (!snapshot.objects.some(o => !/view/i.test(o.type))) add('BLOCK','schema','No accessible tables or collections');
  for (const item of snapshot.logic) add('REVIEW',item.name,'Map ' + item.type + ' semantics');
  for (const obj of snapshot.objects) {
    if (/view/i.test(obj.type)) {
      add('REVIEW',obj.name,'Recreate view logic separately');
      continue;
    }
    if (obj.keys && !obj.keys.some(k => k.kind === 'primary'))
      add('BLOCK',obj.name,'Choose a stable primary key for retries and reconciliation');
    if (obj.indexes && !obj.keys && !obj.indexes.some(i => i.name === '_id_'))
      add('BLOCK',obj.name,'Verify a stable unique document identifier');
    if (target === 'mongodb' && obj.keys?.some(k => k.kind === 'foreign'))
      add('REVIEW',obj.name,'Decide which relationships to embed or reference');
    if (target !== 'mongodb' && !obj.keys)
      add('REVIEW',obj.name,'Define relational columns and keys for the sampled document schema');
    if (!obj.sampled) add('REVIEW',obj.name,'No rows profiled');
    if (obj.truncated) add('REVIEW',obj.name,'Sample only. Validate the remaining records');
    for (const col of obj.columns) {
      const name = obj.name + '.' + col.name;
      if (!col.profile) add('REVIEW',name,'Type requires a dedicated conversion and profiling strategy');
      if (target === 'mongodb' && /^(NUMBER|numeric|decimal)$/i.test(col.type) &&
          (!col.precision || col.precision > 34)) add('REVIEW',name,'Check Decimal128 precision before conversion');
      if (target !== 'oracle' && col.type === 'DATE') add('REVIEW',name,'Preserve Oracle time of day');
      if (col.types?.length > 1 || col.types?.some(t => ['array','object'].includes(t)))
        add('REVIEW',name,'Resolve mixed or nested document structure');
      const stats = col.profile;
      if (stats?.nulls || stats?.missing || stats?.blank)
        add('REVIEW',name,'Check null, missing or blank values against target requirements');
    }
  }
  return {target,status:findings.some(f => f.severity === 'BLOCK') ? 'BLOCK' :
    findings.length ? 'REVIEW' : 'READY_FOR_PLANNING',findings};
}

function validateDestination(ws) {
  if (workspace.inside('.',ws.outputs) || workspace.inside(ws.file,ws.outputs))
    throw Error('Select a dedicated output directory.');
  const sources = ws.config.legacy;
  if (sources) workspace.validate(ws,false);
}

async function run(ws,args,adapter = connect, silent = false) {
  if (['migrate','resume','verify','rollback'].includes(args[0]))
    return require('./load.cjs').execute(ws,args,validateDestination);
  if (args[0] === 'preview') return require('./plan.cjs').previewRow(ws,args);
  if (args[0] === 'plan') {
    validateDestination(ws);
    return require('./plan.cjs').generate(ws,args,validateDestination,
      params => run(ws,params,adapter,true));
  }
  const opts = options(ws.config,args);
  const secret = process.env[opts.env];
  if (!secret) throw Error('Set environment variable ' + opts.env + ' before connecting.');
  if (opts.action !== 'check') validateDestination(ws);
  let snapshot;
  try { snapshot = await adapter(opts,secret); }
  catch {
    throw Error('Database operation failed. Check connectivity, credentials, scope and read permissions.');
  }
  const {env,json,...settings} = opts;
  const id = randomUUID();
  const report = {id,created:new Date().toISOString(),config_sha256:ws.hash,...settings,...snapshot};
  if (opts.action === 'assess') report.readiness = assess(snapshot,opts.target);
  if (opts.action !== 'check') {
    workspace.exclusive(ws,() => {
      const dir = path.join(ws.outputs,'data');
      if (!workspace.inside(dir,ws.outputs)) throw Error('Invalid data report directory.');
      fs.mkdirSync(dir,{recursive:true});
      fs.writeFileSync(path.join(dir,id+'.json'),JSON.stringify(report,null,2),{flag:'wx',mode:0o600});
    }, validateDestination);
  }
  if (silent) return report;
  if (json) console.log(JSON.stringify(report,null,2));
  else {
    console.log(opts.source,opts.engine,'connected');
    if (report.objects) console.log(report.objects.length,'objects. Report:',path.join(ws.outputs,'data',id+'.json'));
    if (report.readiness) {
      console.log('Readiness:',report.readiness.status);
      for (const f of report.readiness.findings) console.log(f.severity,JSON.stringify(f.object),f.reason);
    }
  }
  if (report.readiness?.status === 'BLOCK') process.exitCode = 1;
}

module.exports = {run,usage,options,assess};
