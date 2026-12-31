// Read-only database adapters. All identifiers come from the catalog, never SQL fragments.
const quote = name => '"' + name.replaceAll('"','""') + '"';

const catalogs = {
  postgres: {
    objects: "SELECT table_name, table_type FROM information_schema.tables WHERE table_schema=$1 ORDER BY table_name",
    columns: "SELECT table_name,column_name,data_type,is_nullable,numeric_precision,numeric_scale,character_maximum_length FROM information_schema.columns WHERE table_schema=$1 ORDER BY table_name,ordinal_position",
    keys: 'SELECT t.relname,c.conname,c.contype,a.attname,f.relname,b.attname,r.nspname FROM pg_constraint c ' +
      'JOIN pg_class t ON t.oid=c.conrelid JOIN pg_namespace n ON n.oid=t.relnamespace ' +
      'JOIN LATERAL unnest(c.conkey) WITH ORDINALITY k(num,pos) ON true ' +
      'JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.num LEFT JOIN pg_class f ON f.oid=c.confrelid ' +
      'LEFT JOIN pg_namespace r ON r.oid=f.relnamespace ' +
      'LEFT JOIN pg_attribute b ON b.attrelid=f.oid AND b.attnum=c.confkey[k.pos::int] ' +
      "WHERE n.nspname=$1 AND c.contype IN ('p','u','f') ORDER BY t.relname,c.conname,k.pos",
    indexes: 'SELECT tablename,indexname FROM pg_indexes WHERE schemaname=$1 ORDER BY tablename,indexname',
    logic: "SELECT DISTINCT event_object_table,trigger_name,'TRIGGER' FROM information_schema.triggers WHERE trigger_schema=$1 " +
      'UNION ALL SELECT NULL,routine_name,routine_type FROM information_schema.routines WHERE routine_schema=$1 ' +
      "UNION ALL SELECT NULL,sequence_name,'SEQUENCE' FROM information_schema.sequences WHERE sequence_schema=$1"
  },
  oracle: {
    objects: "SELECT table_name,'TABLE' FROM all_tables WHERE owner=:1 UNION ALL SELECT view_name,'VIEW' FROM all_views WHERE owner=:2 ORDER BY 1",
    columns: 'SELECT table_name,column_name,data_type,nullable,data_precision,data_scale,char_length FROM all_tab_columns WHERE owner=:1 ORDER BY table_name,column_id',
    keys: 'SELECT c.table_name,c.constraint_name,c.constraint_type,k.column_name,f.table_name,b.column_name,c.r_owner FROM all_constraints c ' +
      'JOIN all_cons_columns k ON k.owner=c.owner AND k.constraint_name=c.constraint_name ' +
      'LEFT JOIN all_constraints f ON f.owner=c.r_owner AND f.constraint_name=c.r_constraint_name ' +
      'LEFT JOIN all_cons_columns b ON b.owner=f.owner AND b.constraint_name=f.constraint_name AND b.position=k.position ' +
      "WHERE c.owner=:1 AND c.constraint_type IN ('P','U','R') ORDER BY c.table_name,c.constraint_name,k.position",
    indexes: 'SELECT table_name,index_name FROM all_indexes WHERE table_owner=:1 ORDER BY table_name,index_name',
    logic: "SELECT NULL,object_name,object_type FROM all_objects WHERE owner=:1 AND object_type IN ('TRIGGER','FUNCTION','PROCEDURE','PACKAGE','SEQUENCE','MATERIALIZED VIEW')"
  }
};

async function relational(query, options) {
  const {engine,schema,limit,action} = options;
  const oracle = engine === 'oracle';
  await query(oracle ? 'SELECT 1 FROM dual' : 'SELECT 1',[]);
  if (action === 'check') return {};
  const catalog = catalogs[engine];
  const read = key => query(catalog[key],oracle && key === 'objects' ? [schema,schema] : [schema]);
  const tables = new Map();
  for (const [name,type] of await read('objects')) {
    tables.set(name,{name,type,columns:[],keys:[],indexes:[]});
  }
  for (const [name,column,type,nullable,precision,scale,length] of await read('columns')) {
    tables.get(name)?.columns.push({name:column,type,nullable:['Y','YES'].includes(nullable),precision,scale,length});
  }
  for (const [name,id,kind,column,reference,parentColumn,parentSchema] of await read('keys')) {
    const table = tables.get(name);
    if (!table) continue;
    let key = table.keys.find(k => k.name === id);
    if (!key) {
      key = {name:id,kind:({P:'primary',U:'unique',R:'foreign',F:'foreign'})[kind.toUpperCase()],columns:[],reference};
      table.keys.push(key);
    }
    key.columns.push(column);
    if (key.kind === 'foreign') {
      key.referenceSchema = parentSchema;
      (key.referenceColumns ??= []).push(parentColumn);
    }
  }
  for (const [name,index] of await read('indexes')) tables.get(name)?.indexes.push(index);
  const logic = (await read('logic')).map(([table,name,type]) => ({table,name,type}));
  for (const obj of tables.values()) {
    if (action === 'inspect' || obj.type.includes('VIEW')) continue;
    const columns = obj.columns.filter(c => !/LOB|LONG|RAW|XML|BYTEA|USER-DEFINED|ARRAY|JSON|BFILE|GEOMETRY/i.test(c.type));
    obj.skipped = obj.columns.filter(c => !columns.includes(c)).map(c => c.name);
    if (!columns.length) continue;
    const sql = 'SELECT ' + columns.map(c => quote(c.name)).join(',') +
      ' FROM ' + quote(schema) + '.' + quote(obj.name) + (oracle ? ' WHERE ROWNUM <= :1' : ' LIMIT $1');
    const rows = await query(sql,[limit+1]);
    obj.truncated = rows.length > limit;
    obj.sampled = Math.min(limit,rows.length);
    for (const [i,column] of columns.entries()) {
      column.profile = metrics(rows.slice(0,limit).map(row => row[i]));
    }
  }
  return {objects:[...tables.values()],logic};
}

function metrics(values) {
  const filled = values.filter(v => v !== null && v !== undefined);
  const strings = filled.filter(v => typeof v === 'string');
  return {nulls:values.filter(v => v === null).length,missing:values.filter(v => v === undefined).length,
    blank:strings.filter(s => !s.trim()).length,
    distinct:new Set(filled.map(v => typeof v + ':' + JSON.stringify(v))).size,
    maxLength:strings.length ? Math.max(...strings.map(s => s.length)) : null};
}

function bsonType(value) {
  if (value === null || value === undefined) return null;
  if (value instanceof Date) return 'date';
  if (Array.isArray(value)) return 'array';
  if (typeof value === 'object' && typeof value._bsontype === 'string' &&
      !Object.hasOwn(value,'_bsontype')) return value._bsontype;
  return typeof value;
}

async function mongo(db,{action,limit}) {
  await db.command({ping:1});
  if (action === 'check') return {};
  const objects = [];
  for (const info of await db.listCollections({},{nameOnly:true}).toArray()) {
    if (info.name.startsWith('system.')) continue;
    const obj = {name:info.name,type:info.type,columns:[],indexes:[]};
    objects.push(obj);
    if (info.type === 'view') continue;
    const collection = db.collection(info.name);
    obj.indexes = (await collection.listIndexes().toArray()).map(index => ({
      name:index.name,fields:Object.keys(index.key),unique:!!index.unique || index.name === '_id_'
    }));
    const rows = await collection.find({},{maxTimeMS:15000}).limit(limit+1).toArray();
    obj.sampled = Math.min(limit,rows.length);
    obj.truncated = rows.length > limit;
    rows.length = obj.sampled;
    for (const name of new Set(rows.flatMap(row => Object.keys(row)))) {
      const values = rows.map(row => Object.hasOwn(row,name) ? row[name] : undefined);
      const types = [...new Set(values.map(bsonType).filter(Boolean))].sort();
      const column = {name,types};
      if (action !== 'inspect') column.profile = metrics(values);
      obj.columns.push(column);
    }
  }
  return {objects,logic:[]};
}

async function connect(options, secret, driver) {
  const {engine} = options;
  if (engine === 'mongodb') {
    if (!/^mongodb(\+srv)?:\/\//i.test(secret)) throw Error('Expected MongoDB URI');
    const {MongoClient} = driver || require('mongodb');
    const client = new MongoClient(secret,{serverSelectionTimeoutMS:10000,socketTimeoutMS:20000});
    try { return await mongo(client.db(options.database),options); }
    finally { await client.close(); }
  }
  if (engine === 'postgres') {
    if (!/^postgres(ql)?:\/\//i.test(secret) || !new URL(secret).hostname) throw Error('Expected PostgreSQL URI');
    const {Client} = driver || require('pg');
    const client = new Client({connectionString:secret,connectionTimeoutMillis:10000,statement_timeout:15000});
    try {
      await client.connect();
      await client.query('BEGIN READ ONLY');
      return await relational(async (text,values) => (await client.query({text,values,rowMode:'array'})).rows,options);
    } finally { await client.end(); }
  }
  if (engine !== 'oracle') throw Error('Unsupported database');
  const oracle = driver || require('oracledb');
  const {user,password,connectString} = JSON.parse(secret);
  if (![user,password,connectString].every(x => typeof x === 'string' && x)) throw Error('Missing credentials');
  const connection = await oracle.getConnection({user,password,connectString});
  try {
    connection.callTimeout = 15000;
    await connection.execute('SET TRANSACTION READ ONLY');
    return await relational(async (sql,binds) => (await connection.execute(sql,binds,{
      outFormat:oracle.OUT_FORMAT_ARRAY,
      fetchTypeHandler:meta => meta.dbType === oracle.DB_TYPE_NUMBER && sql.includes('ROWNUM')
        ? {type:oracle.STRING} : undefined
    })).rows,options);
  } finally { await connection.close(); }
}

module.exports = {connect, relational, mongo};
