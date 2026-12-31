// File-backed temporary spool. Source rows and relationship indexes are discarded on close.
const {createHash} = require('node:crypto');
const {BSON,Long,Decimal128,Double,ObjectId} = require('mongodb');
const {preview} = require('./transforms.cjs');

function document(plan,table,row) {
  const values = preview(plan,table.source,row);
  for (const f of table.fields) {
    const value = values[f.name];
    if (value === null) continue;
    switch (f.type) {
      case 'long': values[f.name] = Long.fromString(value.$numberLong); break;
      case 'decimal': values[f.name] = Decimal128.fromString(value.$numberDecimal); break;
      case 'double': values[f.name] = new Double(value); break;
      case 'date': values[f.name] = new Date(value.$date); break;
      case 'objectId': values[f.name] = new ObjectId(value.$oid); break;
    }
  }
  if (!Object.hasOwn(values,'_id')) {
    const key = table.keys.find(k=>k.kind==='primary');
    values._id = Object.fromEntries(key.columns.map(n=>[n,values[n]]));
  }
  return {_id:values._id,...values};
}

function tuple(doc,columns) {
  const parts = columns.map(n=>doc[n]);
  if (parts.some(v=>v==null)) return null;
  return JSON.stringify(parts.map(v=>v instanceof Decimal128 ?
    v.toString().replace(/(\.\d*?)0+$/,'$1').replace(/\.$/,'') : BSON.EJSON.stringify(v,{relaxed:false})));
}

async function spool(source,plan,run) {
  const {DatabaseSync} = require('node:sqlite');
  const db = new DatabaseSync('');
  try {
    db.exec('CREATE TABLE docs (t TEXT, pos INTEGER, doc BLOB, PRIMARY KEY(t,pos));'+
      'CREATE TABLE parents (edge INTEGER, key TEXT, pos INTEGER, PRIMARY KEY(edge,key));'+
      'CREATE TABLE children (edge INTEGER, key TEXT, pos INTEGER, PRIMARY KEY(edge,key,pos)); BEGIN');
    const insert = db.prepare('INSERT INTO docs VALUES (?,?,?)');
    const parent = db.prepare('INSERT INTO parents VALUES (?,?,?)');
    const child = db.prepare('INSERT INTO children VALUES (?,?,?)');
    const digest = createHash('sha256');
    const counts = {};
    const edges = plan.relationships;
    for (const t of plan.tables) {
      let pos = 0;
      digest.update(JSON.stringify(t.name));
      for await (const batch of source.batches(t,run.scn,0,run.size)) {
        for (const row of batch) {
          const doc = document(plan,t,row);
          const raw = BSON.serialize(doc);
          digest.update(raw);
          insert.run(t.name,pos,raw);
          for (const [i,edge] of edges.entries()) {
            if (edge.parent===t.name) {
              const key = tuple(doc,edge.references);
              if (key!==null) parent.run(i,key,pos);
            }
            if (edge.child===t.name) {
              const key = tuple(doc,edge.columns);
              if (key!==null) child.run(i,key,pos);
              else if (edge.strategy==='embed') throw Error('Embedded row has no parent key');
            }
          }
          pos++;
        }
      }
      counts[t.name] = pos;
    }
    db.exec('COMMIT');
    if (db.prepare('SELECT 1 FROM children c LEFT JOIN parents p USING(edge,key) WHERE p.pos IS NULL LIMIT 1').get())
      throw Error('Orphaned reference');
    const one = db.prepare('SELECT doc FROM docs WHERE t=? AND pos=?');
    function assemble(name,pos) {
      const doc = BSON.deserialize(one.get(name,pos).doc,{promoteValues:false});
      for (const [i,edge] of edges.entries()) {
        if (edge.strategy!=='embed' || edge.parent!==name) continue;
        const key = tuple(doc,edge.references);
        const matches = db.prepare('SELECT pos FROM children WHERE edge=? AND key=? ORDER BY pos LIMIT ?')
          .all(i,key,edge.maxItems+1);
        const single = edge.cardinality==='one-to-one';
        if (matches.length>(single ? 1 : edge.maxItems)) throw Error('Embedding limit exceeded');
        if (!single) doc[edge.as] = [];
        let bytes = BSON.calculateObjectSize(doc);
        for (const match of matches) {
          const item = assemble(edge.child,match.pos);
          bytes += BSON.calculateObjectSize(item);
          if (bytes>16777216) throw Error('Oversized document');
          if (single) doc[edge.as] = item;
          else doc[edge.as].push(item);
        }
      }
      if (BSON.calculateObjectSize(doc)>16777216) throw Error('Oversized document');
      return doc;
    }
    return {digest:digest.digest('hex'),counts,close:()=>db.close(),
      *batches(name,start=0) {
        let batch=[],bytes=0;
        for (let i=start;i<counts[name];i++) {
          const doc = assemble(name,i);
          const length = BSON.calculateObjectSize(doc);
          if (batch.length && (batch.length>=run.size || bytes+length>12000000)) {
            yield batch;
            batch=[];bytes=0;
          }
          batch.push(doc);
          bytes+=length;
        }
        if (batch.length) yield batch;
      }};
  } catch (error) { db.close();throw error; }
}

module.exports = {spool,document};
