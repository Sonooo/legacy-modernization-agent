// Oracle Flashback Query keeps every extraction and verification pass on one SCN.
const {relational} = require('./database.cjs');
const {classifyOracleCdcError} = require('./postgres-cdc.cjs');
const {isDeepStrictEqual} = require('node:util');
const quote = s => '"' + s.replaceAll('"','""') + '"';

function projection(field) {
  const name = quote(field.source);
  if (field.sourceType === 'DATE') return "TO_CHAR("+name+", 'YYYY-MM-DD\"T\"HH24:MI:SS')";
  if (/^TIMESTAMP/.test(field.sourceType)) {
    const zoned = /WITH (LOCAL )?TIME ZONE/.test(field.sourceType);
    return 'TO_CHAR('+(zoned ? 'SYS_EXTRACT_UTC('+name+')' : name)+
      ", 'YYYY-MM-DD\"T\"HH24:MI:SS.FF9"+(zoned ? '"Z"' : '')+"')";
  }
  return name;
}

function extraction(table,schema) {
  const key = table.keys.find(k=>k.kind === 'primary');
  const columns = key.columns.map(k=>quote(table.fields.find(f=>f.name===k).source));
  return 'SELECT '+table.fields.map(projection).join(', ')+' FROM '+quote(schema)+'.'+quote(table.source)+
    ' AS OF SCN :scn ORDER BY '+columns.join(', ')+' OFFSET :skip ROWS';
}

async function openOracle(secret,report,driver=require('oracledb')) {
  const {user,password,connectString} = JSON.parse(secret);
  if (![user,password,connectString].every(v=>typeof v === 'string' && v)) throw Error('Invalid Oracle settings');
  const db = await driver.getConnection({user,password,connectString});
  try {
    db.callTimeout = 60000;
    const query = async (text,values=[]) => (await db.execute(text,values,{outFormat:driver.OUT_FORMAT_ARRAY})).rows;
    await db.execute('SET TRANSACTION READ ONLY');
    const [[database,container,scn]] = await query("SELECT SYS_CONTEXT('USERENV','DB_UNIQUE_NAME'), "+
      "SYS_CONTEXT('USERENV','CON_NAME'), TO_CHAR(DBMS_FLASHBACK.GET_SYSTEM_CHANGE_NUMBER) FROM dual");
    if (!database || !/^\d+$/.test(scn)) throw Error('Snapshot unavailable');
    const catalog = await relational(query,{engine:'oracle',schema:report.schema,action:'inspect'});
    const shape = objects => objects.map(({name,type,columns,keys})=>({name,type,
      columns:columns.map(({profile,...col})=>col),keys}));
    if (!isDeepStrictEqual(shape(catalog.objects),shape(report.objects))) throw Error('Oracle schema changed');
    return {
      identity:JSON.stringify([database,container,user,connectString,report.schema]),scn,
      close:()=>db.close(),
      async *batches(table,snapshot,skip,size) {
        const {resultSet} = await db.execute(extraction(table,report.schema),
          {scn:snapshot,skip},{resultSet:true,outFormat:driver.OUT_FORMAT_ARRAY,fetchArraySize:size,
            fetchTypeHandler:meta=>meta.dbType===driver.DB_TYPE_NUMBER ? {type:driver.STRING} : undefined});
        try {
          for (;;) {
            const rows = await resultSet.getRows(size);
            if (!rows.length) break;
            yield rows.map(row=>Object.fromEntries(table.fields.map((field,i)=>{
              let value = row[i];
              if (value != null && /^TIMESTAMP/.test(field.sourceType)) {
                if (/\.\d{6}\d*[1-9]\d*Z?$/.test(value)) throw Error('Timestamp exceeds microsecond precision');
                value = value.replace(/(\.\d{6})000(Z?)$/,'$1$2');
              }
              return [field.source,value];
            })));
          }
        } finally { await resultSet.close(); }
      }
    };
  } catch (error) {
    await db.close();
    const info = classifyOracleCdcError(error);
    if (info.reason !== 'capture_error')
      throw Error(info.code + ' (' + info.reason + '): ' + info.hint, {cause:error});
    throw error;
  }
}

module.exports = {openOracle,extraction};
