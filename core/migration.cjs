// Pure planning: never execute SQL or connect to a target.
const names = ['postgres','oracle','mongodb'];
const quote = name => '"' + name.replaceAll('"','""') + '"';
const list = cols => cols.map(quote).join(', ');
const normalize = name => name.replace(/([a-z0-9])([A-Z])/g,'$1_$2')
  .replace(/[^a-zA-Z0-9]+/g,'_').replace(/^_+|_+$/g,'').toLowerCase();

function conversion(column,engine,target,override) {
  const index = names.indexOf(target);
  const type = (column.type || (column.types?.length === 1 && column.types[0]) || '').toUpperCase();
  const map = (types,transform,review) => ({type:types[index],transform,review});
  const text = ['TEXT','CLOB','string'];
  if (override === 'text') return map(text,'stringify','Verify canonical text formatting');
  if (override === 'boolean') return map(['BOOLEAN','NUMBER(1)','bool'],'strict_boolean','Accept only Y/N, true/false or 1/0');
  if (override === 'utc' && target === 'mongodb' &&
      (type === 'DATE' || /^TIMESTAMP/.test(type)) && !/WITH (LOCAL )?TIME ZONE/.test(type))
    return map(['TIMESTAMPTZ','TIMESTAMP WITH TIME ZONE','date'],'assume_utc','Confirm the source clock uses UTC');
  if (override !== undefined) throw Error('Unsupported conversion for this source and target');
  if ((engine === 'mongodb' && type === 'NUMBER') || /^(DOUBLE|DOUBLE PRECISION|REAL|FLOAT|BINARY_DOUBLE|BINARY_FLOAT)$/.test(type))
    return map(['DOUBLE PRECISION','BINARY_DOUBLE','double'],'floating_point','Check floating point rounding');
  if (/^(NUMBER|NUMERIC|DECIMAL|DECIMAL128)$/.test(type)) {
    const p = column.precision, s = column.scale;
    const fixed = Number.isInteger(p) && p > 0 && Number.isInteger(s) && s >= 0 && s <= p;
    const suffix = fixed ? '(' + p + ',' + s + ')' : '';
    if (target === 'mongodb' && (!fixed || p > 34)) return map(text,'decimal_string','Decimal128 precision risk. Preserve as text');
    if (target === 'oracle' && (!fixed || p > 38)) return map(text,'decimal_string','Check Oracle NUMBER range');
    return map(['NUMERIC'+suffix,'NUMBER'+suffix,'decimal'],'exact_decimal',
      fixed ? undefined : 'Verify precision and scale before loading');
  }
  if (/^(SMALLINT|INTEGER|INT|BIGINT|INT32|LONG)$/.test(type) && !(engine === 'oracle' && type === 'LONG'))
    return map(['BIGINT','NUMBER(19)','long'],'integer64');
  if (/^(BOOLEAN|BOOL)$/.test(type)) return map(['BOOLEAN','NUMBER(1)','bool'],'strict_boolean');
  if (/^(CHAR|CHARACTER|NCHAR|VARCHAR|VARCHAR2|NVARCHAR2|CHARACTER VARYING|TEXT|STRING|CLOB|NCLOB)$/.test(type)) {
    const n = column.length;
    const bounded = Number.isInteger(n) && n > 0 && n <= 4000;
    return map([bounded ? 'VARCHAR('+n+')' : 'TEXT',bounded ? 'VARCHAR2('+n+' CHAR)' : 'CLOB','string'],
      'preserve_text',target === 'oracle' ? 'Check byte limits and empty-string semantics' : undefined);
  }
  if (type === 'OBJECTID' || type === 'UUID')
    return map([type === 'UUID' ? 'UUID' : 'VARCHAR(24)','VARCHAR2(36)',type === 'UUID' ? 'string' : 'objectId'],'identifier');
  if (type === 'DATE' || /^TIMESTAMP/.test(type)) {
    const zoned = engine === 'mongodb' || /WITH (LOCAL )?TIME ZONE/.test(type);
    const dateOnly = type === 'DATE' && engine === 'postgres';
    return map([dateOnly ? 'DATE' : zoned ? 'TIMESTAMPTZ' : 'TIMESTAMP',
      dateOnly ? 'DATE' : zoned ? 'TIMESTAMP WITH TIME ZONE' : 'TIMESTAMP','date'],
      zoned ? 'utc_instant' : 'preserve_wall_time','Confirm timezone and fractional precision');
  }
  if (/^(BYTEA|BINARY|BLOB|RAW)$/.test(type)) return map(['BYTEA','BLOB','binData'],'binary','Validate size and byte hashes');
  if (/^(JSONB?|OBJECT|ARRAY)$/.test(type))
    return map(['JSONB','CLOB',type === 'ARRAY' ? 'array' : 'object'],'json','Review nested structure and serialization');
  return {type:null,transform:'manual'};
}

function checkKeys(object,allowed) {
  if (!object || Array.isArray(object) || typeof object !== 'object' ||
      Object.keys(object).some(k => !allowed.includes(k))) throw Error('Unknown or invalid mapping entry');
}

function plan(snapshot,target,overrides={}) {
  if (!names.includes(target) || !names.includes(snapshot.engine)) throw Error('Unsupported engine');
  const source = snapshot.objects.filter(o => !/view/i.test(o.type));
  checkKeys(overrides,source.map(o=>o.name));
  const findings = [], relationships = [], tables = [];
  const issue = (severity,object,reason) => findings.push({severity,object,reason});
  const block = (object,reason) => issue('BLOCK',object,reason);
  const review = (object,reason) => issue('REVIEW',object,reason);
  const identifier = (value,seen) => {
    if (typeof value !== 'string' || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(value) ||
        value.length > (target === 'postgres' ? 63 : 120)) block(String(value),'Rename invalid target identifier');
    if (seen.has(value)) block(value,'Target name collision. Supply explicit mappings');
    seen.add(value);
    return value;
  };
  if (!source.length) block('schema','No tables or collections');
  const tableNames = new Set();
  for (const obj of source) {
    const edit = Object.hasOwn(overrides,obj.name) ? overrides[obj.name] : {};
    checkKeys(edit,target === 'mongodb' ? ['name','fields','embed'] : ['name','fields']);
    const edits = edit.fields ?? {};
    checkKeys(edits,obj.columns.map(c=>c.name));
    const keys = obj.keys || (obj.indexes?.some(i=>i.name === '_id_') ? [{kind:'primary',columns:['_id']}] : []);
    const primary = keys.find(k=>k.kind === 'primary')?.columns || [];
    if (!primary.length) block(obj.name,'Missing primary key');
    if (!obj.columns.length) block(obj.name,'No fields discovered');
    const seen = new Set();
    const fields = obj.columns.map(c=>{
      const explicit = Object.hasOwn(edits,c.name);
      const rule = explicit ? edits[c.name] : {};
      checkKeys(rule,['name','convert']);
      const pk = primary.includes(c.name);
      const singleId = target === 'mongodb' && pk && primary.length === 1;
      const name = identifier(rule.name ?? (singleId ? '_id' : normalize(c.name)),seen);
      if (target === 'mongodb' && (name === '_id') !== singleId) block(obj.name,'Reserve _id for the single primary key');
      const spec = conversion(c,snapshot.engine,target,rule.convert);
      const label = obj.name + '.' + c.name;
      if (!spec.type) block(label,'Unsupported, mixed or unknown type. Supply an explicit conversion');
      if (spec.review) review(label,spec.review);
      if (c.profile?.nulls && (pk || c.nullable === false)) block(label,'Null values in a required field');
      if (c.profile?.missing || c.profile?.blank) review(label,'Validate missing or blank values');
      return {source:c.name,name,sourceType:c.type || c.types,nullable:!pk && c.nullable !== false,
        basis:explicit ? 'override' : singleId ? 'primary_key' : 'normalized',...spec};
    });
    const table = {source:obj.name,name:identifier(edit.name ?? normalize(obj.name),tableNames),fields,
      keys:[],sourceIndexes:obj.indexes || []};
    for (const key of keys.filter(k=>k.kind !== 'foreign')) {
      const columns = key.columns.map(n=>fields.find(f=>f.source === n)?.name);
      if (!columns.length || columns.includes(undefined)) block(obj.name,'Incomplete key metadata');
      if (columns.some(n=>['CLOB','BLOB','JSONB','array','object'].includes(fields.find(f=>f.name===n)?.type)))
        block(obj.name,'Key datatype requires manual mapping');
      table.keys.push({kind:key.kind,columns});
    }
    if (obj.truncated || !obj.sampled) review(obj.name,'Verify full source data before loading');
    if (obj.indexes?.length) review(obj.name,'Review secondary indexes and key semantics');
    if (target === 'mongodb' && primary.length > 1) review(obj.name,'Create a unique compound index and retain a generated _id');
    tables.push(table);
  }

  for (const [i,obj] of source.entries()) {
    for (const key of (obj.keys || []).filter(k=>k.kind === 'foreign')) {
      const child = tables[i], parent = tables.find(t=>t.source === key.reference);
      const from = key.columns.map(n=>child.fields.find(f=>f.source === n));
      const to = (key.referenceColumns || []).map(n=>parent?.fields.find(f=>f.source === n));
      const referencedKey = parent?.keys.find(k=>k.columns.length === to.length &&
        k.columns.every(n=>to.some(f=>f?.name === n)));
      if (!parent || !key.referenceSchema || key.referenceSchema !== snapshot.schema ||
          !from.length || from.length !== to.length || [...from,...to].some(f=>!f) || !referencedKey) {
        block(obj.name,'Unresolved foreign key ' + key.name + '. Refresh discovery or include the referenced key');
        continue;
      }
      // Oracle expects the referenced key order. Keep each child/parent pair together.
      const positions = target === 'oracle'
        ? referencedKey.columns.map(n=>to.findIndex(f=>f.name === n)) : to.map((_,j)=>j);
      const columns = positions.map(j=>from[j].name), references = positions.map(j=>to[j].name);
      if (from.some((f,j)=>f.type !== to[j].type)) block(key.name,'Incompatible key types');
      const unique = child.keys.some(k=>k.columns.length === columns.length && k.columns.every(n=>columns.includes(n)));
      relationships.push({source:key.name,child:child.name,columns,parent:parent.name,references,
        cardinality:unique ? 'one-to-one' : 'many-to-one',strategy:target === 'mongodb' ? 'reference' : 'foreign_key'});
      if (target === 'mongodb') review(key.name,'Verify relationship semantics in application code');
    }
  }
  if (target === 'mongodb') {
    const used = new Set();
    for (const table of tables) {
      if (['_modernize_checkpoint','__proto__','constructor','prototype'].includes(table.name) ||
          table.fields.some(f=>['__proto__','constructor','prototype'].includes(f.name)))
        block(table.source,'Reserved document or collection name');
      const embed = Object.hasOwn(overrides,table.source) ? overrides[table.source].embed : undefined;
      if (embed === undefined) continue;
      checkKeys(embed,['foreignKey','as','maxItems']);
      const fk = relationships.find(r=>r.child===table.name && r.source===embed.foreignKey);
      const parent = tables.find(t=>t.name===fk?.parent);
      const key = JSON.stringify([fk?.parent,embed.as]);
      if (!fk || !parent || !/^[A-Za-z][A-Za-z0-9_]*$/.test(embed.as || '') ||
          typeof embed.as !== 'string' || ['constructor','prototype'].includes(embed.as) ||
          parent.fields.some(f=>f.name===embed.as) || used.has(key) ||
          !Number.isInteger(embed.maxItems) || embed.maxItems<1 || embed.maxItems>10000) {
        block(table.source,'Specify a declared foreign key, a new field and maxItems from 1 to 10000');
        continue;
      }
      used.add(key);
      Object.assign(fk,{strategy:'embed',as:embed.as,maxItems:embed.maxItems});
      review(table.source,'Confirm embedding limits and non-null parent keys');
    }
    const parents = new Map(relationships.filter(r=>r.strategy==='embed').map(r=>[r.child,r.parent]));
    for (const table of tables) {
      let current = table.name;
      const seen = new Set();
      while (parents.has(current)) {
        if (seen.has(current) || seen.size >= 20) {
          block(table.source,'Cyclic or excessively deep embedding');
          break;
        }
        seen.add(current);
        current = parents.get(current);
      }
    }
  }
  // Naming conventions can suggest relationships but must never create constraints.
  const suggestions = [];
  for (const table of tables) {
    for (const field of table.fields) {
      const key = normalize(field.source);
      if (/^(is|has)_/.test(key) && field.transform !== 'strict_boolean') {
        suggestions.push({table:table.source,field:field.source,conversion:'boolean',basis:'flag name'});
        review(table.source+'.'+field.source,'Check the flag encoding before choosing boolean conversion');
      }
      if (!key.endsWith('_id') || relationships.some(r=>r.child===table.name && r.columns.includes(field.name))) continue;
      const stem = key.slice(0,-3);
      const candidates = tables.filter(t=>[stem,stem+'s'].includes(normalize(t.source)) &&
        t.keys.some(k=>k.kind==='primary' && k.columns.length===1));
      if (candidates.length === 1) {
        const parent = candidates[0];
        suggestions.push({table:table.source,field:field.source,parent:parent.source,
          parentKey:parent.keys.find(k=>k.kind==='primary').columns[0],basis:'name only'});
        review(table.source+'.'+field.source,'Confirm possible reference to '+parent.source);
      }
    }
  }
  const pending = new Set(tables.map(t=>t.name)), loadOrder = [];
  while (pending.size) {
    const ready = [...pending].filter(n=>!relationships.some(r=>r.child===n && pending.has(r.parent)));
    if (!ready.length) {
      review('relationships','Cycle or dependent tables. Load remaining tables before enforcing references');
      loadOrder.push(...pending);
      break;
    }
    for (const n of ready) { pending.delete(n); loadOrder.push(n); }
  }
  for (const item of [...snapshot.objects.filter(o=>/view/i.test(o.type)),...(snapshot.logic || [])])
    review(item.name,'Manually convert ' + item.type);
  const status = findings.some(f=>f.severity==='BLOCK') ? 'BLOCK' : findings.length ? 'REVIEW' : 'DRAFT';
  return {target,status,tables,relationships,suggestions,loadOrder,findings,
    steps:['Review mappings, indexes, defaults, triggers and omitted objects','Create staging schema',
      'Load in dependency order','Validate references and apply constraints','Reconcile keys, counts and business totals',
      'Rehearse rollback before requesting cutover approval']};
}

function render(result) {
  if (result.status === 'BLOCK') return null;
  if (result.target === 'mongodb') {
    const edges = result.relationships.filter(r=>r.strategy==='embed');
    function schema(t) {
      const required = t.fields.filter(f=>!f.nullable).map(f=>f.name);
      const properties = Object.fromEntries(t.fields.map(f=>[f.name,{bsonType:f.nullable ? [f.type,'null'] : f.type}]));
      for (const edge of edges.filter(r=>r.parent===t.name)) {
        const child = schema(result.tables.find(item=>item.name===edge.child));
        properties[edge.as] = edge.cardinality==='one-to-one' ? child :
          {bsonType:'array',maxItems:edge.maxItems,items:child};
        if (edge.cardinality!=='one-to-one') required.push(edge.as);
      }
      return {bsonType:'object',required,properties};
    }
    return result.tables.filter(t=>!edges.some(r=>r.child===t.name)).map(t=>({
      collection:t.name,validator:{$jsonSchema:schema(t)},
      uniqueIndexes:t.keys.filter(k=>k.columns[0]!=='_id').map(k=>k.columns)
    }));
  }
  const sql = ['-- Review in a fresh staging schema. Apply foreign keys after loading.'];
  for (const t of result.tables) {
    const rows = t.fields.map(f=>quote(f.name)+' '+f.type+(f.nullable?'':' NOT NULL'));
    for (const k of t.keys) rows.push((k.kind==='primary'?'PRIMARY KEY':'UNIQUE')+' ('+list(k.columns)+')');
    sql.push('CREATE TABLE '+quote(t.name)+' (\n  '+rows.join(',\n  ')+'\n);');
  }
  for (const r of result.relationships) sql.push('ALTER TABLE '+quote(r.child)+' ADD FOREIGN KEY ('+
    list(r.columns)+') REFERENCES '+quote(r.parent)+' ('+list(r.references)+');');
  return sql.join('\n\n')+'\n';
}
module.exports = {conversion,plan,render};
