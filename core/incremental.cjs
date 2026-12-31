// P14 Incremental data synchronization for PostgreSQL and MongoDB staging targets.
const {createHash} = require('node:crypto');
const {isDeepStrictEqual} = require('node:util');
const {BSON, Decimal128} = require('mongodb');
const {preview} = require('./transforms.cjs');
const {document} = require('./documents.cjs');
const {compareLsn, parsePgLogicalMessage} = require('./postgres-cdc.cjs');

const quote = value => '"' + value.replaceAll('"', '""') + '"';
const list = names => names.map(quote).join(', ');
const syncMetadata = '_modernize_sync_checkpoint';
const MAX_DEDUP_KEYS = 50000;
const MAX_DOC_BYTES = 16777216;

function schemaDigest(plan) {
  const canonical = plan.tables.map(t => ({
    source:t.source,
    name:t.name,
    keys:t.keys,
    fields:t.fields.map(f => ({source:f.source, name:f.name, type:f.type, nullable:f.nullable, transform:f.transform}))
  }));
  return createHash('sha256').update(JSON.stringify(canonical)).digest('hex');
}

function comparePosition(a, b) {
  if (a === null || a === undefined) return b === null || b === undefined ? 0 : -1;
  if (b === null || b === undefined) return 1;
  const sa = String(a), sb = String(b);
  if (/^[0-9A-Fa-f]+\/[0-9A-Fa-f]+$/.test(sa) && /^[0-9A-Fa-f]+\/[0-9A-Fa-f]+$/.test(sb))
    return compareLsn(sa, sb);
  if (/^\d+$/.test(sa) && /^\d+$/.test(sb)) {
    const ba = BigInt(sa), bb = BigInt(sb);
    return ba < bb ? -1 : ba > bb ? 1 : 0;
  }
  return sa < sb ? -1 : sa > sb ? 1 : 0;
}

function eventKey(txId, commitPos, ev, index) {
  if (ev.eventId) return ev.eventId;
  const payload = JSON.stringify([txId, commitPos, ev.lsn, ev.kind, ev.table, index]);
  return createHash('sha256').update(payload).digest('hex').slice(0, 24);
}

function emptyMetrics() {
  return {
    inserted:0, updated:0, deleted:0, pkChanges:0, rebuiltParents:0,
    applied:0, deduplicated:0, retries:0, lagMs:0, eventsPerSec:0
  };
}

function createSyncState(run, info) {
  return {
    runId:run.id,
    binding:run.binding,
    sourceIdentity:info.sourceIdentity,
    schemaDigest:info.schemaDigest,
    lastPosition:info.position ?? null,
    dedupKeys:[],
    metrics:emptyMetrics(),
    paused:false,
    pauseReason:null,
    resnapshotRequired:false,
    updatedAt:new Date().toISOString()
  };
}

function recordDedupKey(state, key) {
  state.dedupKeys.push(key);
  if (state.dedupKeys.length > MAX_DEDUP_KEYS)
    state.dedupKeys.splice(0, state.dedupKeys.length - MAX_DEDUP_KEYS);
}

function tupleKey(doc, columns) {
  const parts = columns.map(n => doc[n]);
  if (parts.some(v => v === null || v === undefined)) return null;
  return JSON.stringify(parts.map(v => v instanceof Decimal128
    ? v.toString().replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '')
    : BSON.EJSON.stringify(v, {relaxed:false})));
}

function bsonIdentity(doc) {
  return BSON.serialize({_id:doc._id}).toString('base64');
}

function compareBsonValues(a, b) {
  const sa = BSON.serialize({v:a}), sb = BSON.serialize({v:b});
  return sa.compare(sb);
}

function sortEmbedded(items, pkColumns) {
  items.sort((left, right) => {
    for (const col of pkColumns) {
      const cmp = compareBsonValues(left[col], right[col]);
      if (cmp !== 0) return cmp;
    }
    return 0;
  });
}

// Collect only committed transactions in commit order. Partial transactions stay uncommitted.
function collectCommittedTransactions(rawMessages) {
  const pending = new Map();
  const committed = [];
  for (const raw of rawMessages) {
    const msg = parsePgLogicalMessage(raw);
    if (msg.kind === 'begin') {
      pending.set(msg.txId, []);
    } else if (msg.kind === 'commit') {
      const events = pending.get(msg.txId);
      if (!events) continue;
      pending.delete(msg.txId);
      committed.push({
        txId:msg.txId,
        commitLsn:msg.commitLsn,
        committedAt:msg.committedAt,
        events
      });
    } else {
      if (!pending.has(msg.txId)) pending.set(msg.txId, []);
      pending.get(msg.txId).push(msg);
    }
  }
  committed.sort((a, b) => comparePosition(a.commitLsn, b.commitLsn));
  return {committed, uncommittedTxCount:pending.size};
}

function rowPk(table, values) {
  const pk = table.keys.find(k => k.kind === 'primary');
  return Object.fromEntries(pk.columns.map(col => [col, values[col]]));
}

function tableBySource(plan, sourceName) {
  const table = plan.tables.find(t => t.source === sourceName || t.name === sourceName);
  if (!table) throw Error('Unknown table in sync event: ' + sourceName);
  return table;
}

function validateEventSchema(ev, expectedDigest) {
  if (ev.schemaDigest && ev.schemaDigest !== expectedDigest) return false;
  return true;
}

async function pgTransaction(db, action) {
  await db.query('BEGIN');
  try {
    await db.query("SET LOCAL lock_timeout='5s'");
    const value = await action();
    await db.query('COMMIT');
    return value;
  } catch (error) {
    await db.query('ROLLBACK').catch(() => {});
    throw error;
  }
}

async function initPgSyncCheckpoint(db, schema, run, info) {
  const marker = quote(schema) + '.' + quote(syncMetadata);
  const initial = createSyncState(run, info);
  await pgTransaction(db, async () => {
    await db.query('CREATE TABLE IF NOT EXISTS ' + marker + ' (state jsonb NOT NULL)');
    const existing = (await db.query('SELECT state FROM ' + marker)).rows;
    if (!existing.length)
      await db.query('INSERT INTO ' + marker + ' VALUES ($1::jsonb)', [JSON.stringify(initial)]);
  });
  return initial;
}

async function applyPgSingleEvent(db, schema, plan, ev) {
  const table = tableBySource(plan, ev.table);
  const target = quote(schema) + '.' + quote(table.name);
  const pkCols = table.keys.find(k => k.kind === 'primary').columns;
  const wherePk = values => {
    const params = pkCols.map(col => values[col]);
    const clause = pkCols.map((c, i) => quote(c) + '=$' + (i + 1) + '::' + table.fields.find(f => f.name === c).type).join(' AND ');
    return {clause, params};
  };
  if (ev.kind === 'insert') {
    const after = preview(plan, table.source, ev.after);
    const params = [];
    const placeholders = table.fields.map(f => {
      params.push(after[f.name]);
      return '$' + params.length + '::' + f.type;
    }).join(', ');
    await db.query('INSERT INTO ' + target + ' (' + list(table.fields.map(f => f.name)) + ') VALUES (' + placeholders + ')', params);
    return {op:'inserted', pkChanged:false};
  }
  const projectPk = rawRow => Object.fromEntries(pkCols.map(colName => {
    const field = table.fields.find(f => f.name === colName);
    const rawVal = Object.hasOwn(rawRow, field.source) ? rawRow[field.source] : rawRow[colName];
    return [colName, preview({...plan, tables:[{...table, fields:[field], keys:[{kind:'primary', columns:[colName]}]}]}, table.source, {[field.source]:rawVal})[colName]];
  }));
  if (ev.kind === 'delete') {
    const {clause, params} = wherePk(projectPk(ev.before));
    await db.query('DELETE FROM ' + target + ' WHERE ' + clause, params);
    return {op:'deleted', pkChanged:false};
  }
  const after = preview(plan, table.source, ev.after);
  const newPk = rowPk(table, after);
  const oldPk = ev.before ? projectPk(ev.before) : newPk;
  const pkChanged = !isDeepStrictEqual(oldPk, newPk);
  if (pkChanged) {
    const {clause, params} = wherePk(oldPk);
    await db.query('DELETE FROM ' + target + ' WHERE ' + clause, params);
    const insParams = [];
    const placeholders = table.fields.map(f => {
      insParams.push(after[f.name]);
      return '$' + insParams.length + '::' + f.type;
    }).join(', ');
    await db.query('INSERT INTO ' + target + ' (' + list(table.fields.map(f => f.name)) + ') VALUES (' + placeholders + ')', insParams);
    return {op:'updated', pkChanged:true};
  }
  const params = [];
  const setters = table.fields.map(f => {
    params.push(after[f.name]);
    return quote(f.name) + '=$' + params.length + '::' + f.type;
  }).join(', ');
  const where = pkCols.map(col => {
    params.push(newPk[col]);
    return quote(col) + '=$' + params.length + '::' + table.fields.find(f => f.name === col).type;
  }).join(' AND ');
  await db.query('UPDATE ' + target + ' SET ' + setters + ' WHERE ' + where, params);
  return {op:'updated', pkChanged:false};
}

async function applyPgChanges(db, plan, run, source, options = {}) {
  if (!/^[a-f0-9]{32}$/.test(run.id) || !/^[a-f0-9]{64}$/.test(run.binding)) throw Error('Invalid run');
  const schema = 'modernize_' + run.id;
  const marker = quote(schema) + '.' + quote(syncMetadata);
  const expectedSchema = schemaDigest(plan);
  const startedAt = Date.now();
  await initPgSyncCheckpoint(db, schema, run, {
    sourceIdentity:source.identity,
    schemaDigest:expectedSchema,
    position:options.startPosition ?? source.position ?? run.scn ?? null
  });
  const pause = async (reason, resnapshotRequired = false) => pgTransaction(db, async () => {
    const state = (await db.query('SELECT state FROM ' + marker + ' FOR UPDATE')).rows[0].state;
    if (state.binding !== run.binding) throw Error('Sync ownership mismatch');
    state.paused = true;
    state.pauseReason = reason;
    state.resnapshotRequired = resnapshotRequired;
    state.updatedAt = new Date().toISOString();
    await db.query('UPDATE ' + marker + ' SET state=$1::jsonb', [JSON.stringify(state)]);
    return {status:'PAUSED', reason, resnapshotRequired, metrics:state.metrics, lastPosition:state.lastPosition};
  });

  if (source.expired) return pause('log_expired', true);
  if (source.schemaDigest && source.schemaDigest !== expectedSchema) return pause('schema_drift', true);

  const raw = [];
  for await (const msg of source.messages()) raw.push(msg);
  const {committed, uncommittedTxCount} = collectCommittedTransactions(raw);

  // Check schema drift before mutating any rows.
  for (const tx of committed) {
    if (tx.events.some(ev => !validateEventSchema(ev, expectedSchema)))
      return pause('schema_drift', true);
  }

  let appliedInRun = 0;
  const maxRetries = Number.isInteger(options.maxRetries) ? Math.max(0, options.maxRetries) : 0;
  for (const tx of committed) {
    let outcome;
    for (let attempt = 0; ; attempt++) {
      try {
        outcome = await pgTransaction(db, async () => {
          const state = (await db.query('SELECT state FROM ' + marker + ' FOR UPDATE')).rows[0].state;
          if (state.binding !== run.binding) throw Error('Sync ownership mismatch');
          if (state.sourceIdentity && source.identity && state.sourceIdentity !== source.identity)
            throw Error('Source identity mismatch');
          if (state.schemaDigest !== expectedSchema) return {paused:'schema_drift'};
          const seen = new Set(state.dedupKeys);
          let txApplied = 0;
          let txDedup = 0;
          const beforePos = state.lastPosition;
          for (const [idx, ev] of tx.events.entries()) {
            const key = eventKey(tx.txId, tx.commitLsn, ev, idx);
            if (seen.has(key) || (beforePos !== null && comparePosition(tx.commitLsn, beforePos) <= 0)) {
              state.metrics.deduplicated++;
              txDedup++;
              continue;
            }
            const res = await applyPgSingleEvent(db, schema, plan, ev);
            state.metrics[res.op]++;
            if (res.pkChanged) state.metrics.pkChanges++;
            state.metrics.applied++;
            recordDedupKey(state, key);
            seen.add(key);
            txApplied++;
            if (options.onEvent) options.onEvent({txId:tx.txId, lsn:ev.lsn, kind:ev.kind, applied:state.metrics.applied});
          }
          if (beforePos === null || comparePosition(tx.commitLsn, beforePos) > 0)
            state.lastPosition = tx.commitLsn;
          const lag = Math.max(0, Date.now() - Date.parse(tx.committedAt));
          state.metrics.lagMs = Number.isFinite(lag) ? lag : 0;
          state.metrics.retries += attempt;
          state.paused = false;
          state.pauseReason = null;
          state.resnapshotRequired = false;
          state.updatedAt = new Date().toISOString();
          await db.query('UPDATE ' + marker + ' SET state=$1::jsonb', [JSON.stringify(state)]);
          return {txApplied, txDedup, state};
        });
        break;
      } catch (err) {
        if (attempt >= maxRetries || /ownership mismatch|identity mismatch/i.test(err.message)) throw err;
      }
    }
    if (outcome.paused) return pause(outcome.paused, true);
    appliedInRun += outcome.txApplied;
  }

  if (options.reconcile) {
    const ok = await options.reconcile();
    if (!ok) return pause('reconciliation_failed', false);
  }

  const finalState = (await db.query('SELECT state FROM ' + marker)).rows[0].state;
  const elapsedSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
  finalState.metrics.eventsPerSec = Number((appliedInRun / elapsedSec).toFixed(2));
  await pgTransaction(db, async () => {
    await db.query('UPDATE ' + marker + ' SET state=$1::jsonb', [JSON.stringify(finalState)]);
  });
  return {
    status:'SYNCED',
    lastPosition:finalState.lastPosition,
    uncommittedTxCount,
    metrics:finalState.metrics,
    paused:false,
    resnapshotRequired:false
  };
}

// Find embedding chain from table up to root collection.
function embedChain(plan, tableName) {
  const edges = plan.relationships.filter(r => r.strategy === 'embed');
  const chain = [];
  let current = tableName;
  const seen = new Set();
  while (true) {
    if (seen.has(current)) throw Error('Cyclic embedding');
    seen.add(current);
    const edge = edges.find(r => r.child === current);
    if (!edge) break;
    chain.unshift(edge);
    current = edge.parent;
  }
  return {rootTable:current, chain};
}

function matchingParentFilter(edge, childDoc) {
  return Object.fromEntries(edge.references.map((parentCol, i) => [parentCol, childDoc[edge.columns[i]]]));
}

function findEmbeddedChildren(doc, chain, depth = 0) {
  if (!chain.length) return [];
  const edge = chain[depth];
  const value = doc[edge.as];
  if (depth === chain.length - 1) {
    if (edge.cardinality === 'one-to-one') return value ? [{parent:doc, item:value, edge}] : [];
    return (value || []).map(item => ({parent:doc, item, edge}));
  }
  const next = edge.cardinality === 'one-to-one' ? (value ? [value] : []) : (value || []);
  return next.flatMap(sub => findEmbeddedChildren(sub, chain, depth + 1));
}

function verifyDocumentSize(doc) {
  if (BSON.calculateObjectSize(doc) > MAX_DOC_BYTES) throw Error('Oversized document');
}

async function applyMongoEmbeddedChange(db, prefix, plan, chainInfo, table, ev, session) {
  const {rootTable, chain} = chainInfo;
  if (chain.length !== 1) throw Error('Multi-level embedded incremental sync requires explicit rebuild');
  const edge = chain[0];
  const rootCol = db.collection(prefix + rootTable);
  const pkCols = table.keys.find(k => k.kind === 'primary').columns;
  const single = edge.cardinality === 'one-to-one';
  const sameChild = (a, b) => pkCols.every(col => compareBsonValues(a[col], b[col]) === 0);

  const removeFromParent = async (parentFilter, childDoc) => {
    const parent = await rootCol.findOne(parentFilter, {session, promoteValues:false});
    if (!parent) return false;
    if (single) {
      if (!parent[edge.as] || !sameChild(parent[edge.as], childDoc)) return false;
      delete parent[edge.as];
    } else {
      const next = (parent[edge.as] || []).filter(item => !sameChild(item, childDoc));
      if (next.length === (parent[edge.as] || []).length) return false;
      parent[edge.as] = next;
    }
    await rootCol.replaceOne({_id:parent._id}, parent, {session});
    return true;
  };

  const addToParent = async (parentFilter, childDoc) => {
    const parent = await rootCol.findOne(parentFilter, {session, promoteValues:false});
    if (!parent) throw Error('Orphaned embedded child reference');
    if (single) {
      if (parent[edge.as] && !sameChild(parent[edge.as], childDoc))
        throw Error('Embedding limit exceeded');
      parent[edge.as] = childDoc;
    } else {
      const filtered = (parent[edge.as] || []).filter(item => !sameChild(item, childDoc));
      if (filtered.length + 1 > edge.maxItems) throw Error('Embedding limit exceeded');
      filtered.push(childDoc);
      sortEmbedded(filtered, pkCols);
      parent[edge.as] = filtered;
    }
    verifyDocumentSize(parent);
    await rootCol.replaceOne({_id:parent._id}, parent, {session});
  };

  if (ev.kind === 'delete') {
    const beforeDoc = document(plan, table, ev.before);
    const parentFilter = matchingParentFilter(edge, beforeDoc);
    const rebuilt = await removeFromParent(parentFilter, beforeDoc);
    return {op:'deleted', pkChanged:false, rebuiltParents:rebuilt ? 1 : 0};
  }
  const afterDoc = document(plan, table, ev.after);
  const newParentFilter = matchingParentFilter(edge, afterDoc);
  if (ev.kind === 'insert') {
    await addToParent(newParentFilter, afterDoc);
    return {op:'inserted', pkChanged:false, rebuiltParents:1};
  }
  // Update: handle same-parent update, child PK change, or moving child to a new parent.
  const beforeDoc = ev.before ? document(plan, table, ev.before) : afterDoc;
  const oldParentFilter = matchingParentFilter(edge, beforeDoc);
  const movedParent = !isDeepStrictEqual(
    Object.values(oldParentFilter).map(v => BSON.EJSON.stringify(v, {relaxed:false})),
    Object.values(newParentFilter).map(v => BSON.EJSON.stringify(v, {relaxed:false}))
  );
  const pkChanged = !sameChild(beforeDoc, afterDoc);
  let rebuilt = 0;
  if (movedParent || pkChanged) {
    if (await removeFromParent(oldParentFilter, beforeDoc)) rebuilt++;
  }
  await addToParent(newParentFilter, afterDoc);
  rebuilt++;
  return {op:'updated', pkChanged, rebuiltParents:rebuilt};
}

async function applyMongoRootChange(db, prefix, plan, table, ev, session) {
  const col = db.collection(prefix + table.name);
  const childEdges = plan.relationships.filter(r => r.strategy === 'embed' && r.parent === table.name);
  if (ev.kind === 'delete') {
    const beforeDoc = document(plan, table, ev.before);
    await col.deleteOne({_id:beforeDoc._id}, {session});
    return {op:'deleted', pkChanged:false, rebuiltParents:0};
  }
  const afterDoc = document(plan, table, ev.after);
  if (ev.kind === 'insert') {
    for (const edge of childEdges) {
      if (edge.cardinality !== 'one-to-one' && !Object.hasOwn(afterDoc, edge.as))
        afterDoc[edge.as] = [];
    }
    verifyDocumentSize(afterDoc);
    await col.insertOne(afterDoc, {session});
    return {op:'inserted', pkChanged:false, rebuiltParents:0};
  }
  const beforeDoc = ev.before ? document(plan, table, ev.before) : afterDoc;
  const existing = await col.findOne({_id:beforeDoc._id}, {session, promoteValues:false});
  const pkChanged = !isDeepStrictEqual(bsonIdentity(beforeDoc), bsonIdentity(afterDoc));
  // Preserve embedded children when updating or re-keying a parent document, keeping child FK fields consistent.
  for (const edge of childEdges) {
    if (existing && Object.hasOwn(existing, edge.as)) {
      const value = existing[edge.as];
      if (pkChanged && value) {
        const updateChildFk = item => {
          const next = {...item};
          edge.columns.forEach((childCol, i) => {
            const newVal = afterDoc[edge.references[i]];
            next[childCol] = newVal;
            if (next._id && typeof next._id === 'object' && Object.hasOwn(next._id, childCol))
              next._id = {...next._id, [childCol]:newVal};
          });
          return next;
        };
        afterDoc[edge.as] = edge.cardinality === 'one-to-one' ? updateChildFk(value) : value.map(updateChildFk);
      } else {
        afterDoc[edge.as] = value;
      }
    } else if (edge.cardinality !== 'one-to-one' && !Object.hasOwn(afterDoc, edge.as)) {
      afterDoc[edge.as] = [];
    }
  }
  verifyDocumentSize(afterDoc);
  if (pkChanged) {
    if (existing) await col.deleteOne({_id:beforeDoc._id}, {session});
    await col.insertOne(afterDoc, {session});
    return {op:'updated', pkChanged:true, rebuiltParents:childEdges.length ? 1 : 0};
  }
  await col.replaceOne({_id:afterDoc._id}, afterDoc, {session, upsert:true});
  return {op:'updated', pkChanged:false, rebuiltParents:0};
}

async function applyMongoChanges(client, database, plan, run, source, options = {}) {
  if (!/^[a-f0-9]{32}$/.test(run.id) || !/^[a-f0-9]{64}$/.test(run.binding)) throw Error('Invalid run');
  const db = client.db(database);
  const prefix = 'modernize_' + run.id + '_';
  const checkpoint = db.collection(prefix + '_modernize_sync_checkpoint');
  const expectedSchema = schemaDigest(plan);
  const majority = {w:'majority'};
  const startedAt = Date.now();

  let existing = await checkpoint.findOne({_id:run.id});
  if (!existing) {
    existing = {_id:run.id, ...createSyncState(run, {
      sourceIdentity:source.identity,
      schemaDigest:expectedSchema,
      position:options.startPosition ?? source.position ?? run.scn ?? null
    })};
    await checkpoint.insertOne(existing, {writeConcern:majority});
  } else if (existing.binding !== run.binding) {
    throw Error('Sync ownership mismatch');
  }

  const pause = async (reason, resnapshotRequired = false) => {
    await checkpoint.updateOne(
      {_id:run.id, binding:run.binding},
      {$set:{paused:true, pauseReason:reason, resnapshotRequired, updatedAt:new Date().toISOString()}},
      {writeConcern:majority}
    );
    const current = await checkpoint.findOne({_id:run.id});
    return {status:'PAUSED', reason, resnapshotRequired, metrics:current.metrics, lastPosition:current.lastPosition};
  };

  if (source.expired) return pause('log_expired', true);
  if (source.schemaDigest && source.schemaDigest !== expectedSchema) return pause('schema_drift', true);

  const raw = [];
  for await (const msg of source.messages()) raw.push(msg);
  const {committed, uncommittedTxCount} = collectCommittedTransactions(raw);

  for (const tx of committed) {
    if (tx.events.some(ev => !validateEventSchema(ev, expectedSchema)))
      return pause('schema_drift', true);
  }

  let appliedInRun = 0;
  for (const tx of committed) {
    const outcome = await client.withSession(session => session.withTransaction(async () => {
      const state = await checkpoint.findOne({_id:run.id}, {session});
      if (!state || state.binding !== run.binding) throw Error('Sync ownership mismatch');
      if (state.sourceIdentity && source.identity && state.sourceIdentity !== source.identity)
        throw Error('Source identity mismatch');
      if (state.schemaDigest !== expectedSchema) return {paused:'schema_drift'};
      const seen = new Set(state.dedupKeys);
      const beforePos = state.lastPosition;
      let txApplied = 0;
      for (const [idx, ev] of tx.events.entries()) {
        const key = eventKey(tx.txId, tx.commitLsn, ev, idx);
        if (seen.has(key) || (beforePos !== null && comparePosition(tx.commitLsn, beforePos) <= 0)) {
          state.metrics.deduplicated++;
          continue;
        }
        const table = tableBySource(plan, ev.table);
        const chainInfo = embedChain(plan, table.name);
        const res = chainInfo.chain.length
          ? await applyMongoEmbeddedChange(db, prefix, plan, chainInfo, table, ev, session)
          : await applyMongoRootChange(db, prefix, plan, table, ev, session);
        state.metrics[res.op]++;
        if (res.pkChanged) state.metrics.pkChanges++;
        state.metrics.rebuiltParents += res.rebuiltParents;
        state.metrics.applied++;
        recordDedupKey(state, key);
        seen.add(key);
        txApplied++;
        if (options.onEvent) options.onEvent({txId:tx.txId, lsn:ev.lsn, kind:ev.kind, applied:state.metrics.applied});
      }
      if (beforePos === null || comparePosition(tx.commitLsn, beforePos) > 0)
        state.lastPosition = tx.commitLsn;
      const lag = Math.max(0, Date.now() - Date.parse(tx.committedAt));
      state.metrics.lagMs = Number.isFinite(lag) ? lag : 0;
      state.paused = false;
      state.pauseReason = null;
      state.resnapshotRequired = false;
      state.updatedAt = new Date().toISOString();
      await checkpoint.replaceOne({_id:run.id}, state, {session});
      return {txApplied, state};
    }, {writeConcern:majority}));
    if (outcome.paused) return pause(outcome.paused, true);
    appliedInRun += outcome.txApplied;
  }

  if (options.reconcile) {
    const ok = await options.reconcile();
    if (!ok) return pause('reconciliation_failed', false);
  }

  const finalState = await checkpoint.findOne({_id:run.id});
  const elapsedSec = Math.max(0.001, (Date.now() - startedAt) / 1000);
  finalState.metrics.eventsPerSec = Number((appliedInRun / elapsedSec).toFixed(2));
  await checkpoint.updateOne(
    {_id:run.id, binding:run.binding},
    {$set:{'metrics.eventsPerSec':finalState.metrics.eventsPerSec}},
    {writeConcern:majority}
  );
  return {
    status:'SYNCED',
    lastPosition:finalState.lastPosition,
    uncommittedTxCount,
    metrics:finalState.metrics,
    paused:false,
    resnapshotRequired:false
  };
}

// Explicit resnapshot recovery after expired WAL/SCN or schema drift.
async function resnapshotPg(db, plan, run, newSource, snapshotLoader, options = {}) {
  if (!options.confirmResnapshot) throw Error('Explicit confirmResnapshot required');
  const schema = 'modernize_' + run.id;
  const marker = quote(schema) + '.' + quote(syncMetadata);
  const digest = schemaDigest(plan);
  await pgTransaction(db, async () => {
    for (const name of [...plan.loadOrder].reverse()) {
      await db.query('DELETE FROM ' + quote(schema) + '.' + quote(name));
    }
    await snapshotLoader(db, schema, plan, newSource);
    const refreshed = createSyncState(run, {
      sourceIdentity:newSource.identity,
      schemaDigest:digest,
      position:newSource.position
    });
    await db.query('UPDATE ' + marker + ' SET state=$1::jsonb', [JSON.stringify(refreshed)]);
  });
  return {status:'RESNAPSHOTTED', lastPosition:newSource.position, schemaDigest:digest};
}

module.exports = {
  schemaDigest,
  comparePosition,
  createSyncState,
  collectCommittedTransactions,
  applyPgChanges,
  applyMongoChanges,
  resnapshotPg,
  syncMetadata
};
