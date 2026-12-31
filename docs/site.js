const STAGES = [
  {
    id: 'inventory', num: 1, title: 'Inventory', tag: 'Parse',
    headline: 'Source & Database Script Discovery',
    desc: 'Scans COBOL, SQL, JavaScript, TypeScript, and MERN source trees without executing project modules. Excludes hidden folders, node_modules, and build outputs.',
    cmd: 'modernize scan ./legacy --json',
    artifacts: 'outputs/inventory/SUMMARY.md · inventory.json',
    gate: 'Blocks on missing roots, unreadable encodings, or syntax errors.',
    exit: 'Proceeds automatically'
  },
  {
    id: 'rules', num: 2, title: 'Business Rules', tag: 'Extract',
    headline: 'Version 3 Rule & Workflow Extraction',
    desc: 'Extracts deterministic rule IDs, exact file/line citations, nested branch arms, SQL CASE expressions, Express request workflows, and React API call graphs.',
    cmd: 'modernize run --config project.config.json',
    artifacts: 'outputs/rules/rules.json · workflows.json · business_questions.json',
    gate: 'Unclassified JS or unmapped side effects raise open business questions.',
    exit: 'Proceeds automatically'
  },
  {
    id: 'docs', num: 3, title: 'Documentation', tag: 'Document',
    headline: 'Legacy Architecture & Functionalities',
    desc: 'Synthesizes human-readable architecture docs and workflow narratives grounded directly in extracted provenance so maintainers can confirm real behavior.',
    cmd: 'modernize run --config project.config.json',
    artifacts: 'outputs/docs/LEGACY_ARCHITECTURE.md · LEGACY_FUNCTIONALITIES.md',
    gate: 'Every workflow traces back to extracted rule and branch IDs.',
    exit: 'Proceeds automatically'
  },
  {
    id: 'design', num: 4, title: 'Target Design', tag: 'Architect',
    headline: 'Target Architecture & UX Modernization',
    desc: 'Maps legacy rules to clean NestJS/FastAPI/Next.js modules, defines database schemas and embedding strategies, and plans UI/UX and performance upgrades while keeping business logic identical.',
    cmd: 'modernize data plan --source orders --target postgres',
    artifacts: 'outputs/designs/design_all.md · outputs/data/plans/<id>/plan.md',
    gate: 'Collisions, missing primary keys, or invalid overrides block planning.',
    exit: 'Proceeds automatically'
  },
  {
    id: 'plan', num: 5, title: 'Migration Plan', tag: 'Plan',
    headline: 'Epics, Stories, Gaps & Data Plan',
    desc: 'Produces the reviewable modernization plan, epics, user stories, branch coverage gaps, and exact SHA-256 plan fingerprint before a single target line is built.',
    cmd: 'python scripts/business_review.py --config project.config.json list',
    artifacts: 'outputs/plan/MODERNIZATION_PLAN.md',
    gate: 'All open questions and rule decisions remain visible for business review.',
    exit: 'Proceeds to gate'
  },
  {
    id: 'approval', num: 6, title: 'Client Approval', tag: 'HITL Gate', gateType: 'gate',
    headline: 'Human-in-the-Loop Sign-Off',
    desc: 'Pauses with exit code 2 until an authorized client approves the exact reviewed plan fingerprint. Any edit to source files, mappings, or rules invalidates stale approval.',
    cmd: 'modernize run --approve --by "<Client Name>"',
    artifacts: 'outputs/plan/client_approval.json',
    gate: 'Blocks unauthorized builds; separates business review from approval.',
    exit: 'Exit 2 (PAUSED) until approved'
  },
  {
    id: 'build', num: 7, title: 'Build & Tests', tag: 'Generate',
    headline: 'Code Generation, Adoption & Compilation',
    desc: 'Generates TypeScript/Python services or NestJS + Next.js full-stack workspaces (preserving manual edits via ownership manifests), runs strict compilation and unit tests.',
    cmd: 'modernize resume',
    artifacts: 'outputs/code/antigravity/build_record.json · application-ownership.json',
    gate: 'Conflicting manual edits write to proposals/ and block publication.',
    exit: 'Exit 1 if build or test fails'
  },
  {
    id: 'parity', num: 8, title: 'Parity & Sync', tag: 'Verify',
    headline: 'Behavioral Parity, Data Reconciliation & CDC',
    desc: 'Runs fixtures against legacy and modernized code (plus Playwright browser & DB checks for apps), stages database snapshots transactionally, and replays CDC changes idempotently.',
    cmd: 'modernize parity --old examples --new outputs/code/antigravity',
    artifacts: 'outputs/reports/parity.json · reconciliation.json · performance.json',
    gate: 'Orphans, precision drift, oversized docs, or latency regressions block release.',
    exit: 'Exit 1 on mismatch'
  },
  {
    id: 'coverage', num: 9, title: 'Release Gate', tag: 'Cutover', gateType: 'release',
    headline: 'Coverage, Governance & Cutover Readiness',
    desc: 'Evaluates COV-001 through COV-012 traceability, archives immutable SHA-256 run manifests, checks cutover drill evidence, and emits the final release decision.',
    cmd: 'modernize status --config project.config.json',
    artifacts: 'outputs/reports/release.md · release.json · coverage_all.json',
    gate: 'Requires passing parity, data checks, zero open questions, and signed drills.',
    exit: 'Exit 0 (RELEASE)'
  }
];

const SHOTS = {
  overview: {
    src: './assets/dashboard-overview.png',
    alt: 'Modernize dashboard overview showing 100% completion across 9 stages and 6 passed release checks',
    caption: 'Overview tab: 9-stage lifecycle ring, reused/passed stage history, business rule and open-question counters, behavioral parity score, and COV-001–COV-012 release checks.',
    mobile: false
  },
  migrations: {
    src: './assets/dashboard-migrations.png',
    alt: 'Modernize dashboard data migrations tab showing verified and running jobs with throughput and lag telemetry',
    caption: 'Data migrations tab: Per-job batches, loaded totals, document progress bars, reconciled tables, throughput (evt/s), lag (ms), and last committed checkpoint position.',
    mobile: false
  },
  review: {
    src: './assets/dashboard-review.png',
    alt: 'Modernize dashboard business review tab showing searchable rules with file citations and open business questions',
    caption: 'Business review tab: Searchable rule catalog linking IDs, rule types, source file paths, line numbers, modern status, and open/answered business questions.',
    mobile: false
  },
  mobile: {
    src: './assets/dashboard-mobile.png',
    alt: 'Modernize dashboard responsive mobile layout at 390px viewport',
    caption: 'Responsive mobile view (390px): Stacked cards, compact header, accessible tab navigation, and full stage/check visibility on small screens.',
    mobile: true
  }
};

const INSTALL_SNIPPETS = {
  npm: {
    cmd: `# Install live from npm (Node 24+ & Python 3.10+)
npm install -g legacy-modernization-agent
modernize doctor
modernize init --example
modernize run`,
    note: 'Live on npm (v0.1.0). Or grab a bundled-Python offline tarball from GitHub Releases v0.1.1.'
  },
  pip: {
    cmd: `# Full CLI + dashboard from PyPI (parity with npm)
pip install legacy-modernization-dashboard
modernize doctor && modernize init --example && modernize run
modernize setup --node-deps  # optional: DB/AST/E2E
modernize-dashboard --project ./order-demo --port 8765`,
    note: 'Includes all 18 `modernize` commands + standalone dashboard. Zero Python runtime deps.'
  },
  source: {
    cmd: `git clone https://github.com/Sonooo/legacy-modernization-agent.git
cd legacy-modernization-agent
python -m venv .venv && .\\.venv\\Scripts\\Activate.ps1
python -m pip install pytest build && npm ci
npm test && python -m pytest -q`,
    note: 'Requires Node.js 24+, Python 3.10+, and Chrome for full end-to-end Playwright verification.'
  }
};

const WALKTHROUGHS = {
  npm: [
    { title: 'Install the CLI from npm (or offline GitHub Release)', desc: 'Requires Node.js 24+ and Python 3.10+. For zero-Python machines, download the platform .tgz from GitHub Releases v0.1.1.', cmd: 'npm install -g legacy-modernization-agent\nmodernize doctor' },
    { title: 'Scaffold the bundled COBOL/SQL demo', desc: 'Creates project.config.json, ORDER-VALIDATION.cbl, VALIDATE_ORDER.sql, and parity fixtures with zero external DB needed.', cmd: 'mkdir order-demo && cd order-demo\nmodernize init --example' },
    { title: 'Run discovery, documentation, design & planning', desc: 'Expect exit code 2 (PAUSED) at Stage 6 so you can review outputs/rules/rules.json, questions, and MODERNIZATION_PLAN.md.', cmd: 'modernize run\nmodernize status' },
    { title: 'Approve after client review & verify release', desc: 'Records the SHA-256 plan fingerprint, generates TypeScript/Python code, runs parity + COV checks, and archives evidence.', cmd: 'modernize run --approve --by "Client Approver"\nmodernize verify <RUN_ID>' }
  ],
  pip: [
    { title: 'Install the full CLI & dashboard from PyPI', desc: 'Zero third-party Python runtime dependencies; ships all 18 `modernize` commands plus `modernize-dashboard` inside `modernize_cli/runtime/`.', cmd: 'pip install legacy-modernization-dashboard\nmodernize doctor\nmodernize-dashboard --help' },
    { title: 'Run the lifecycle, review & governance natively', desc: 'Pure-Python commands (init --example, run, resume, verify, audit, parity, validate, review, governance, status, dashboard) work with zero Node.js required.', cmd: 'mkdir order-demo && cd order-demo\nmodernize init --example && modernize run\nmodernize review list && modernize governance sbom' },
    { title: 'Enable DB drivers, JS AST & Playwright (optional)', desc: 'Install pinned Node dependencies into ~/.modernize/node to unlock scan, wizard, data migration/CDC, and E2E checks.', cmd: 'modernize setup --node-deps\nmodernize scan ./legacy --json\nmodernize-dashboard --project ./order-demo --port 8765' }
  ],
  mern: [
    { title: 'Scan existing JS/TS/MERN repositories', desc: 'Static AST discovery classifies Express routes, Mongoose schemas, and React client calls without executing legacy code.', cmd: 'modernize scan ./legacy --json\nmodernize init' },
    { title: 'Audit an existing NestJS + Next.js target', desc: 'Compare extracted workflows with an adopted modernized workspace; writes adoption.md and typed API helper preview.', cmd: 'python scripts/application.py --config project.config.mern.json --validate' },
    { title: 'Generate or update after approval', desc: 'Respects application-ownership.json so manual edits stay protected; conflicting updates land under proposals/.', cmd: 'python scripts/run_lifecycle.py --config project.config.mern.json --approve --by "Client Name"' }
  ],
  data: [
    { title: 'Connect & profile the source read-only', desc: 'Supply credentials via environment variables (never in config JSON). Works for Oracle, PostgreSQL, and MongoDB.', cmd: 'modernize data check --source orders\nmodernize data profile --source orders --sample 200\nmodernize data assess --source orders --target postgres' },
    { title: 'Generate and review the migration plan', desc: 'Produces field mappings, dependency-first load order, MongoDB validators, and blocking diagnostics.', cmd: 'modernize data plan --source orders --target postgres --mapping mapping.json' },
    { title: 'Stage, resume, verify, or roll back', desc: 'Uses transactional batch checkpoints (Oracle AS OF SCN / PG repeatable read) into an isolated staging schema.', cmd: 'modernize data migrate --plan PLAN_ID --destination stage --confirm PLAN_ID --by "Reviewer"\nmodernize data resume --run RUN_ID --confirm RUN_ID --by "Reviewer"\nmodernize data verify --run RUN_ID\nmodernize data rollback --run RUN_ID --confirm RUN_ID --by "Reviewer"' }
  ],
  ops: [
    { title: 'Launch authenticated operations dashboard', desc: 'Monitoring remains read-only by default. Opt in to RBAC-protected pause/resume/retry actions with operator tokens.', cmd: 'set MODERNIZE_OPERATOR_TOKENS=[{"name":"ops","role":"operator","token":"<secret>"}]\nmodernize-dashboard --enable-operations --port 8765' },
    { title: 'Run governance & SBOM exports', desc: 'Generate HMAC-SHA256 signed manifests, checksums, license inventory, and redacted audit bundles.', cmd: 'python scripts/governance.py sbom > sbom.json\npython scripts/governance.py manifest --dir dist --key-env SIGNING_KEY' },
    { title: 'Rehearse cutover & rollback', desc: 'Verify checklist gates, shadow traffic limits, and separate pre-write vs post-write reverse-sync recovery drills.', cmd: 'python -m pytest tests/test_cutover.py -q' }
  ]
};

const ORACLE_STRATEGIES = {
  logminer: {
    title: 'Oracle LogMiner (12c–23ai/26ai ARCHIVELOG)',
    summary: 'Zero extra license cost on Enterprise/Standard Edition when ARCHIVELOG and supplemental logging are enabled. Recommended default for Oracle-to-PostgreSQL incremental CDC.',
    reqs: [
      'Oracle 12c or newer (banner parser safely reads Release 23.26.4.0.0 as 23, not 26)',
      'LOG_MODE = ARCHIVELOG with archive retention >= 60 min (24h+ recommended)',
      'SUPPLEMENTAL_LOG_DATA_MIN = YES/IMPLICIT plus PK or ALL-column supplemental logging',
      'Privileges: LOGMINING, SELECT_CATALOG_ROLE, SELECT on V$LOGMNR_CONTENTS',
      'In multitenant PDBs: confirm CDB$ROOT common user or continuous mining setup'
    ],
    sql: `-- Run as SYSDBA on the licensed Oracle instance
SHUTDOWN IMMEDIATE;
STARTUP MOUNT;
ALTER DATABASE ARCHIVELOG;
ALTER DATABASE OPEN;
ALTER DATABASE ADD SUPPLEMENTAL LOG DATA;
ALTER DATABASE ADD SUPPLEMENTAL LOG DATA (PRIMARY KEY) COLUMNS;
-- Recommended for full before/after UPDATE images:
-- ALTER DATABASE ADD SUPPLEMENTAL LOG DATA (ALL) COLUMNS;
GRANT LOGMINING, SELECT_CATALOG_ROLE TO modernize_cdc;`
  },
  goldengate: {
    title: 'Oracle GoldenGate (Licensed Trail Capture)',
    summary: 'High-throughput enterprise CDC option for busy RAC/Exadata workloads where LogMiner overhead is undesirable. Requires explicit license attestation before preflight passes.',
    reqs: [
      'Oracle 12c or newer with confirmed GoldenGate license',
      'Supplemental logging enabled at database level',
      'TRANDATA enabled on every replicated source table',
      'Supported trail format: json, avro, or canonical'
    ],
    sql: `-- Verify Oracle database prerequisites before Extract setup
SELECT log_mode, supplemental_log_data_min,
       supplemental_log_data_pk, supplemental_log_data_all
FROM v$database;

-- In GGSCI / Admin Client
ADD TRANDATA SHOP.CUSTOMERS
ADD TRANDATA SHOP.ORDERS`
  },
  flashback_poll: {
    title: 'Flashback Poll (Zero-LogMiner Fallback)',
    summary: 'Uses Oracle Flashback Query (AS OF SCN) to extract consistent snapshots on environments without ARCHIVELOG or LogMiner access. Cannot capture intermediate changes between polls.',
    reqs: [
      'Oracle 12c or newer with UNDO_MANAGEMENT = AUTO',
      'UNDO_RETENTION >= 3600 seconds (60+ min; default Oracle Free is 900s)',
      'EXECUTE ON SYS.DBMS_FLASHBACK (must be granted by SYSDBA) + FLASHBACK table access',
      'Best for batch catch-up or low-churn tables rather than sub-second CDC'
    ],
    sql: `-- Run as SYSDBA inside target PDB (e.g. FREEPDB1)
ALTER SESSION SET CONTAINER = FREEPDB1;
ALTER SYSTEM SET undo_retention = 3600 SCOPE=BOTH;
GRANT EXECUTE ON SYS.DBMS_FLASHBACK TO modernize_ro;
-- Verify with built-in capability probe:
-- probeOracleCapabilities(query, { method: 'flashback_poll', hasFlashback: true })`
  }
};

const COMMANDS = [
  { cmd: 'modernize scan [dir] [--json]', cat: 'Discovery', desc: 'Detect languages, frameworks, and DB hints without executing project code.' },
  { cmd: 'modernize init [--wizard|--example|--defaults]', cat: 'Setup', desc: 'Create starter configuration, run interactive setup, or scaffold the COBOL/SQL demo.' },
  { cmd: 'modernize doctor | setup [--browser]', cat: 'Setup', desc: 'Verify bundled CPython runtime, pinned Node deps, and optional Playwright Chromium.' },
  { cmd: 'modernize run [--approve --by "Name"]', cat: 'Lifecycle', desc: 'Run the 9-stage pipeline; pauses with exit 2 until authorized client approval.' },
  { cmd: 'modernize resume [RUN_ID]', cat: 'Lifecycle', desc: 'Resume from the first changed stage while reusing verified checkpoint artifacts.' },
  { cmd: 'modernize verify RUN_ID', cat: 'Audit', desc: 'Verify SHA-256 digests across an archived run manifest.' },
  { cmd: 'modernize parity --old DIR --new DIR', cat: 'Testing', desc: 'Re-run fixture comparisons against a generated or custom runner.' },
  { cmd: 'modernize validate', cat: 'Testing', desc: 'Run COV-001–COV-012 coverage checks using existing evidence.' },
  { cmd: 'modernize status', cat: 'Audit', desc: 'Print latest release decision and report path.' },
  { cmd: 'modernize dashboard [--port PORT] [--no-open]', cat: 'UI', desc: 'Open the local read-only workspace dashboard (or modernize-dashboard via pip).' },
  { cmd: 'modernize-dashboard --enable-operations', cat: 'Ops', desc: 'Enable RBAC/CSRF-protected SSE monitoring, pause, resume, retry, and evidence export.' },
  { cmd: 'modernize data check|inspect|profile|assess', cat: 'Data', desc: 'Read-only Oracle, PostgreSQL, or MongoDB discovery and target readiness scoring.' },
  { cmd: 'modernize data plan --source S --target T', cat: 'Data', desc: 'Generate type mappings, load order, MongoDB validators, and dry-run previews.' },
  { cmd: 'modernize data migrate|resume|verify|rollback', cat: 'Data', desc: 'Transactional staging load, checkpoint resume, snapshot verification, and cleanup.' },
  { cmd: 'modernize workspace | config show|check|set', cat: 'Workspace', desc: 'Inspect resolved workspace root, validate settings, or safely update keys.' },
  { cmd: 'modernize history [RUN_ID] [--json]', cat: 'Audit', desc: 'Browse archived lifecycle attempts, resume lineage, and config drift.' },
  { cmd: 'python scripts/business_review.py', cat: 'Review', desc: 'Search, filter, resolve business questions, and invalidate stale approvals.' },
  { cmd: 'python scripts/governance.py sbom|manifest', cat: 'Enterprise', desc: 'Emit SBOM, dependency/license inventories, and HMAC-SHA256 signed manifests.' }
];

function copyText(text, btn) {
  navigator.clipboard?.writeText(text).then(() => {
    const old = btn.textContent;
    btn.textContent = 'Copied!';
    setTimeout(() => { btn.textContent = old; }, 1400);
  }).catch(() => {});
}

function renderCodeBlock(code) {
  const box = document.createElement('div');
  box.className = 'code-box';
  const pre = document.createElement('pre');
  pre.textContent = code;
  const btn = document.createElement('button');
  btn.className = 'copy-btn';
  btn.type = 'button';
  btn.textContent = 'Copy';
  btn.addEventListener('click', () => copyText(code, btn));
  box.append(pre, btn);
  return box;
}

// Theme toggle
const themeBtn = document.getElementById('themeToggle');
const savedTheme = localStorage.getItem('mod-docs-theme');
if (savedTheme === 'dark') document.documentElement.dataset.theme = 'dark';
themeBtn?.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = next;
  localStorage.setItem('mod-docs-theme', next);
  themeBtn.textContent = next === 'dark' ? '☀' : '☾';
});
if (themeBtn && document.documentElement.dataset.theme === 'dark') themeBtn.textContent = '☀';

// Mobile nav
const menuBtn = document.getElementById('menuBtn');
const navLinks = document.getElementById('navLinks');
menuBtn?.addEventListener('click', () => {
  navLinks.classList.toggle('open');
  menuBtn.setAttribute('aria-expanded', String(navLinks.classList.contains('open')));
});

// Hero install tabs
const installBox = document.getElementById('heroInstallBox');
const installNote = document.getElementById('heroInstallNote');
function setInstallTab(key) {
  document.querySelectorAll('[data-install]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.install === key)));
  const info = INSTALL_SNIPPETS[key];
  installBox.replaceChildren(renderCodeBlock(info.cmd));
  installNote.textContent = info.note;
}
document.querySelectorAll('[data-install]').forEach(btn => btn.addEventListener('click', () => setInstallTab(btn.dataset.install)));
setInstallTab('npm');

// Interactive lifecycle
const stageTrack = document.getElementById('stageTrack');
const stageDetail = document.getElementById('stageDetail');
let activeStageIdx = 5;
let playTimer = null;

function renderStageDetail(idx) {
  activeStageIdx = idx;
  const s = STAGES[idx];
  stageTrack.querySelectorAll('.stage-node').forEach((n, i) => {
    n.classList.toggle('active', i === idx);
    n.setAttribute('aria-selected', String(i === idx));
  });
  const left = document.createElement('div');
  const badge = document.createElement('span');
  badge.className = 'badge ' + (s.gateType === 'gate' ? 'warn' : s.gateType === 'release' ? 'ok' : 'info');
  badge.textContent = 'Stage ' + s.num + ' · ' + s.tag;
  const h = document.createElement('h3');
  h.style.margin = '10px 0 8px';
  h.textContent = s.headline;
  const p = document.createElement('p');
  p.style.margin = '0 0 14px';
  p.style.color = 'var(--muted)';
  p.textContent = s.desc;
  left.append(badge, h, p, renderCodeBlock(s.cmd));

  const right = document.createElement('div');
  right.className = 'detail-meta';
  for (const [k, v] of [['Artifacts', s.artifacts], ['Gate Condition', s.gate], ['Outcome / Exit', s.exit]]) {
    const row = document.createElement('div');
    row.className = 'meta-row';
    const sm = document.createElement('small');
    sm.textContent = k;
    const val = document.createElement('code');
    val.textContent = v;
    row.append(sm, val);
    right.append(row);
  }
  stageDetail.replaceChildren(left, right);
}

STAGES.forEach((s, i) => {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.role = 'tab';
  btn.className = 'stage-node ' + (s.gateType || '');
  const idx = document.createElement('span');
  idx.className = 'idx';
  idx.textContent = String(s.num);
  const title = document.createElement('strong');
  title.textContent = s.title;
  const tag = document.createElement('small');
  tag.textContent = s.tag;
  btn.append(idx, title, tag);
  btn.addEventListener('click', () => {
    if (playTimer) { clearInterval(playTimer); playTimer = null; playBtn.textContent = '▶ Play walkthrough'; }
    renderStageDetail(i);
  });
  stageTrack.append(btn);
});
renderStageDetail(5);

const playBtn = document.getElementById('playLifecycle');
playBtn?.addEventListener('click', () => {
  if (playTimer) {
    clearInterval(playTimer);
    playTimer = null;
    playBtn.textContent = '▶ Play walkthrough';
    return;
  }
  playBtn.textContent = '⏸ Stop walkthrough';
  let i = (activeStageIdx + 1) % STAGES.length;
  renderStageDetail(i);
  playTimer = setInterval(() => {
    i = (i + 1) % STAGES.length;
    renderStageDetail(i);
  }, 2400);
});

// Feature filters
document.querySelectorAll('[data-filter]').forEach(btn => {
  btn.addEventListener('click', () => {
    const filter = btn.dataset.filter;
    document.querySelectorAll('[data-filter]').forEach(b => b.setAttribute('aria-pressed', String(b === btn)));
    document.querySelectorAll('.feature-card').forEach(card => {
      card.classList.toggle('hidden', filter !== 'all' && card.dataset.cat !== filter);
    });
  });
});

// Screenshot gallery + lightbox
const shotImg = document.getElementById('shotImg');
const shotCaption = document.getElementById('shotCaption');
const lightbox = document.getElementById('lightbox');
const lightboxImg = document.getElementById('lightboxImg');
function setShot(key) {
  document.querySelectorAll('[data-shot]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.shot === key)));
  const s = SHOTS[key];
  shotImg.src = s.src;
  shotImg.alt = s.alt;
  shotImg.classList.toggle('mobile-preview', s.mobile);
  shotCaption.textContent = s.caption;
}
document.querySelectorAll('[data-shot]').forEach(btn => btn.addEventListener('click', () => setShot(btn.dataset.shot)));
setShot('overview');
shotImg?.addEventListener('click', () => {
  lightboxImg.src = shotImg.src;
  lightboxImg.alt = shotImg.alt;
  lightbox.classList.add('open');
});
document.getElementById('lightboxClose')?.addEventListener('click', () => lightbox.classList.remove('open'));
lightbox?.addEventListener('click', e => { if (e.target === lightbox) lightbox.classList.remove('open'); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') lightbox?.classList.remove('open'); });

// Walkthrough tabs
const guidePanel = document.getElementById('guidePanel');
function setGuide(key) {
  document.querySelectorAll('[data-guide]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.guide === key)));
  const list = document.createElement('div');
  list.className = 'step-list';
  WALKTHROUGHS[key].forEach((step, idx) => {
    const item = document.createElement('div');
    item.className = 'step-item';
    const num = document.createElement('div');
    num.className = 'step-num';
    num.textContent = String(idx + 1);
    const body = document.createElement('div');
    const h = document.createElement('h4');
    h.textContent = step.title;
    const p = document.createElement('p');
    p.textContent = step.desc;
    body.append(h, p, renderCodeBlock(step.cmd));
    item.append(num, body);
    list.append(item);
  });
  guidePanel.replaceChildren(list);
}
document.querySelectorAll('[data-guide]').forEach(btn => btn.addEventListener('click', () => setGuide(btn.dataset.guide)));
setGuide('npm');

// Oracle CDC strategy selector
const oraclePanel = document.getElementById('oraclePanel');
function setOracle(key) {
  document.querySelectorAll('[data-oracle]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.oracle === key)));
  const o = ORACLE_STRATEGIES[key];
  const grid = document.createElement('div');
  grid.className = 'oracle-grid';
  const left = document.createElement('div');
  const h = document.createElement('h3');
  h.style.margin = '0 0 6px';
  h.textContent = o.title;
  const p = document.createElement('p');
  p.style.margin = '0';
  p.style.color = 'var(--muted)';
  p.style.fontSize = '14px';
  p.textContent = o.summary;
  const ul = document.createElement('ul');
  ul.className = 'check-list';
  o.reqs.forEach(r => {
    const li = document.createElement('li');
    li.textContent = r;
    ul.append(li);
  });
  left.append(h, p, ul);
  const right = document.createElement('div');
  const lbl = document.createElement('small');
  lbl.style.fontWeight = '700';
  lbl.style.color = 'var(--muted)';
  lbl.style.display = 'block';
  lbl.style.marginBottom = '8px';
  lbl.textContent = 'Prerequisite SQL & Probe';
  right.append(lbl, renderCodeBlock(o.sql));
  grid.append(left, right);
  oraclePanel.replaceChildren(grid);
}
document.querySelectorAll('[data-oracle]').forEach(btn => btn.addEventListener('click', () => setOracle(btn.dataset.oracle)));
setOracle('logminer');

// Searchable CLI reference
const cmdBody = document.getElementById('cmdBody');
const cmdSearch = document.getElementById('cmdSearch');
function renderCommands(q = '') {
  const needle = q.trim().toLowerCase();
  const rows = COMMANDS.filter(c => !needle || c.cmd.toLowerCase().includes(needle) || c.cat.toLowerCase().includes(needle) || c.desc.toLowerCase().includes(needle));
  cmdBody.replaceChildren(...rows.map(c => {
    const tr = document.createElement('tr');
    const td1 = document.createElement('td');
    const code = document.createElement('code');
    code.textContent = c.cmd;
    td1.append(code);
    const td2 = document.createElement('td');
    const badge = document.createElement('span');
    badge.className = 'badge info';
    badge.textContent = c.cat;
    td2.append(badge);
    const td3 = document.createElement('td');
    td3.textContent = c.desc;
    tr.append(td1, td2, td3);
    return tr;
  }));
}
cmdSearch?.addEventListener('input', e => renderCommands(e.target.value));
renderCommands();
