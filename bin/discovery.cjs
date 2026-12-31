const fs = require('node:fs');
const path = require('node:path');

const languages = {
  COBOL: ['cbl','cob','cpy','cobol'], JavaScript: ['js','jsx','mjs','cjs'],
  TypeScript: ['ts','tsx','mts','cts'], SQL: ['sql','ddl','pls','plb','pck','prc','fnc','trg'],
  Python: ['py'], Java: ['java'], 'C#': ['cs'], PHP: ['php'], Go: ['go']
};
const frameworks = {
  react:'React', express:'Express', next:'Next.js', '@nestjs/core':'NestJS',
  '@angular/core':'Angular', vue:'Vue', 'react-native':'React Native'
};
const databases = {
  mongodb:'MongoDB', mongoose:'MongoDB', pg:'PostgreSQL', postgres:'PostgreSQL',
  oracledb:'Oracle', mysql:'MySQL', mysql2:'MySQL', sqlite3:'SQLite', mssql:'SQL Server'
};
const skip = new Set(['node_modules','build','dist','coverage','outputs','modernized','__pycache__','venv']);
const supported = ['COBOL','JavaScript','TypeScript','SQL'];

function scan(directory) {
  const root = fs.realpathSync(directory);
  if (!fs.statSync(root).isDirectory()) throw Error('Select a source directory.');
  const counts = {}, stacks = new Set(), stores = new Set(), warnings = [], excluded = [];
  const pending = [root];
  let files = 0;
  while (pending.length) {
    const dir = pending.pop();
    let entries;
    try { entries = fs.readdirSync(dir,{withFileTypes:true}); }
    catch { warnings.push('Unreadable directory: ' + path.relative(root,dir)); continue; }
    for (const entry of entries) {
      const name = entry.name;
      const file = path.join(dir,name);
      if (entry.isSymbolicLink() || name.startsWith('.') || skip.has(name) ||
          /\.(pem|key|p12|pfx)$/i.test(name)) {
        if (name !== 'node_modules' && name !== '.git') excluded.push(file);
        continue;
      }
      if (entry.isDirectory()) { pending.push(file); continue; }
      if (!entry.isFile() || name === '__init__.py') continue;
      files++;
      const ext = path.extname(name).slice(1).toLowerCase();
      for (const [lang,extensions] of Object.entries(languages)) {
        if (extensions.includes(ext)) counts[lang] = (counts[lang] || 0) + 1;
      }
      if (name !== 'package.json') continue;
      try {
        if (fs.statSync(file).size > 1024 * 1024) throw Error();
        const manifest = JSON.parse(fs.readFileSync(file,'utf8'));
        const deps = {...manifest.dependencies,...manifest.devDependencies,...manifest.peerDependencies};
        for (const dep of Object.keys(deps)) {
          if (Object.hasOwn(frameworks,dep)) stacks.add(frameworks[dep]);
          if (Object.hasOwn(databases,dep)) stores.add(databases[dep]);
        }
      } catch { warnings.push('Invalid or oversized manifest: ' + path.relative(root,file)); }
    }
  }
  const mern = stacks.has('React') && stacks.has('Express') && stores.has('MongoDB');
  const candidates = supported.filter(lang => counts[lang]);
  const mixed = !!counts.COBOL && !!(counts.JavaScript || counts.TypeScript);
  const language = mixed ? null : mern && (counts.JavaScript || counts.TypeScript) ? 'MERN' :
    counts.TypeScript ? 'TypeScript' : candidates[0] || null;
  return {profile:{files, languages:counts, frameworks:[...stacks].sort(), databases:[...stores].sort(),
    language, unsupported:Object.keys(counts).filter(k => !supported.includes(k)), warnings}, excluded};
}

function summary(p) {
  const counts = Object.entries(p.languages).map(([lang,n]) => lang + ' (' + n + ')');
  console.log('\nSource scan  |  ' + p.files + ' files');
  console.log('  Languages    ' + (counts.join(', ') || 'Unknown'));
  console.log('  Frameworks   ' + (p.frameworks.join(', ') || 'Unknown'));
  console.log('  Databases    ' + (p.databases.join(', ') || 'Unknown'));
  console.log('  Suggested    ' + (p.language || 'Select a supported source manually'));
  if (p.unsupported.length) console.log('  Detection only: ' + p.unsupported.join(', '));
  for (const warning of p.warnings) console.log('  Warning: ' + JSON.stringify(warning));
}

function showScan(args) {
  const dirs = args.filter(a => a !== '--json');
  if (dirs.length > 1 || dirs[0]?.startsWith('-')) throw Error('Usage: modernize scan [directory] [--json]');
  const {profile} = scan(dirs[0] || '.');
  if (args.includes('--json')) console.log(JSON.stringify(profile,null,2));
  else summary(profile);
}

module.exports = {scan, summary, showScan};
