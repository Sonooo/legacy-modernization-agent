// PostgreSQL logical change capture helpers and Oracle capture preflight validation.
const {isDeepStrictEqual} = require('node:util');
const {relational} = require('./database.cjs');

function parseLsn(lsn) {
  if (typeof lsn !== 'string' || !/^[0-9A-Fa-f]+\/[0-9A-Fa-f]+$/.test(lsn))
    throw Error('Invalid LSN format');
  const [hi, lo] = lsn.split('/').map(part => BigInt('0x' + part));
  return (hi << 32n) | lo;
}

function compareLsn(a, b) {
  const left = parseLsn(a), right = parseLsn(b);
  return left < right ? -1 : left > right ? 1 : 0;
}

function parsePgLogicalMessage(message) {
  if (!message || typeof message !== 'object') throw Error('Invalid logical change message');
  const kind = message.kind || message.action || message.op;
  if (kind === 'begin') {
    if (!message.txId || !message.lsn) throw Error('Missing begin txId or lsn');
    return {kind:'begin', txId:String(message.txId), lsn:String(message.lsn)};
  }
  if (kind === 'commit') {
    if (!message.txId || !message.commitLsn) throw Error('Missing commit txId or commitLsn');
    return {
      kind:'commit',
      txId:String(message.txId),
      commitLsn:String(message.commitLsn),
      committedAt:message.committedAt || new Date().toISOString()
    };
  }
  if (['insert','update','delete'].includes(kind)) {
    if (!message.table || !message.txId || !message.lsn) throw Error('Incomplete change event');
    if (kind !== 'delete' && (!message.after || typeof message.after !== 'object'))
      throw Error('Missing after image for ' + kind);
    if (kind === 'delete' && (!message.before || typeof message.before !== 'object'))
      throw Error('Missing before image for delete');
    return {
      kind,
      txId:String(message.txId),
      lsn:String(message.lsn),
      table:String(message.table),
      schemaDigest:message.schemaDigest || null,
      before:message.before ? {...message.before} : null,
      after:message.after ? {...message.after} : null,
      eventId:message.eventId ? String(message.eventId) : null
    };
  }
  throw Error('Unsupported logical message kind: ' + kind);
}

function parseOracleMajorVersion(banner) {
  const text = String(banner || '');
  const rel = /Release\s+(\d+)\./i.exec(text) || /\b(\d+)\.\d+/.exec(text);
  return rel ? Number(rel[1]) : 0;
}

function compareScn(a, b) {
  const sa = String(a ?? '').trim(), sb = String(b ?? '').trim();
  if (!/^\d+$/.test(sa) || !/^\d+$/.test(sb)) throw Error('Invalid Oracle SCN format');
  const left = BigInt(sa), right = BigInt(sb);
  return left < right ? -1 : left > right ? 1 : 0;
}

function classifyOracleCdcError(error) {
  const msg = String(error?.message || error || '');
  const num = Number(error?.errorNum || (/ORA-(\d{5})/i.exec(msg)?.[1] ?? 0));
  const code = num ? 'ORA-' + String(num).padStart(5, '0') : (error?.code || 'ORACLE_ERROR');
  if ([1555, 1291, 1292, 1306, 1334, 1371, 8180].includes(num))
    return {code, reason:'log_expired', resnapshotRequired:true, retryable:false,
      hint:'Archived redo log or undo window expired; increase UNDO_RETENTION / archive retention and resnapshot.'};
  if (num === 1466)
    return {code, reason:'schema_drift', resnapshotRequired:true, retryable:false,
      hint:'Source table definition changed after snapshot SCN; replan and resnapshot.'};
  if ([942, 1031, 6550].includes(num))
    return {code, reason:'permission_denied', resnapshotRequired:false, retryable:false,
      hint:'Grant read-only discovery, FLASHBACK / DBMS_FLASHBACK (or LOGMINING + SELECT_CATALOG_ROLE) to the capture user.'};
  if ([3113, 3114, 3135, 12170, 12514, 12541, 12545].includes(num))
    return {code, reason:'transient_disconnect', resnapshotRequired:false, retryable:true,
      hint:'Oracle connection interrupted; safe to retry from the last committed checkpoint.'};
  return {code, reason:'capture_error', resnapshotRequired:false, retryable:false, hint:msg};
}

const ORACLE_CAPABILITY_SQL = {
  version: "SELECT banner FROM v$version WHERE ROWNUM = 1",
  database: "SELECT log_mode, supplemental_log_data_min, supplemental_log_data_pk, supplemental_log_data_all FROM v$database",
  undo: "SELECT name, value FROM v$parameter WHERE name IN ('undo_retention', 'undo_management')",
  container: "SELECT SYS_CONTEXT('USERENV', 'CON_NAME') FROM dual",
  privileges: "SELECT privilege FROM session_privs",
  roles: "SELECT granted_role FROM user_role_privs"
};

// Probe a live Oracle connection without assuming DBA rights; returns explicit issues on ORA-00942/01031.
async function probeOracleCapabilities(query, options = {}) {
  const method = options.method || 'logminer';
  const probeIssues = [];
  let banner = '', majorVersion = 0, logMode = null, suppMin = null, suppPk = null, suppAll = null;
  let undoRetentionSec = null, undoManagement = null, containerName = null;
  let privileges = [];
  const safeQuery = async (label, sql) => {
    try {
      return await query(sql, []);
    } catch (err) {
      const info = classifyOracleCdcError(err);
      probeIssues.push(label + ' probe failed (' + info.code + '): ' + info.hint);
      return null;
    }
  };
  const verRows = await safeQuery('version', ORACLE_CAPABILITY_SQL.version);
  if (verRows?.[0]?.[0]) {
    banner = String(verRows[0][0]);
    majorVersion = parseOracleMajorVersion(banner);
  }
  const dbRows = await safeQuery('database', ORACLE_CAPABILITY_SQL.database);
  if (dbRows?.[0]) [logMode, suppMin, suppPk, suppAll] = dbRows[0];
  const undoRows = await safeQuery('undo', ORACLE_CAPABILITY_SQL.undo);
  if (undoRows) {
    for (const [k, v] of undoRows) {
      if (String(k).toLowerCase() === 'undo_retention') undoRetentionSec = Number(v);
      if (String(k).toLowerCase() === 'undo_management') undoManagement = String(v).toUpperCase();
    }
  }
  const conRows = await safeQuery('container', ORACLE_CAPABILITY_SQL.container);
  if (conRows?.[0]?.[0]) containerName = String(conRows[0][0]);
  const privRows = await safeQuery('session_privs', ORACLE_CAPABILITY_SQL.privileges);
  if (privRows) privileges.push(...privRows.map(r => String(r[0]).toUpperCase()));
  const roleRows = await safeQuery('user_role_privs', ORACLE_CAPABILITY_SQL.roles);
  if (roleRows) privileges.push(...roleRows.map(r => String(r[0]).toUpperCase()));
  if (options.hasFlashback) privileges.push('FLASHBACK');
  const capabilities = {
    method,
    banner,
    majorVersion,
    containerName,
    archiveLogMode:logMode === 'ARCHIVELOG',
    supplementalLogging:suppMin === 'YES' || suppMin === 'IMPLICIT',
    supplementalLogPk:suppPk === 'YES' ? true : (suppPk === 'NO' ? false : undefined),
    supplementalLogAll:suppAll === 'YES' ? true : (suppAll === 'NO' ? false : undefined),
    undoManagement,
    logRetentionMinutes:undoRetentionSec !== null && Number.isFinite(undoRetentionSec) ? Math.floor(undoRetentionSec / 60) : 0,
    privileges:[...new Set(privileges)],
    licensed:options.licensed,
    trndataEnabled:options.trndataEnabled,
    trailFormat:options.trailFormat,
    archiveRetentionMinutes:options.archiveRetentionMinutes
  };
  const result = validateOracleCapture(capabilities);
  result.issues = [...new Set([...probeIssues, ...result.issues])];
  result.supported = result.issues.length === 0;
  result.capabilities = capabilities;
  return result;
}

// Validate Oracle capture strategy before attempting incremental sync.
function validateOracleCapture(capabilities) {
  const issues = [];
  const warnings = [];
  if (!capabilities || typeof capabilities !== 'object')
    return {supported:false, method:null, issues:['Missing Oracle capture capabilities'], warnings};
  const method = capabilities.method;
  if (!['logminer','goldengate','flashback_poll'].includes(method))
    issues.push('Unsupported Oracle capture method');
  const major = Number(capabilities.majorVersion);
  if (!Number.isInteger(major) || major < 12)
    issues.push('Oracle 12c or newer is required');
  if (method === 'goldengate') {
    if (!capabilities.licensed) issues.push('GoldenGate license confirmation is required');
    if (capabilities.supplementalLogging === false)
      issues.push('Supplemental logging must be enabled for GoldenGate');
    if (capabilities.trndataEnabled === false)
      issues.push('GoldenGate TRANDATA must be enabled on source tables');
    if (capabilities.trailFormat && !['json','avro','canonical'].includes(String(capabilities.trailFormat).toLowerCase()))
      issues.push('Unsupported GoldenGate trail format: ' + capabilities.trailFormat);
  }
  if (method === 'logminer') {
    if (!capabilities.supplementalLogging) issues.push('Supplemental logging must be enabled');
    if (capabilities.supplementalLogPk === false && capabilities.supplementalLogAll === false)
      issues.push('Enable primary-key or ALL-column supplemental logging for reliable UPDATE/DELETE keys');
    else if (capabilities.supplementalLogPk === undefined && capabilities.supplementalLogAll === undefined)
      warnings.push('Confirm PRIMARY KEY or ALL-column supplemental logging is enabled before UPDATE/DELETE capture');
    if (!capabilities.archiveLogMode) issues.push('ARCHIVELOG mode must be enabled');
    for (const priv of ['LOGMINING','SELECT_CATALOG_ROLE']) {
      if (!capabilities.privileges?.includes(priv)) issues.push('Missing Oracle privilege: ' + priv);
    }
    if (capabilities.containerName && capabilities.containerName !== 'CDB$ROOT')
      warnings.push('Running inside PDB ' + capabilities.containerName + ': verify CDB-level LogMiner common user or continuous mining configuration');
  }
  if (method === 'flashback_poll') {
    if (!capabilities.privileges?.includes('FLASHBACK'))
      issues.push('Missing Oracle privilege: FLASHBACK');
    if (capabilities.undoManagement && capabilities.undoManagement !== 'AUTO')
      issues.push('Automatic undo management (UNDO_MANAGEMENT=AUTO) is required for flashback_poll');
    warnings.push('flashback_poll cannot capture intermediate states of rapidly updated/deleted rows between polls');
  }
  const effectiveRetention = capabilities.archiveRetentionMinutes !== undefined
    ? Number(capabilities.archiveRetentionMinutes)
    : Number(capabilities.logRetentionMinutes);
  if (!Number.isFinite(effectiveRetention) || effectiveRetention < 60)
    issues.push('Log or undo retention must be at least 60 minutes');
  else if (effectiveRetention < 1440)
    warnings.push('Retention under 24 hours increases resnapshot risk during long outages or maintenance');
  return {supported:issues.length === 0, method, issues, warnings};
}

function buildLogMinerRangeSql({startScn, endScn, schema, tables = []}) {
  if (!/^\d+$/.test(String(startScn)) || !/^\d+$/.test(String(endScn)))
    throw Error('startScn and endScn must be numeric Oracle SCN strings');
  if (compareScn(startScn, endScn) > 0) throw Error('startScn cannot exceed endScn');
  if (!schema || !/^[A-Za-z0-9_$#]+$/.test(String(schema))) throw Error('Invalid Oracle schema name');
  const binds = {startScn:String(startScn), endScn:String(endScn), schema:String(schema).toUpperCase()};
  let tableClause = '';
  if (tables.length) {
    const names = tables.map((t, i) => {
      if (!/^[A-Za-z0-9_$#]+$/.test(String(t))) throw Error('Invalid Oracle table name');
      binds['t' + i] = String(t).toUpperCase();
      return ':t' + i;
    });
    tableClause = ' AND (OPERATION_CODE IN (6, 7, 36) OR TABLE_NAME IN (' + names.join(', ') + '))';
  }
  const sql =
    'SELECT SCN, COMMIT_SCN, XID, OPERATION_CODE, OPERATION, SEG_OWNER, TABLE_NAME, SQL_REDO, ROLLBACK, CSF, ' +
    'TO_CHAR(SYS_EXTRACT_UTC(FROM_TZ(CAST(TIMESTAMP AS TIMESTAMP), SESSIONTIMEZONE)), \'YYYY-MM-DD"T"HH24:MI:SS"Z"\') AS COMMITTED_AT ' +
    'FROM V$LOGMNR_CONTENTS ' +
    'WHERE SCN >= :startScn AND SCN <= :endScn ' +
    'AND (OPERATION_CODE IN (6, 7, 36) OR SEG_OWNER = :schema)' + tableClause + ' ' +
    'AND OPERATION_CODE IN (1, 2, 3, 5, 6, 7, 36) ' +
    'ORDER BY COMMIT_SCN NULLS LAST, SCN, RS_ID, SSN';
  return {sql, binds};
}

function splitOracleValues(text) {
  const out = [];
  let cur = '', inStr = false, depth = 0;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inStr) {
      cur += ch;
      if (ch === "'" && text[i + 1] === "'") { cur += text[++i]; }
      else if (ch === "'") inStr = false;
      continue;
    }
    if (ch === "'") { inStr = true; cur += ch; continue; }
    if (ch === '(') { depth++; cur += ch; continue; }
    if (ch === ')') { depth = Math.max(0, depth - 1); cur += ch; continue; }
    if (ch === ',' && depth === 0) { out.push(cur.trim()); cur = ''; continue; }
    cur += ch;
  }
  if (cur.trim() || out.length) out.push(cur.trim());
  return out;
}

function unquoteOracleIdent(raw) {
  const trimmed = String(raw || '').trim();
  if (trimmed.startsWith('"') && trimmed.endsWith('"'))
    return trimmed.slice(1, -1).replaceAll('""', '"');
  return trimmed;
}

function parseOracleLiteral(raw) {
  const v = String(raw || '').trim();
  if (/^NULL$/i.test(v)) return null;
  if (/^EMPTY_[CB]LOB\(\)$/i.test(v)) return '';
  if (/^HEXTORAW\(/i.test(v) || /^UNSUPPORTED$/i.test(v))
    throw Error('Unsupported Oracle LogMiner literal: ' + v.slice(0, 32));
  const tsTz = /^TO_TIMESTAMP_TZ\(\s*'((?:''|[^'])*)'\s*,/i.exec(v);
  if (tsTz) return tsTz[1].replaceAll("''", "'").replace(' ', 'T');
  const ts = /^TO_TIMESTAMP\(\s*'((?:''|[^'])*)'\s*,/i.exec(v);
  if (ts) return ts[1].replaceAll("''", "'").replace(' ', 'T');
  const dt = /^TO_DATE\(\s*'((?:''|[^'])*)'\s*,/i.exec(v);
  if (dt) return dt[1].replaceAll("''", "'").replace(' ', 'T');
  if (v.startsWith("'") && v.endsWith("'")) return v.slice(1, -1).replaceAll("''", "'");
  return v;
}

function parseOracleAssignments(clause, sep = ',') {
  const row = {};
  const parts = sep === 'AND'
    ? clause.split(/\s+AND\s+(?=(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\s*(?:=|IS\s+NULL))/i)
    : splitOracleValues(clause);
  for (const part of parts) {
    const nullMatch = /^\s*("(?:""|[^"])+"|[A-Za-z0-9_$#]+)\s+IS\s+NULL\s*$/i.exec(part);
    if (nullMatch) { row[unquoteOracleIdent(nullMatch[1])] = null; continue; }
    const eq = /^\s*("(?:""|[^"])+"|[A-Za-z0-9_$#]+)\s*=\s*([\s\S]+?)\s*$/.exec(part);
    if (eq) row[unquoteOracleIdent(eq[1])] = parseOracleLiteral(eq[2]);
  }
  return row;
}

// Parse one row from V$LOGMNR_CONTENTS into a canonical change message.
function parseOracleLogMinerRow(row, expectedSchema = null) {
  if (!row || typeof row !== 'object') throw Error('Invalid LogMiner row');
  if (Number(row.ROLLBACK) === 1) return null;
  if (Number(row.CSF) === 1) throw Error('LogMiner SQL_REDO continuation row must be concatenated before parsing');
  const opCode = Number(row.OPERATION_CODE);
  const txId = String(row.XID || '');
  const scn = String(row.SCN || '');
  const commitScn = String(row.COMMIT_SCN || scn);
  if (opCode === 6) return {kind:'begin', txId, lsn:scn};
  if (opCode === 7) return {kind:'commit', txId, commitLsn:commitScn, committedAt:row.COMMITTED_AT || new Date().toISOString()};
  if (opCode === 36) return {kind:'rollback', txId, lsn:scn};
  const owner = row.SEG_OWNER ? String(row.SEG_OWNER) : null;
  if (expectedSchema && owner && owner.toUpperCase() !== String(expectedSchema).toUpperCase()) return null;
  const table = row.TABLE_NAME ? String(row.TABLE_NAME) : '';
  const sql = String(row.SQL_REDO || '').trim().replace(/;\s*$/, '');
  if (opCode === 5) return {kind:'ddl', txId, lsn:scn, table, sql};
  if (opCode === 1) {
    const m = /^insert\s+into\s+(?:(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\.)?(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\s*\(([^)]+)\)\s*values\s*\(([\s\S]+)\)$/i.exec(sql);
    if (!m) throw Error('Unsupported LogMiner INSERT SQL_REDO');
    const cols = splitOracleValues(m[1]).map(unquoteOracleIdent);
    const vals = splitOracleValues(m[2]).map(parseOracleLiteral);
    if (cols.length !== vals.length) throw Error('LogMiner INSERT column/value count mismatch');
    return {kind:'insert', txId, lsn:scn, table, before:null, after:Object.fromEntries(cols.map((c, i) => [c, vals[i]])), eventId:null, schemaDigest:null};
  }
  if (opCode === 2) {
    const m = /^delete\s+from\s+(?:(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\.)?(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\s+where\s+([\s\S]+)$/i.exec(sql);
    if (!m) throw Error('Unsupported LogMiner DELETE SQL_REDO');
    const before = parseOracleAssignments(m[1], 'AND');
    delete before.ROWID;
    return {kind:'delete', txId, lsn:scn, table, before, after:null, eventId:null, schemaDigest:null};
  }
  if (opCode === 3) {
    const m = /^update\s+(?:(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\.)?(?:"(?:""|[^"])+"|[A-Za-z0-9_$#]+)\s+set\s+([\s\S]+?)\s+where\s+([\s\S]+)$/i.exec(sql);
    if (!m) throw Error('Unsupported LogMiner UPDATE SQL_REDO');
    const before = parseOracleAssignments(m[2], 'AND');
    delete before.ROWID;
    const after = {...before, ...parseOracleAssignments(m[1], ',')};
    return {kind:'update', txId, lsn:scn, table, before, after, eventId:null, schemaDigest:null};
  }
  return null;
}

// Reassemble CSF=1 continuation rows, discard rolled-back transactions, and flag schema DDL.
function collectOracleLogMinerChanges(rawRows, expectedSchema = null) {
  const merged = [];
  for (const row of rawRows) {
    if (merged.length && Number(merged[merged.length - 1].CSF) === 1) {
      merged[merged.length - 1] = {
        ...merged[merged.length - 1],
        SQL_REDO:String(merged[merged.length - 1].SQL_REDO || '') + String(row.SQL_REDO || ''),
        CSF:row.CSF
      };
    } else {
      merged.push(row);
    }
  }
  const rolledBack = new Set();
  const ddlEvents = [];
  const messages = [];
  for (const row of merged) {
    const ev = parseOracleLogMinerRow(row, expectedSchema);
    if (!ev) continue;
    if (ev.kind === 'rollback') {
      rolledBack.add(ev.txId);
      continue;
    }
    if (ev.kind === 'ddl') {
      ddlEvents.push(ev);
      continue;
    }
    messages.push(ev);
  }
  const filtered = messages.filter(ev => !rolledBack.has(ev.txId));
  return {messages:filtered, rolledBackTxCount:rolledBack.size, ddlEvents, schemaDrift:ddlEvents.length > 0};
}

// Parse stock PostgreSQL `test_decoding` tuples (zero extra DB extensions required).
function parseTestDecodingColumns(segment) {
  const row = {};
  const re = /(?:"((?:""|[^"])+)"|([A-Za-z0-9_]+))\[([^\]]+)\]:('(?:''|[^'])*'|null|[^\s]+)/g;
  let match;
  while ((match = re.exec(segment)) !== null) {
    const col = (match[1] ? match[1].replaceAll('""', '"') : match[2]);
    const colType = match[3].toLowerCase();
    let val = match[4];
    if (val === 'null') val = null;
    else if (val.startsWith("'") && val.endsWith("'")) val = val.slice(1, -1).replaceAll("''", "'");
    if (typeof val === 'string' && colType.startsWith('timestamp')) {
      val = val.replace(' ', 'T').replace(/([+-]\d\d)$/, '$1:00');
    }
    row[col] = val;
  }
  return row;
}

function parseTestDecodingMessage(data, lsn, txId, expectedSchema = null) {
  const text = String(data).trim();
  const beginMatch = /^BEGIN(?:\s+(\d+))?$/.exec(text);
  if (beginMatch) return {kind:'begin', txId:String(beginMatch[1] || txId), lsn:String(lsn)};
  const commitMatch = /^COMMIT(?:\s+(\d+))?$/.exec(text);
  if (commitMatch) return {kind:'commit', txId:String(commitMatch[1] || txId), commitLsn:String(lsn), committedAt:new Date().toISOString()};
  const dmlMatch = /^table\s+(?:(?:"((?:""|[^"])+)"|([A-Za-z0-9_]+))\.)?(?:"((?:""|[^"])+)"|([A-Za-z0-9_]+)):\s+(INSERT|UPDATE|DELETE):\s*(.*)$/.exec(text);
  if (!dmlMatch) return null;
  const schemaName = dmlMatch[1] ? dmlMatch[1].replaceAll('""', '"') : (dmlMatch[2] || null);
  if (expectedSchema && schemaName !== expectedSchema) return null;
  const table = dmlMatch[3] ? dmlMatch[3].replaceAll('""', '"') : dmlMatch[4];
  const op = dmlMatch[5].toLowerCase();
  const body = dmlMatch[6];
  if (op === 'insert') {
    return {kind:'insert', txId:String(txId), lsn:String(lsn), table, after:parseTestDecodingColumns(body), before:null, eventId:null, schemaDigest:null};
  }
  if (op === 'delete') {
    return {kind:'delete', txId:String(txId), lsn:String(lsn), table, before:parseTestDecodingColumns(body), after:null, eventId:null, schemaDigest:null};
  }
  const split = body.split(/\s+new-tuple:\s*/);
  if (split.length === 2 && split[0].startsWith('old-key:')) {
    return {
      kind:'update', txId:String(txId), lsn:String(lsn), table,
      before:parseTestDecodingColumns(split[0].replace(/^old-key:\s*/, '')),
      after:parseTestDecodingColumns(split[1]),
      eventId:null, schemaDigest:null
    };
  }
  return {kind:'update', txId:String(txId), lsn:String(lsn), table, before:null, after:parseTestDecodingColumns(body), eventId:null, schemaDigest:null};
}

async function openPostgresLogicalCapture(uri, report, options = {}, driver = require('pg')) {
  if (!/^postgres(ql)?:\/\//i.test(uri) || !new URL(uri).hostname) throw Error('Invalid database URI');
  const db = new driver.Client({connectionString:uri, connectionTimeoutMillis:10000, statement_timeout:60000});
  const query = async (text, values = []) => (await db.query({text, values, rowMode:'array'})).rows;
  try {
    await db.connect();
    const [[walLevel]] = await query('SHOW wal_level');
    if (walLevel !== 'logical') throw Error('PostgreSQL wal_level must be logical');
    const slot = options.slot;
    if (!slot || !/^[a-z_][a-z0-9_]*$/.test(slot)) throw Error('Specify a valid logical replication slot');
    const slotRows = await query(
      'SELECT plugin, confirmed_flush_lsn::text, wal_status FROM pg_replication_slots WHERE slot_name=$1',
      [slot]
    );
    if (!slotRows.length) throw Error('Replication slot not found: ' + slot);
    const [plugin, confirmedFlushLsn, walStatus] = slotRows[0];
    if (walStatus === 'lost' || walStatus === 'unreserved')
      return {
        expired:true,
        reason:'log_expired',
        slot,
        plugin,
        confirmedFlushLsn,
        close:()=>db.end(),
        async *messages() {}
      };
    const schema = report.schema || 'public';
    const catalog = await relational(query, {engine:'postgres', schema, action:'inspect'});
    const shape = objects => objects.map(({name, type, columns, keys}) => ({
      name, type, keys, columns:columns.map(({profile, ...field}) => field)
    }));
    if (!isDeepStrictEqual(shape(catalog.objects), shape(report.objects)))
      throw Error('Source schema changed');
    const [[database, user, currentLsn]] = await query(
      'SELECT current_database(), current_user, pg_current_wal_lsn()::text'
    );
    return {
      expired:false,
      identity:JSON.stringify([db.host, db.port, database, user, schema, slot]),
      plugin,
      position:confirmedFlushLsn || currentLsn,
      currentLsn,
      close:()=>db.end(),
      async *messages(limit = 500) {
        const rows = await query(
          'SELECT lsn::text, xid::text, data FROM pg_logical_slot_peek_changes($1, NULL, $2)',
          [slot, limit]
        );
        for (const [lsn, xid, data] of rows) {
          if (plugin === 'test_decoding' && typeof data === 'string' && !data.trim().startsWith('{')) {
            const parsed = parseTestDecodingMessage(data, lsn, xid, schema);
            if (parsed) yield parsed;
          } else {
            const parsed = typeof data === 'string' ? JSON.parse(data) : data;
            yield parsePgLogicalMessage({...parsed, lsn, txId:parsed.txId ?? xid});
          }
        }
      }
    };
  } catch (error) {
    await db.end();
    throw error;
  }
}

module.exports = {
  parseLsn, compareLsn, compareScn, parseOracleMajorVersion, classifyOracleCdcError,
  ORACLE_CAPABILITY_SQL, probeOracleCapabilities, buildLogMinerRangeSql, parseOracleLogMinerRow,
  collectOracleLogMinerChanges, parsePgLogicalMessage, parseTestDecodingMessage,
  validateOracleCapture, openPostgresLogicalCapture
};
