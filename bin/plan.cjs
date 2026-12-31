const fs = require('node:fs');
const path = require('node:path');
const {randomUUID,createHash} = require('node:crypto');
const workspace = require('./workspace.cjs');
const {plan,render} = require('../core/migration.cjs');

const digest = value => createHash('sha256').update(value).digest('hex');
const read = file => JSON.parse(fs.readFileSync(file,'utf8'));

function markdown(result) {
  const lines = ['# Migration plan', '', result.engine+' to '+result.target+' — '+result.status,
    '', '## Load order', ...result.loadOrder.map((n,i)=>(i+1)+'. '+n),
    '', '## Field mappings'];
  for (const table of result.tables) {
    lines.push('', '### '+table.source+' → '+table.name);
    for (const f of table.fields) lines.push('- '+f.source+' → '+f.name+' ('+(f.type || 'unresolved')+', '+f.transform+')');
  }
  lines.push('', '## Relationships', ...result.relationships.map(r=>'- '+r.child+' ('+r.columns.join(', ')+') → '+
    r.parent+' ('+r.references.join(', ')+')'+(r.strategy==='embed'?' embedded as '+r.as+' (limit '+r.maxItems+')':'')), '', '## Findings',
    ...result.findings.map(f=>'- '+f.severity+' · '+f.object+' — '+f.reason),
    '', '## Rehearsal checklist', ...result.steps.map(s=>'- [ ] '+s));
  return lines.join('\n')+'\n';
}

async function generate(ws,args,validateDestination,profile) {
  const target = workspace.option(args,'--target');
  const id = workspace.option(args,'--report');
  const file = workspace.option(args,'--mapping');
  if (!['oracle','postgres','mongodb'].includes(target)) throw Error('Choose --target oracle, postgres or mongodb.');
  const mapping = file ? read(file) : {};
  const json = args.includes('--json');
  let report;
  if (id) {
    if (!/^[a-f0-9-]{36}$/.test(id) || args.length !== (json ? 2 : 1))
      throw Error('Use a report ID without live source options.');
    const input = path.join(ws.outputs,'data',id+'.json');
    if (!workspace.inside(input,ws.outputs)) throw Error('Invalid report path');
    report = read(input);
    if (report.id !== id || !['inspect','profile','assess'].includes(report.action) ||
        report.config_sha256 !== ws.hash) throw Error('Stale or invalid report. Repeat discovery.');
  } else {
    report = await profile(['profile',...args.slice(1)]);
  }
  const result = plan(report,target,mapping);
  const planId = randomUUID();
  const directory = path.join(ws.outputs,'data','plans',planId);
  const schema = render(result);
  const artifact = target === 'mongodb' ? 'collections.json' : 'schema.sql';
  const content = typeof schema === 'string' ? schema : JSON.stringify(schema,null,2);
  const record = {id:planId,created:new Date().toISOString(),source:report.source,engine:report.engine,
    report_id:report.id,report_sha256:digest(JSON.stringify(report,null,2)),config_sha256:ws.hash,
    mapping_sha256:digest(JSON.stringify(mapping)),...result,
    artifact:schema ? {file:artifact,sha256:digest(content)} : null};
  workspace.exclusive(ws,()=>{
    if (!workspace.inside(directory,ws.outputs)) throw Error('Invalid plan directory.');
    fs.mkdirSync(directory,{recursive:true});
    const save = (name,data)=>fs.writeFileSync(path.join(directory,name),data,{flag:'wx',mode:0o600});
    if (schema) save(artifact,content);
    save('plan.md',markdown(record));
    save('plan.json',JSON.stringify(record,null,2));
  },validateDestination);
  if (json) console.log(JSON.stringify(record,null,2));
  else console.log(result.status, '—',result.tables.length,'objects,',result.findings.length,'findings.',directory);
  if (result.status === 'BLOCK') process.exitCode = 1;
}

function previewRow(ws,args) {
  const id = workspace.option(args,'--plan');
  const table = workspace.option(args,'--table');
  const file = workspace.option(args,'--row');
  if (!id || !/^[a-f0-9-]{36}$/.test(id) || !table || !file || args.length !== 1)
    throw Error('Supply --plan ID --table NAME --row FILE');
  const input = path.join(ws.outputs,'data','plans',id,'plan.json');
  if (!workspace.inside(input,ws.outputs)) throw Error('Invalid plan path');
  const record = read(input);
  if (record.id !== id || record.config_sha256 !== ws.hash) throw Error('Stale plan. Repeat planning.');
  let row;
  try { row = read(file); } catch { throw Error('Cannot read example row as JSON.'); }
  console.log(JSON.stringify(require('../core/transforms.cjs').preview(record,table,row),null,2));
}

module.exports = {generate,previewRow};
