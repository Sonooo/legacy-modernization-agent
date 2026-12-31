const {isDeepStrictEqual} = require('node:util');
const {relational} = require('./database.cjs');
const quote = value => '"' + value.replaceAll('"','""') + '"';

function projection(field) {
  const name = quote(field.source);
  if (field.sourceType === 'date') return "to_char("+name+", 'YYYY-MM-DD')";
  if (field.sourceType.startsWith('timestamp')) {
    const zone = field.sourceType.includes('with time zone');
    return 'to_char('+name+", 'YYYY-MM-DD\"T\"HH24:MI:SS.US"+(zone?'"Z"':'')+"')";
  }
  return name;
}

async function openPostgres(uri,report,driver=require('pg')) {
  if (!/^postgres(ql)?:\/\//i.test(uri) || !new URL(uri).hostname) throw Error('Invalid database URI');
  const db = new driver.Client({connectionString:uri,connectionTimeoutMillis:10000,statement_timeout:60000});
  const query = async(text,values=[]) => (await db.query({text,values,rowMode:'array'})).rows;
  try {
    await db.connect();
    await db.query('BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY');
    await db.query("SET LOCAL TIME ZONE 'UTC'");
    const [[database,user,snapshot]] = await query('SELECT current_database(),current_user,txid_current_snapshot()::text');
    const schema = report.schema;
    const catalog = await relational(query,{engine:'postgres',schema,action:'inspect'});
    const shape = objects => objects.map(({name,type,columns,keys})=>({name,type,keys,
      columns:columns.map(({profile,...field})=>field)}));
    if (!isDeepStrictEqual(shape(catalog.objects),shape(report.objects))) throw Error('Source schema changed');
    return {
      identity:JSON.stringify([db.host,db.port,database,user,schema]),scn:snapshot,
      close:()=>db.end(),
      async *batches(table,_snapshot,skip,size) {
        if (skip || !Number.isInteger(size) || size<1 || size>1000) throw Error('Invalid read window');
        const primary = table.keys.find(k=>k.kind==='primary');
        const order = primary.columns.map(n=>quote(table.fields.find(f=>f.name===n).source));
        await db.query('DECLARE source_rows NO SCROLL CURSOR FOR SELECT '+table.fields.map(projection).join(', ')+
          ' FROM '+quote(schema)+'.'+quote(table.source)+' ORDER BY '+order.join(', '));
        try {
          for (;;) {
            const rows = await query('FETCH FORWARD '+size+' FROM source_rows');
            if (!rows.length) break;
            yield rows.map(row=>Object.fromEntries(table.fields.map((f,i)=>[f.source,
              typeof row[i]==='string' && f.sourceType.startsWith('timestamp') ?
                row[i].replace(/(\.\d{3})000(Z?)$/,'$1$2') : row[i]])));
          }
        } finally { await db.query('CLOSE source_rows'); }
      }
    };
  } catch (error) {await db.end();throw error;}
}
module.exports = {openPostgres};
