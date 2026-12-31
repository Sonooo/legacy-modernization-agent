const test = require('node:test');
const assert = require('node:assert/strict');
const {randomUUID} = require('node:crypto');
const {PGlite} = require('@electric-sql/pglite');
const {MongoClient, Long} = require('mongodb');
const {MongoMemoryReplSet} = require('mongodb-memory-server-core');
const {plan} = require('../core/migration.cjs');
const {stage} = require('../core/staging.cjs');
const {mongoStage} = require('../core/mongo-stage.cjs');
const {
  schemaDigest,
  applyPgChanges,
  applyMongoChanges,
  resnapshotPg,
  collectCommittedTransactions
} = require('../core/incremental.cjs');
const {
  validateOracleCapture, openPostgresLogicalCapture, parseTestDecodingMessage,
  parseOracleMajorVersion, classifyOracleCdcError, probeOracleCapabilities,
  buildLogMinerRangeSql, collectOracleLogMinerChanges, compareScn
} = require('../core/postgres-cdc.cjs');

const col = name => ({name, type:'bigint', nullable:false});
const pk = {kind:'primary', columns:['ID']};
const oracleReport = {
  engine:'oracle', schema:'SHOP', logic:[],
  objects:[
    {name:'CUSTOMERS', type:'TABLE', keys:[pk], columns:[col('ID'), {name:'NAME', type:'VARCHAR2', length:50, nullable:false}]},
    {name:'ORDERS', type:'TABLE', keys:[pk, {name:'fk', kind:'foreign', columns:['CUST_ID'], referenceSchema:'SHOP', reference:'CUSTOMERS', referenceColumns:['ID']}],
      columns:[col('ID'), col('CUST_ID'), {name:'TOTAL', type:'NUMBER', precision:20, scale:2, nullable:false}]}
  ]
};
const pgDraft = plan(oracleReport, 'postgres');

const pgMongoReport = {
  engine:'postgres', schema:'public', logic:[],
  objects:[
    {name:'ORDERS', type:'BASE TABLE', keys:[pk], columns:[col('ID'), {name:'LABEL', type:'text', nullable:false}]},
    {name:'LINES', type:'BASE TABLE', keys:[{kind:'primary', columns:['ORDER_ID', 'ITEM']},
      {name:'fk', kind:'foreign', columns:['ORDER_ID'], referenceSchema:'public', reference:'ORDERS', referenceColumns:['ID']}],
      columns:[col('ORDER_ID'), col('ITEM'), {name:'TOTAL', type:'numeric', precision:20, scale:2, nullable:false}]}
  ]
};
const mongoDraft = plan(pgMongoReport, 'mongodb', {LINES:{embed:{foreignKey:'fk', as:'items', maxItems:3}}});

const newRun = () => ({id:randomUUID().replaceAll('-', ''), binding:'c'.repeat(64), scn:'0/10', size:50});

function makeSource(messages, extra = {}) {
  return {
    identity:'src-1',
    position:'0/10',
    expired:false,
    ...extra,
    async *messages() {
      for (const m of messages) yield m;
    }
  };
}

let db;
test.before(async () => { db = new PGlite(); await db.waitReady; });
test.after(async () => { await db.close(); });

test('Oracle capture preflight enforces version, license, privileges and retention', () => {
  const bad = validateOracleCapture({method:'goldengate', majorVersion:11, licensed:false, logRetentionMinutes:30});
  assert.equal(bad.supported, false);
  assert.ok(bad.issues.length >= 3);
  const logminerBad = validateOracleCapture({method:'logminer', majorVersion:19, supplementalLogging:false, archiveLogMode:false, privileges:['LOGMINING'], logRetentionMinutes:120});
  assert.equal(logminerBad.supported, false);
  assert.ok(logminerBad.issues.some(i => i.includes('SELECT_CATALOG_ROLE')));
  const ok = validateOracleCapture({method:'logminer', majorVersion:19, supplementalLogging:true, archiveLogMode:true, privileges:['LOGMINING','SELECT_CATALOG_ROLE'], logRetentionMinutes:180});
  assert.equal(ok.supported, true);
});

test('PostgreSQL logical capture validates wal_level, slot retention and schema match', async () => {
  class FakeClient {
    constructor(mode) { this.mode = mode; this.host = '127.0.0.1'; this.port = 5432; }
    async connect() {}
    async end() {}
    async query({text}) {
      if (text === 'SHOW wal_level') return {rows:[[this.mode === 'bad_wal' ? 'replica' : 'logical']]};
      if (text.includes('pg_replication_slots')) {
        if (this.mode === 'missing_slot') return {rows:[]};
        if (this.mode === 'expired_slot') return {rows:[['pgoutput','0/10','lost']]};
        return {rows:[['wal2json','0/10','reserved']]};
      }
      if (text.includes('current_database')) return {rows:[['app','reader','0/20']]};
      if (text.includes('pg_logical_slot_peek_changes')) return {rows:[['0/15','99',JSON.stringify({kind:'insert',table:'ORDERS',after:{ID:'1'}})]]};
      return {rows:[]};
    }
  }
  await assert.rejects(openPostgresLogicalCapture('postgres://localhost/app', {schema:'public', objects:[]}, {slot:'sync_slot'}, {Client:class extends FakeClient{constructor(){super('bad_wal');}}}), /wal_level/);
  await assert.rejects(openPostgresLogicalCapture('postgres://localhost/app', {schema:'public', objects:[]}, {slot:'sync_slot'}, {Client:class extends FakeClient{constructor(){super('missing_slot');}}}), /not found/);
  const expired = await openPostgresLogicalCapture('postgres://localhost/app', {schema:'public', objects:[]}, {slot:'sync_slot'}, {Client:class extends FakeClient{constructor(){super('expired_slot');}}});
  assert.equal(expired.expired, true);
  assert.equal(expired.reason, 'log_expired');
  const live = await openPostgresLogicalCapture('postgres://localhost/app', {schema:'public', objects:[]}, {slot:'sync_slot'}, {Client:class extends FakeClient{constructor(){super('ok');}}});
  assert.equal(live.expired, false);
  const msgs = [];
  for await (const m of live.messages(10)) msgs.push(m);
  assert.equal(msgs[0].kind, 'insert');
});

test('PG incremental sync orders commits, skips partial tx, deduplicates replay, handles PK changes and resnapshots', async () => {
  const run = newRun();
  const initial = {CUSTOMERS:[{ID:'1', NAME:'Ada'}], ORDERS:[{ID:'10', CUST_ID:'1', TOTAL:'100.00'}]};
  const seed = {identity:'src-1', scn:run.scn, close:async()=>{},
    async *batches(t, _s, skip, size) { for (let i=skip; i<initial[t.source].length; i+=size) yield initial[t.source].slice(i, i+size); }};
  await stage(db, seed, pgDraft, run, 'migrate');

  const digest = schemaDigest(pgDraft);
  const stream = [
    {kind:'begin', txId:'20', lsn:'0/11'},
    {kind:'insert', txId:'20', lsn:'0/12', table:'ORDERS', schemaDigest:digest, after:{ID:'99', CUST_ID:'1', TOTAL:'5.00'}},
    // tx 20 intentionally NOT committed yet (partial commit)
    {kind:'begin', txId:'11', lsn:'0/15'},
    {kind:'insert', txId:'11', lsn:'0/16', table:'CUSTOMERS', schemaDigest:digest, after:{ID:'2', NAME:'Grace'}},
    {kind:'update', txId:'11', lsn:'0/17', table:'ORDERS', schemaDigest:digest, before:{ID:'10', CUST_ID:'1', TOTAL:'100.00'}, after:{ID:'10', CUST_ID:'2', TOTAL:'120.50'}},
    {kind:'commit', txId:'11', commitLsn:'0/18'},
    {kind:'begin', txId:'12', lsn:'0/19'},
    {kind:'update', txId:'12', lsn:'0/1A', table:'CUSTOMERS', schemaDigest:digest, before:{ID:'1', NAME:'Ada'}, after:{ID:'3', NAME:'Ada Lovelace'}},
    {kind:'insert', txId:'12', lsn:'0/1B', table:'ORDERS', schemaDigest:digest, after:{ID:'11', CUST_ID:'3', TOTAL:'42.00'}},
    {kind:'commit', txId:'12', commitLsn:'0/1C'},
    {kind:'begin', txId:'13', lsn:'0/1D'},
    {kind:'delete', txId:'13', lsn:'0/1E', table:'ORDERS', schemaDigest:digest, before:{ID:'11', CUST_ID:'3', TOTAL:'42.00'}},
    {kind:'commit', txId:'13', commitLsn:'0/1F'}
  ];

  // Disconnect mid-stream on event #2: tx 11 rolls back completely
  await assert.rejects(applyPgChanges(db, pgDraft, run, makeSource(stream), {
    onEvent: ev => { if (ev.applied === 2) throw Error('disconnect'); }
  }), /disconnect/);

  const schema = 'modernize_' + run.id;
  assert.equal((await db.query('SELECT COUNT(*)::int AS n FROM ' + schema + '.customers')).rows[0].n, 1);

  // First clean apply
  const first = await applyPgChanges(db, pgDraft, run, makeSource(stream));
  assert.equal(first.status, 'SYNCED');
  assert.equal(first.uncommittedTxCount, 1);
  assert.equal(first.lastPosition, '0/1F');
  assert.equal(first.metrics.pkChanges, 1);
  const custRows = (await db.query('SELECT id::text, name FROM ' + schema + '.customers ORDER BY id')).rows;
  assert.deepEqual(custRows, [{id:'2', name:'Grace'}, {id:'3', name:'Ada Lovelace'}]);
  const ordRows = (await db.query('SELECT id::text, cust_id::text, total::text FROM ' + schema + '.orders ORDER BY id')).rows;
  assert.deepEqual(ordRows, [{id:'10', cust_id:'2', total:'120.50'}]);

  // Replay exact same stream twice: zero new writes, all events deduplicated
  const replay = await applyPgChanges(db, pgDraft, run, makeSource(stream));
  assert.equal(replay.status, 'SYNCED');
  assert.equal(replay.metrics.applied, first.metrics.applied);
  assert.ok(replay.metrics.deduplicated >= 5);
  assert.deepEqual((await db.query('SELECT id::text, cust_id::text, total::text FROM ' + schema + '.orders ORDER BY id')).rows, ordRows);

  // Schema drift pauses sync cleanly
  const drift = await applyPgChanges(db, pgDraft, run, makeSource([
    {kind:'begin', txId:'30', lsn:'0/20'},
    {kind:'insert', txId:'30', lsn:'0/21', table:'CUSTOMERS', schemaDigest:'deadbeef', after:{ID:'9', NAME:'Drift'}},
    {kind:'commit', txId:'30', commitLsn:'0/22'}
  ]));
  assert.equal(drift.status, 'PAUSED');
  assert.equal(drift.reason, 'schema_drift');
  assert.equal(drift.resnapshotRequired, true);

  // Expired log pauses sync cleanly
  const expired = await applyPgChanges(db, pgDraft, run, makeSource([], {expired:true}));
  assert.equal(expired.status, 'PAUSED');
  assert.equal(expired.reason, 'log_expired');
  assert.equal(expired.resnapshotRequired, true);

  // Failed reconciliation pauses sync cleanly
  const badRec = await applyPgChanges(db, pgDraft, run, makeSource([]), {reconcile:async () => false});
  assert.equal(badRec.status, 'PAUSED');
  assert.equal(badRec.reason, 'reconciliation_failed');

  // Resnapshot recovery requires explicit confirmation
  await assert.rejects(resnapshotPg(db, pgDraft, run, makeSource([], {position:'0/90'}), async () => {}), /confirmResnapshot/);
  const recovered = await resnapshotPg(db, pgDraft, run, makeSource([], {position:'0/90'}), async (client, s) => {
    await client.query('INSERT INTO ' + s + '.customers (id, name) VALUES (1, \'Restored\')');
  }, {confirmResnapshot:true});
  assert.equal(recovered.status, 'RESNAPSHOTTED');
  assert.equal(recovered.lastPosition, '0/90');
  assert.deepEqual((await db.query('SELECT id::text, name FROM ' + schema + '.customers')).rows, [{id:'1', name:'Restored'}]);
  assert.equal(collectCommittedTransactions([{kind:'begin', txId:'1', lsn:'0/1'}]).uncommittedTxCount, 1);
});

test('MongoDB incremental sync rebuilds embedded parents on move/update/delete, rejects orphans and deduplicates replay', {timeout:180000}, async t => {
  const server = await MongoMemoryReplSet.create({binary:{version:'7.0.14'}, replSet:{count:1, ip:'127.0.0.1'}});
  const client = new MongoClient(server.getUri());
  await client.connect();
  t.after(async () => { await client.close(); await server.stop(); });

  const job = newRun();
  const initial = {
    ORDERS:[{ID:'1', LABEL:'Order A'}, {ID:'2', LABEL:'Order B'}],
    LINES:[{ORDER_ID:'1', ITEM:'1', TOTAL:'10.50'}]
  };
  const seed = {async *batches(t, _s, skip, size) { for (let i=skip; i<initial[t.source].length; i+=size) yield initial[t.source].slice(i, i+size); }};
  await mongoStage(client, 'syncdemo', seed, mongoDraft, job, 'migrate');

  const prefix = 'modernize_' + job.id + '_';
  const colOrders = client.db('syncdemo').collection(prefix + 'orders');
  const stream = [
    {kind:'begin', txId:'1', lsn:'0/11'},
    // Insert child into order 1
    {kind:'insert', txId:'1', lsn:'0/12', table:'LINES', after:{ORDER_ID:'1', ITEM:'2', TOTAL:'20.00'}},
    // Move child (1,1) from order 1 to order 2 (also changing composite PK!)
    {kind:'update', txId:'1', lsn:'0/13', table:'LINES', before:{ORDER_ID:'1', ITEM:'1', TOTAL:'10.50'}, after:{ORDER_ID:'2', ITEM:'1', TOTAL:'10.75'}},
    {kind:'commit', txId:'1', commitLsn:'0/14'},
    {kind:'begin', txId:'2', lsn:'0/15'},
    // Re-key parent 2 -> 5 preserving embedded items
    {kind:'update', txId:'2', lsn:'0/16', table:'ORDERS', before:{ID:'2', LABEL:'Order B'}, after:{ID:'5', LABEL:'Order B Renamed'}},
    // Delete child (1,2)
    {kind:'delete', txId:'2', lsn:'0/17', table:'LINES', before:{ORDER_ID:'1', ITEM:'2', TOTAL:'20.00'}},
    {kind:'commit', txId:'2', commitLsn:'0/18'}
  ];

  const first = await applyMongoChanges(client, 'syncdemo', mongoDraft, job, makeSource(stream));
  assert.equal(first.status, 'SYNCED');
  assert.ok(first.metrics.rebuiltParents >= 3);
  const docs = await colOrders.find().sort({_id:1}).toArray();
  assert.equal(docs.length, 2);
  assert.equal(docs[0]._id.toString(), '1');
  assert.deepEqual(docs[0].items, []);
  assert.equal(docs[1]._id.toString(), '5');
  assert.equal(docs[1].label, 'Order B Renamed');
  assert.equal(docs[1].items.length, 1);
  assert.equal(docs[1].items[0].order_id.toString(), '5');
  assert.equal(docs[1].items[0]._id.order_id.toString(), '5');
  assert.equal(docs[1].items[0].total.toString(), '10.75');

  // Replay exact same stream twice -> identical state, deduplicated
  const replay = await applyMongoChanges(client, 'syncdemo', mongoDraft, job, makeSource(stream));
  assert.equal(replay.metrics.applied, first.metrics.applied);
  assert.equal(replay.metrics.deduplicated, 4);
  assert.deepEqual(await colOrders.find().sort({_id:1}).toArray(), docs);

  // Orphan embedded child rolls back transaction cleanly
  await assert.rejects(applyMongoChanges(client, 'syncdemo', mongoDraft, job, makeSource([
    {kind:'begin', txId:'3', lsn:'0/19'},
    {kind:'insert', txId:'3', lsn:'0/1A', table:'LINES', after:{ORDER_ID:'999', ITEM:'1', TOTAL:'1.00'}},
    {kind:'commit', txId:'3', commitLsn:'0/1B'}
  ])), /Orphaned/);
});

test('PG incremental sync retries transient disconnect and records retry count without duplicates', async () => {
  const run = newRun();
  const seed = {identity:'src-1', scn:run.scn, close:async()=>{},
    async *batches(t) { if (t.source === 'CUSTOMERS') yield [{ID:'1', NAME:'Init'}]; }};
  await stage(db, seed, pgDraft, run, 'migrate');
  let failOnce = true;
  const res = await applyPgChanges(db, pgDraft, run, makeSource([
    {kind:'begin', txId:'1', lsn:'0/11'},
    {kind:'insert', txId:'1', lsn:'0/12', table:'CUSTOMERS', schemaDigest:schemaDigest(pgDraft), after:{ID:'2', NAME:'Retried'}},
    {kind:'commit', txId:'1', commitLsn:'0/13'}
  ]), {
    maxRetries:2,
    onEvent:() => { if (failOnce) { failOnce = false; throw Error('transient reset'); } }
  });
  assert.equal(res.status, 'SYNCED');
  assert.equal(res.metrics.retries, 1);
  assert.equal(res.metrics.inserted, 1);
  assert.equal((await db.query('SELECT COUNT(*)::int AS n FROM modernize_' + run.id + '.customers')).rows[0].n, 2);
});

test('test_decoding parser handles schema filtering, timestamps, quotes, PK-only old-key and DELETE', async () => {
  assert.deepEqual(parseTestDecodingMessage('BEGIN 741', '0/10', '741', 'public'), {kind:'begin', txId:'741', lsn:'0/10'});
  const commit = parseTestDecodingMessage('COMMIT 741', '0/15', '741', 'public');
  assert.equal(commit.kind, 'commit');
  assert.equal(commit.txId, '741');
  assert.equal(commit.commitLsn, '0/15');

  // Staging schema writes on a shared database-wide slot must be ignored.
  assert.equal(
    parseTestDecodingMessage("table modernize_abc._modernize_checkpoint: INSERT: state[jsonb]:'{}'", '0/11', '741', 'public'),
    null
  );

  // Quotes, Unicode, and TIMESTAMPTZ normalization.
  const ins = parseTestDecodingMessage(
    "table public.customers: INSERT: id[bigint]:3 name[text]:'Grace ''O'' 🚀' created_at[timestamp with time zone]:'2026-12-31 10:00:00.123+00'",
    '0/12', '741', 'public'
  );
  assert.equal(ins.kind, 'insert');
  assert.equal(ins.table, 'customers');
  assert.deepEqual(ins.after, {
    id:'3',
    name:"Grace 'O' 🚀",
    created_at:'2026-12-31T10:00:00.123+00:00'
  });

  // PK-only old-key on UPDATE and PK-only DELETE under REPLICA IDENTITY DEFAULT.
  const upd = parseTestDecodingMessage(
    "table public.customers: UPDATE: old-key: id[bigint]:1 new-tuple: id[bigint]:4 name[text]:'Ada Moved'",
    '0/13', '741', 'public'
  );
  assert.equal(upd.kind, 'update');
  assert.deepEqual(upd.before, {id:'1'});
  assert.deepEqual(upd.after, {id:'4', name:'Ada Moved'});

  const del = parseTestDecodingMessage('table public.customers: DELETE: id[bigint]:4', '0/14', '741', 'public');
  assert.equal(del.kind, 'delete');
  assert.deepEqual(del.before, {id:'4'});

  // Verify applyPgChanges handles PK-only before images for both UPDATE (PK change) and DELETE.
  const run = newRun();
  const seed = {identity:'src-1', scn:run.scn, close:async()=>{},
    async *batches(t) { if (t.source === 'CUSTOMERS') yield [{ID:'1', NAME:'Ada'}, {ID:'2', NAME:'Bob'}]; }};
  await stage(db, seed, pgDraft, run, 'migrate');
  const syncRes = await applyPgChanges(db, pgDraft, run, makeSource([
    {kind:'begin', txId:'80', lsn:'0/11'},
    {kind:'update', txId:'80', lsn:'0/12', table:'CUSTOMERS', before:{ID:'1'}, after:{ID:'4', NAME:'Ada Moved'}},
    {kind:'delete', txId:'80', lsn:'0/13', table:'CUSTOMERS', before:{ID:'2'}},
    {kind:'commit', txId:'80', commitLsn:'0/14'}
  ]));
  assert.equal(syncRes.status, 'SYNCED');
  assert.equal(syncRes.metrics.pkChanges, 1);
  assert.equal(syncRes.metrics.deleted, 1);
  const rows = (await db.query('SELECT id::text, name FROM modernize_' + run.id + '.customers ORDER BY id')).rows;
  assert.deepEqual(rows, [{id:'4', name:'Ada Moved'}]);
});

test('Oracle LogMiner, GoldenGate and Flashback hardening: version parsing, probe, errors, SQL, CSF, rollback and DDL', async () => {
  assert.equal(parseOracleMajorVersion('Oracle AI Database 26ai Free Release 23.26.4.0.0 - Develop'), 23);
  assert.equal(parseOracleMajorVersion('Oracle Database 19c Enterprise Edition Release 19.0.0.0.0'), 19);
  assert.equal(compareScn('9007199254740993', '9007199254740992'), 1);

  // Error classification maps Oracle codes to actionable pause states.
  assert.equal(classifyOracleCdcError({errorNum:1555}).reason, 'log_expired');
  assert.equal(classifyOracleCdcError({errorNum:1555}).resnapshotRequired, true);
  assert.equal(classifyOracleCdcError({errorNum:1291}).reason, 'log_expired');
  assert.equal(classifyOracleCdcError({errorNum:1466}).reason, 'schema_drift');
  assert.equal(classifyOracleCdcError({errorNum:1031}).reason, 'permission_denied');
  assert.equal(classifyOracleCdcError({errorNum:3113}).retryable, true);

  // Probe degrades cleanly when a read-only user lacks V$ privileges.
  const denied = await probeOracleCapabilities(async sql => {
    if (sql.includes('v$database')) throw Object.assign(Error('table or view does not exist'), {errorNum:942});
    if (sql.includes('v$version')) return [['Oracle Database 19c Enterprise Edition Release 19.0.0.0.0']];
    if (sql.includes('v$parameter')) return [['undo_retention', '7200'], ['undo_management', 'AUTO']];
    if (sql.includes('CON_NAME')) return [['PDB1']];
    if (sql.includes('session_privs')) return [['LOGMINING']];
    if (sql.includes('user_role_privs')) return [['SELECT_CATALOG_ROLE']];
    return [];
  }, {method:'logminer'});
  assert.equal(denied.supported, false);
  assert.ok(denied.issues.some(i => i.includes('ORA-00942')));
  assert.ok(denied.warnings.some(w => w.includes('PDB1')));

  // Probe passes when ARCHIVELOG + PK supplemental logging + privileges + retention are present.
  const ready = await probeOracleCapabilities(async sql => {
    if (sql.includes('v$version')) return [['Oracle Database 19c Enterprise Edition Release 19.0.0.0.0']];
    if (sql.includes('v$database')) return [['ARCHIVELOG', 'YES', 'YES', 'YES']];
    if (sql.includes('v$parameter')) return [['undo_retention', '7200'], ['undo_management', 'AUTO']];
    if (sql.includes('CON_NAME')) return [['CDB$ROOT']];
    if (sql.includes('session_privs')) return [['LOGMINING']];
    if (sql.includes('user_role_privs')) return [['SELECT_CATALOG_ROLE']];
    return [];
  }, {method:'logminer', archiveRetentionMinutes:2880});
  assert.equal(ready.supported, true);
  assert.equal(ready.warnings.length, 0);

  // GoldenGate & Flashback validation edge cases.
  const ggBad = validateOracleCapture({method:'goldengate', majorVersion:19, licensed:true, trndataEnabled:false, trailFormat:'xml', logRetentionMinutes:180});
  assert.equal(ggBad.supported, false);
  assert.ok(ggBad.issues.some(i => i.includes('TRANDATA')));
  assert.ok(ggBad.issues.some(i => i.includes('trail format')));
  const fbBad = validateOracleCapture({method:'flashback_poll', majorVersion:19, privileges:['FLASHBACK'], undoManagement:'MANUAL', logRetentionMinutes:180});
  assert.equal(fbBad.supported, false);
  assert.ok(fbBad.issues.some(i => i.includes('UNDO_MANAGEMENT=AUTO')));

  // Parameterized LogMiner SQL rejects unsafe identifiers & inverted SCN ranges.
  assert.throws(() => buildLogMinerRangeSql({startScn:'20', endScn:'10', schema:'SHOP'}), /cannot exceed/);
  assert.throws(() => buildLogMinerRangeSql({startScn:'1', endScn:'2', schema:'SHOP; DROP'}), /Invalid Oracle schema/);
  const built = buildLogMinerRangeSql({startScn:'100', endScn:'200', schema:'shop', tables:['customers', 'orders']});
  assert.match(built.sql, /V\$LOGMNR_CONTENTS/);
  assert.match(built.sql, /OPERATION_CODE IN \(1, 2, 3, 5, 6, 7, 36\)/);
  assert.equal(built.binds.schema, 'SHOP');
  assert.equal(built.binds.t0, 'CUSTOMERS');

  // Reassemble CSF=1 continuation rows, strip ROWID, discard rolled-back tx, ignore foreign schema, and flag DDL.
  const parsed = collectOracleLogMinerChanges([
    {SCN:'101', COMMIT_SCN:'105', XID:'TX1', OPERATION_CODE:6},
    {SCN:'102', COMMIT_SCN:'105', XID:'TX1', OPERATION_CODE:1, SEG_OWNER:'OTHER', TABLE_NAME:'CUSTOMERS', SQL_REDO:'insert into "OTHER"."CUSTOMERS"("ID","NAME") values (\'9\',\'Ignore\');', ROLLBACK:0, CSF:0},
    {SCN:'103', COMMIT_SCN:'105', XID:'TX1', OPERATION_CODE:1, SEG_OWNER:'SHOP', TABLE_NAME:'CUSTOMERS', SQL_REDO:'insert into "SHOP"."CUSTOMERS"("ID","NAME") values (\'2\',', ROLLBACK:0, CSF:1},
    {SCN:'104', COMMIT_SCN:'105', XID:'TX1', OPERATION_CODE:1, SEG_OWNER:'SHOP', TABLE_NAME:'CUSTOMERS', SQL_REDO:'\'Grace \'\'O\'\' 🚀\');', ROLLBACK:0, CSF:0},
    {SCN:'105', COMMIT_SCN:'105', XID:'TX1', OPERATION_CODE:7, COMMITTED_AT:'2026-12-31T10:00:00Z'},
    {SCN:'106', COMMIT_SCN:'108', XID:'TX2', OPERATION_CODE:6},
    {SCN:'107', COMMIT_SCN:'108', XID:'TX2', OPERATION_CODE:1, SEG_OWNER:'SHOP', TABLE_NAME:'CUSTOMERS', SQL_REDO:'insert into "SHOP"."CUSTOMERS"("ID","NAME") values (\'99\',\'Rolled Back\');', ROLLBACK:0, CSF:0},
    {SCN:'108', COMMIT_SCN:'108', XID:'TX2', OPERATION_CODE:36},
    {SCN:'109', COMMIT_SCN:'111', XID:'TX3', OPERATION_CODE:6},
    {SCN:'110', COMMIT_SCN:'111', XID:'TX3', OPERATION_CODE:3, SEG_OWNER:'SHOP', TABLE_NAME:'CUSTOMERS', SQL_REDO:'update "SHOP"."CUSTOMERS" set "NAME" = \'Ada Updated\' where "ID" = \'1\' and "NAME" = \'Ada\' and ROWID = \'AAAR3q\';', ROLLBACK:0, CSF:0},
    {SCN:'111', COMMIT_SCN:'111', XID:'TX3', OPERATION_CODE:7, COMMITTED_AT:'2026-12-31T10:01:00Z'}
  ], 'SHOP');
  assert.equal(parsed.rolledBackTxCount, 1);
  assert.equal(parsed.schemaDrift, false);
  assert.equal(parsed.messages.length, 6);

  // Feed simulated LogMiner stream through applyPgChanges twice and confirm identical deduped state.
  const run = newRun();
  const seed = {identity:'ora-1', scn:'100', close:async()=>{},
    async *batches(t) { if (t.source === 'CUSTOMERS') yield [{ID:'1', NAME:'Ada'}]; }};
  await stage(db, seed, pgDraft, run, 'migrate');
  const first = await applyPgChanges(db, pgDraft, run, makeSource(parsed.messages, {identity:'ora-1', position:'100'}));
  assert.equal(first.status, 'SYNCED');
  assert.equal(first.metrics.inserted, 1);
  assert.equal(first.metrics.updated, 1);
  const replay = await applyPgChanges(db, pgDraft, run, makeSource(parsed.messages, {identity:'ora-1', position:'100'}));
  assert.equal(replay.metrics.applied, first.metrics.applied);
  assert.equal(replay.metrics.deduplicated, 2);
  const custRows = (await db.query('SELECT id::text, name FROM modernize_' + run.id + '.customers ORDER BY id')).rows;
  assert.deepEqual(custRows, [{id:'1', name:'Ada Updated'}, {id:'2', name:"Grace 'O' 🚀"}]);

  // DDL in expected schema sets schemaDrift=true.
  const drift = collectOracleLogMinerChanges([
    {SCN:'200', XID:'TX4', OPERATION_CODE:5, SEG_OWNER:'SHOP', TABLE_NAME:'CUSTOMERS', SQL_REDO:'ALTER TABLE "SHOP"."CUSTOMERS" ADD (EMAIL VARCHAR2(100))', ROLLBACK:0, CSF:0}
  ], 'SHOP');
  assert.equal(drift.schemaDrift, true);
  assert.equal(drift.ddlEvents.length, 1);
});
