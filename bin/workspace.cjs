const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {randomUUID,createHash} = require('node:crypto');

function option(args, key) {
  const values = [];
  for (let i=0; i<args.length; i++) {
    if (args[i] === key) values.push(args.splice(i--,2)[1]);
    else if (args[i].startsWith(key + '=')) values.push(args.splice(i--,1)[0].slice(key.length+1));
  }
  if (values.length && (values.length !== 1 || !values[0] || values[0].startsWith('-')))
    throw Error('Supply one path for ' + key);
  return values[0];
}

function resolvePath(value) {
  if (typeof value !== 'string' || !value.trim()) throw Error('Expected a non-empty path.');
  const absolute = path.resolve(value);
  let parent = absolute;
  while (!fs.existsSync(parent)) {
    if (path.dirname(parent) === parent) throw Error('Unavailable path: ' + value);
    parent = path.dirname(parent);
  }
  return path.resolve(fs.realpathSync(parent), path.relative(parent,absolute));
}

function inside(a,b) {
  const rel = path.relative(resolvePath(b),resolvePath(a));
  return !path.isAbsolute(rel) && rel !== '..' && !rel.startsWith('..' + path.sep);
}

function discover(args, explicitProject, allowMove = false) {
  const custom = option(args,'--config');
  let dir = process.cwd();
  if (!custom && !explicitProject) {
    while (!fs.existsSync(path.join(dir,'project.config.json')) &&
           !fs.existsSync(path.join(dir,'.git')) && dir !== path.dirname(dir)) dir = path.dirname(dir);
  }
  const file = path.resolve(dir, custom || 'project.config.json');
  if (!fs.existsSync(file)) throw Error('No configuration found. Run modernize init or use --config FILE.');
  if (fs.lstatSync(file).isSymbolicLink()) throw Error('Use the real configuration path.');
  if (!custom) process.chdir(dir);
  const raw = fs.readFileSync(file);
  let config;
  try { config = JSON.parse(raw); } catch { throw Error('Invalid JSON in ' + file); }
  const outputs = resolvePath(config.output?.outputs_dir ?? './outputs');
  const owner = path.join(outputs,'.modernize.json');
  const identity = {project:fs.realpathSync('.'), config:fs.realpathSync(file)};
  if (!allowMove && fs.existsSync(owner)) {
    const previous = JSON.parse(fs.readFileSync(owner));
    if (previous.project !== identity.project || previous.config !== identity.config)
      throw Error('Output directory belongs to another workspace. Choose a separate outputs_dir.');
  }
  const hash = createHash('sha256').update(raw).digest('hex');
  const key = createHash('sha256').update(identity.config).digest('hex');
  const configLock = path.join(os.tmpdir(),'modernize-' + key + '.lock');
  return {config,file,outputs,owner,identity,hash,raw,configLock};
}

function validate(ws, checkPaths = true) {
  const {config:c,outputs,file} = ws;
  const legacy = c.legacy;
  if (!legacy || !/^(cobol|sql|mern|javascript|js|typescript|node|react)$/i.test(legacy.language))
    throw Error('Choose a supported legacy.language.');
  const sensitive = legacy.sensitive_data_paths ?? [];
  if (!Array.isArray(sensitive) || sensitive.some(v => typeof v !== 'string' || !v.trim()))
    throw Error('Expected a list of non-empty sensitive paths.');
  const sources = [legacy.source_paths ?? [], legacy.db_script_paths ?? []];
  if (sources.some(group => !Array.isArray(group)) || !sources.flat().length)
    throw Error('Specify legacy.source_paths or legacy.db_script_paths as arrays.');
  const fixtures = c.parity?.fixtures ?? './tests/fixtures';
  const backend = c.target?.backend ?? 'NestJS';
  if (!/^(nestjs|node|express|typescript|next\.js|fastapi|python|django|flask)(?:$|[ /\d])/i.test(backend))
    throw Error('Unsupported target.backend.');
  if (fs.existsSync(outputs) && !fs.statSync(outputs).isDirectory())
    throw Error('Expected an output directory.');
  if (inside('.',outputs) || inside(file,outputs) || inside(fixtures,outputs) || inside(outputs,fixtures))
    throw Error('Keep outputs separate from the configuration, project root and fixtures.');
  for (const source of sources.flat()) {
    if (sensitive.some(p => inside(source,p))) throw Error('Source is excluded by sensitive_data_paths.');
    if (inside(source,outputs) || (inside(outputs,source) &&
        !legacy.sensitive_data_paths?.some(p => inside(outputs,p))))
      throw Error('Keep outputs outside sources or explicitly exclude them in legacy.sensitive_data_paths.');
    if (checkPaths && !fs.statSync(source,{throwIfNoEntry:false})?.isDirectory())
      throw Error('Missing source directory: ' + source);
  }
  if (c.application) {
    const app = c.output?.modernized_dir;
    if (!['generate','adopt'].includes(c.application.mode) || !/^nestjs/i.test(backend) ||
        !/^next/i.test(c.target?.frontend) || !/mongo/i.test(c.target?.database))
      throw Error('Application mode requires generate or adopt, NestJS, Next.js and MongoDB.');
    if (!app || inside('.',app) || [outputs,fixtures,...sources.flat()].some(p => inside(app,p) || inside(p,app)))
      throw Error('Choose a separate output.modernized_dir.');
    if (c.application.mode === 'generate' && !c.application.resources?.length)
      throw Error('Select application.resources before generating.');
    if (checkPaths && c.application.mode === 'adopt' &&
        !['backend','frontend'].every(s => fs.existsSync(path.join(app,s,'package.json'))))
      throw Error('Adoption requires frontend and backend package.json files.');
  }
}

function lock(file, action) {
  let fd;
  try { fd = fs.openSync(file,'wx',0o600); }
  catch (err) {
    if (err.code === 'EEXIST') throw Error('Workspace busy. Check the process listed in ' + file);
    throw err;
  }
  const release = () => { fs.closeSync(fd); fs.unlinkSync(file); };
  let result;
  try {
    fs.writeFileSync(fd,JSON.stringify({pid:process.pid,started:new Date().toISOString()}));
    result = action();
  } catch (err) { release(); throw err; }
  if (result instanceof Promise) return result.finally(release);
  release();
  return result;
}

function exclusive(ws, action, check = validate) {
  check(ws);
  return lock(ws.configLock, () => claim(ws,action));
}

function claim(ws, action) {
  fs.mkdirSync(ws.outputs,{recursive:true});
  return lock(path.join(ws.outputs,'.modernize.lock'), () => {
    if (!fs.existsSync(ws.owner)) fs.writeFileSync(ws.owner,JSON.stringify(ws.identity),{flag:'wx'});
    if (!fs.readFileSync(ws.file).equals(ws.raw) ||
        JSON.stringify(JSON.parse(fs.readFileSync(ws.owner))) !== JSON.stringify(ws.identity))
      throw Error('Workspace changed. Retry with the current configuration.');
    return action();
  });
}

function configCommand(ws, args) {
  const [cmd='show',key,value] = args;
  if (cmd === 'check' && !key) {
    validate(ws);
    return console.log('Configuration valid:',ws.file);
  }
  if (cmd === 'show' && !key) {
    return console.log(JSON.stringify(ws.config,(k,v) =>
      /password|secret|token|authorization|headers|credentials|api[_-]?key|connection|uri|dsn|cookie/i.test(k) ||
      (typeof v === 'string' && /:\/\/[^/]*@/.test(v)) ? '[redacted]' : v,2));
  }
  const allowed = ['legacy.language','legacy.source_paths','legacy.db_script_paths','legacy.sensitive_data_paths',
    'target.backend','target.frontend','target.database','parity.fixtures','output.modernized_dir',
    'output.outputs_dir','application.release_evidence'];
  if (cmd !== 'set' || args.length !== 3 || !allowed.includes(key) || !value.trim())
    throw Error('Usage: modernize config show | check | set KEY VALUE. Keys: ' + allowed.join(', '));
  const [section,name] = key.split('.');
  const data = ws.config;
  data[section] ??= {};
  data[section][name] = name.endsWith('_paths') ? JSON.parse(value) : value;
  if (!Array.isArray(data.legacy.sensitive_data_paths ?? [])) throw Error('Expected a JSON array of paths.');
  const outputs = resolvePath(data.output?.outputs_dir ?? './outputs');
  if (outputs !== ws.outputs) {
    const roots = [...(data.legacy.source_paths || []), ...(data.legacy.db_script_paths || [])];
    if (roots.some(source => inside(outputs,source))) {
      // Keep both archive trees out of future scans after the output location changes.
      data.legacy.sensitive_data_paths ??= [];
      if (!data.legacy.sensitive_data_paths.some(p => inside(outputs,p)))
        data.legacy.sensitive_data_paths.push(value);
    }
  }
  if (outputs !== ws.outputs && fs.existsSync(path.join(outputs,'.modernize.json'))) {
    const owner = JSON.parse(fs.readFileSync(path.join(outputs,'.modernize.json')));
    if (owner.config !== ws.identity.config || owner.project !== ws.identity.project)
      throw Error('This output directory belongs to another workspace.');
  }
  validate({...ws,outputs},false);
  if (fs.existsSync(path.join(ws.outputs,'.modernize.lock'))) throw Error('Workspace busy.');
  return lock(ws.configLock, () => saveConfig(ws,data,key));
}

function saveConfig(ws,data,key) {
  const tmp = ws.file + '.' + randomUUID() + '.tmp';
  try {
    fs.writeFileSync(tmp,JSON.stringify(data,null,2)+'\n',{flag:'wx',mode:0o600});
    if (!fs.readFileSync(ws.file).equals(ws.raw)) throw Error('Configuration changed. Retry.');
    fs.renameSync(tmp,ws.file);
  } finally { fs.rmSync(tmp,{force:true}); }
  console.log('Saved', key, '— review the updated plan before approval.');
}

function history(ws,args) {
  const json = args.includes('--json');
  const ids = args.filter(a => a !== '--json');
  const valid = /^[a-f0-9]{32}$/;
  if (ids.length && (ids.length !== 1 || !valid.test(ids[0]))) throw Error('Usage: modernize history [RUN_ID] [--json]');
  const dir = path.join(ws.outputs,'runs');
  const entries = fs.existsSync(dir) ? fs.readdirSync(dir,{withFileTypes:true}) : [];
  const rows = [];
  for (const entry of entries) {
    const id = entry.name;
    if (!entry.isDirectory() || !valid.test(id) || (ids.length && id !== ids[0])) continue;
    try {
      const file = path.join(dir,id,'manifest.json');
      if (!inside(file,ws.outputs)) throw Error();
      const m = JSON.parse(fs.readFileSync(file));
      if (m.run_id !== id || !['running','BLOCK','PAUSED','RELEASE'].includes(m.status)) throw Error();
      rows.push({id,status:m.status,started:m.started_at,finished:m.finished_at,tool:m.tool,
        resumed_from:m.resumed_from,current_config:m.config_sha256 === ws.hash,
        stages:Object.fromEntries(Object.entries(m.stages).map(([k,v]) => [k,v.status]))});
    } catch { rows.push({id,status:'UNREADABLE'}); }
  }
  if (ids.length && !rows.length) throw Error('Run not found in this workspace.');
  rows.sort((a,b) => String(b.started || '').localeCompare(a.started || ''));
  if (json) return console.log(JSON.stringify(rows,null,2));
  if (!rows.length) return console.log('No runs yet. Start with modernize run.');
  for (const row of rows) {
    console.log(row.started || '-', row.status, row.id, row.current_config === false ? '(previous config)' : '');
    if (ids.length) console.log(JSON.stringify(row,null,2));
  }
}

module.exports = {option,discover,exclusive,validate,configCommand,history,inside};
