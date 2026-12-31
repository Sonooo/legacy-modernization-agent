const fs = require('node:fs');
const path = require('node:path');
const readline = require('node:readline');
const {scan, summary} = require('./discovery.cjs');

const {inside} = require('./workspace.cjs');

function separate(value, others) {
  if (!value || others.some(other => inside(value,other) || inside(other,value)))
    throw Error('Choose a separate directory outside the other paths.');
  if (fs.existsSync(value) && !fs.statSync(value).isDirectory()) throw Error('Expected a directory.');
  return value;
}

function fields(value) {
  const result = {};
  for (const item of value.split(',')) {
    const match = /^([a-zA-Z][a-zA-Z0-9_]*):(String|Number|Boolean)$/.exec(item.trim());
    if (!match || ['constructor','prototype','id','createdAt','updatedAt'].includes(match[1]) ||
        Object.hasOwn(result,match[1])) throw Error('Use unique fields like name:String,stock:Number.');
    result[match[1]] = match[2];
  }
  return result;
}

async function wizard() {
  const file = 'project.config.json';
  if (fs.existsSync(file)) throw Error('Already configured. Use modernize status or modernize run.');
  const input = readline.createInterface({input:process.stdin,output:process.stdout,crlfDelay:Infinity});
  const lines = input[Symbol.asyncIterator]();
  const cancel = Symbol('cancel');
  input.on('SIGINT', () => input.close());
  async function ask(label, fallback, parse = s => s) {
    while (true) {
      process.stdout.write(label + (fallback ? ' [' + fallback + ']' : '') + ' > ');
      const line = await lines.next();
      if (line.done || line.value.trim().toLowerCase() === ':quit') throw cancel;
      try { return parse(line.value.trim() || fallback || ''); }
      catch (err) { console.log('  ' + err.message); }
    }
  }
  function choose(label, items, preferred) {
    console.log('\n' + label);
    items.forEach((item,i) => console.log('  ' + (i+1) + '. ' + item));
    return ask('Choose a number', preferred, value => {
      const i = items.findIndex((item,j) => item.toLowerCase() === value.toLowerCase() || String(j+1) === value);
      if (i < 0) throw Error('Choose one of the listed options.');
      return items[i];
    });
  }
  try {
    console.log('\nModernize  |  Guided setup\nPress Enter for defaults or type :quit to cancel. No files change until you confirm.');
    console.log('\n1/4  Locate legacy sources');
    const suggested = ['legacy','legacy-source',fs.existsSync('package.json') ? '.' : 'src'].find(d => fs.existsSync(d) && fs.statSync(d).isDirectory());
    const {source,profile,excluded} = await ask('Source directory',suggested || '.', source => {
      const result = scan(source);
      if (!result.profile.files) throw Error('No files found. Choose another source directory.');
      return {source,...result};
    });
    summary(profile);
    const options = ['COBOL','JavaScript','TypeScript','MERN','SQL'];
    const selected = await choose('2/4  Confirm the source language or choose a correction', options, profile.language);
    if (selected === 'SQL' && !profile.languages.SQL) throw Error('SQL mode needs database scripts.');
    const js = !['COBOL','SQL'].includes(selected);
    const legacy = {language:selected,
      source_paths:[source], db_script_paths:[],
      sensitive_data_paths:excluded.map(p => path.relative(process.cwd(),p)), encoding:'utf-8'};
    if (profile.frameworks.length) legacy.framework = profile.frameworks.join(', ');
    if (profile.databases.length) legacy.database = profile.databases.join(', ');
    const config = {legacy,target:{},output:{},parity:{}};
    console.log('\n3/4  Configure the target');
    if (js) {
      const mode = await choose('NestJS + Next.js + MongoDB', ['generate','adopt'],'generate');
      config.application = {mode};
      config.target = {backend:'NestJS',frontend:'Next.js',database:'MongoDB'};
      const dest = inside('modernized',source) ? '../' + path.basename(process.cwd()) + '-modernized' : 'modernized';
      config.output.modernized_dir = await ask('Application directory',dest, value => {
        separate(value,[source]);
        if (inside('.',value)) throw Error('Choose a dedicated application directory.');
        if (mode === 'adopt' && !['frontend','backend'].every(side =>
          fs.existsSync(path.join(value,side,'package.json')))) throw Error('Both frontend and backend need package.json.');
        if (mode === 'generate' && fs.existsSync(value) && fs.readdirSync(value).length)
          throw Error('Generate into a new or empty directory.');
        return value;
      });
      if (mode === 'generate') {
        console.log('Choose a local CRUD resource. Use only fields safe for unauthenticated access.');
        const name = await ask('Resource (PascalCase)',null,v => {
          if (!/^[A-Z][A-Za-z0-9]*$/.test(v)) throw Error('Enter a name such as Product.');
          return v;
        });
        const columns = await ask('Fields (e.g. name:String,stock:Number)',null,fields);
        config.application.resources = [{name,path:name.toLowerCase()+'s',fields:columns}];
      }
      console.log('Application release requires paired test targets and deployment evidence. See docs/end-to-end.md.');
    } else {
      config.target.backend = await choose('Service adapter: NestJS (TypeScript) or FastAPI (Python)',
        ['NestJS','FastAPI'],'NestJS');
    }
    const avoid = config.output.modernized_dir ? [config.output.modernized_dir] : [];
    for (const [obj,key,label,defaultPath] of [[config.output,'outputs_dir','Reports and build directory','outputs'],
      [config.parity,'fixtures','Parity fixtures directory','tests/fixtures']]) {
      const value = await ask(label,defaultPath,v => {
        separate(v,avoid);
        if (inside(source,v) || inside('.',v)) throw Error('This would include the project or its source.');
        return v;
      });
      if (inside(value,source)) legacy.sensitive_data_paths.push(value);
      obj[key] = value;
      avoid.push(value);
    }
    if (inside(file,source)) legacy.sensitive_data_paths.push(file);
    console.log('\n4/4  Review configuration\n' + JSON.stringify(config,null,2));
    const save = await ask('Save project.config.json? (y/n)','n',s => {
      if (!/^(y|yes|n|no)$/i.test(s)) throw Error('Enter y or n.');
      return /^y/i.test(s);
    });
    if (!save) throw cancel;
    fs.writeFileSync(file,JSON.stringify(config,null,2)+'\n',{flag:'wx'});
    console.log('Saved project.config.json. Run modernize run to generate your plan for review.');
    if (!fs.existsSync(config.parity.fixtures)) console.log('Add JSON scenarios under ' + config.parity.fixtures + ' before approval.');
  } catch (err) {
    if (err !== cancel) throw err;
    console.log('\nSetup cancelled. No configuration written.');
  } finally { input.close(); }
}

module.exports = {wizard};
