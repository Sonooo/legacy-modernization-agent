const el = id => document.getElementById(id);
const text = (id, value) => { el(id).textContent = value ?? '—'; };
const node = (name,value,cls='') => {
  const item = document.createElement(name);
  item.className = cls;
  item.textContent = value ?? '';
  return item;
};
const titles = {
  EMPTY:['No runs yet','Run modernize run from the project directory to generate your first plan.'],
  REPORTS:['Reports available','These reports predate stage tracking. Start a lifecycle run to see its completion percentage.'],
  RELEASE:['Release checks passed','The recorded run passed all gates. Deployment is a separate step.'],
  BLOCK:['Release blocked','Review the failed stages and release report before retrying.'],
  PAUSED:['Waiting for client approval','Review the plan and open questions. Record approval only after client sign-off.'],
  running:['Modernization in progress','The dashboard follows the latest stage checkpoint.']
};
const label = s => ({RELEASE:'Release',BLOCK:'Blocked',PAUSED:'Paused',REPORTS:'Reports only',
  EMPTY:'Not started',running:'Running',passed:'Passed',pending:'Pending',reused:'Reused',
  paused:'Paused',failed:'Failed',VERIFIED:'Verified',ROLLED_BACK:'Rolled back',FAILED:'Failed',RUNNING:'Running',SYNCED:'Synced'})[s] || 'Unknown';
const stamp = s => s ? new Date(s).toLocaleString() : '';

let opsEnabled = false;
let csrfToken = null;
let operatorUser = null;

function updateAuthUI() {
  el('opsAuth').hidden = !opsEnabled;
  el('opsMode').textContent = opsEnabled ? 'Operations enabled' : 'Read-only monitoring';
  el('footerMode').textContent = opsEnabled ? 'Authenticated operations workspace' : 'Read-only workspace';
  el('loginForm').hidden = Boolean(operatorUser);
  el('sessionBar').hidden = !operatorUser;
  if (operatorUser) text('operatorLabel', operatorUser.name + ' (' + operatorUser.role + ')');
}

async function checkAuth() {
  try {
    const res = await fetch('/api/auth/me');
    if (!res.ok) return;
    const info = await res.json();
    opsEnabled = Boolean(info.operationsEnabled);
    operatorUser = info.authenticated ? info.user : null;
    csrfToken = info.authenticated ? info.csrf : null;
    updateAuthUI();
  } catch {}
}

async function sendJobCommand(runId, action, btn) {
  const key = runId + '-' + action + '-' + Date.now();
  btn.disabled = true;
  try {
    const res = await fetch('/api/jobs/' + runId + '/' + action, {
      method:'POST',
      headers:{'X-CSRF-Token':csrfToken || '', 'Idempotency-Key':key, 'Content-Type':'application/json'},
      body:'{}'
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      if (res.status === 401) { operatorUser = null; csrfToken = null; updateAuthUI(); }
      text('opsMsg', payload.error || 'Command failed');
      return;
    }
    text('opsMsg', 'Job ' + action + ': ' + payload.status + (payload.duplicate ? ' (duplicate ignored)' : ''));
    await refresh();
  } finally { btn.disabled = false; }
}

function draw(data) {
  opsEnabled = Boolean(data.operationsEnabled);
  updateAuthUI();
  text('project',data.project);
  const opts = [new Option('Latest run',''),...data.history.map(r=>new Option(stamp(r.started)+' · '+r.id.slice(0,8),r.id))];
  const select = el('runs');
  const selected = select.value;
  if (Array.from(select.options,o=>o.text).join() !== opts.map(o=>o.text).join()) {
    select.replaceChildren(...opts);
    select.value = selected;
  }
  select.disabled = !data.history.length;
  text('status',label(data.status));
  el('status').className = data.status;
  const active = data.history.find(r=>r.id===data.active);
  text('runId',active ? 'Run '+active.id.slice(0,10) : '');
  el('runId').title = data.active;
  text('prior',active && !active.current ? 'Previous configuration' : '');
  const [headline,next] = titles[data.status] || ['Unknown status','Check the run manifest.'];
  const running = data.stages.find(s=>s.status==='running');
  text('headline',running && data.status==='running' ? running.name+' in progress' : headline);
  text('next',next);
  const pct = data.percent;
  text('percent',pct===null?'—':pct+'%');
  el('meter').setAttribute('stroke-dasharray',(pct||0)+' 100');
  el('meter').setAttribute('visibility',pct ? 'visible':'hidden');
  text('progress',pct===null?'Stage history unavailable':data.done+' of '+data.stages.length+' stages complete');
  text('stageCount',pct===null?'Untracked':data.done+' / '+data.stages.length);
  text('rules',data.rules?.toLocaleString());
  text('questions',data.open);
  text('parity',data.cases && data.matched!=null ? Math.round(100*data.matched/data.cases)+'%' : null);
  text('cases',data.cases!=null ? (data.matched??'—')+' of '+data.cases+' scenarios matched':'No comparison yet');
  el('segments').replaceChildren();
  el('stages').replaceChildren();
  data.stages.forEach((s,i)=>{
    const segment=node('span','',s.status);
    segment.title=s.name+' · '+label(s.status);
    el('segments').append(segment);
    const line=node('li','',s.status);
    line.title=[stamp(s.start),stamp(s.end)].filter(Boolean).join(' — ');
    const mark=['passed','reused'].includes(s.status)?'✓':s.status==='failed'?'!':i+1;
    line.append(node('i',mark),node('span',s.name),node('span',pct===null?'Untracked':label(s.status),'badge'));
    el('stages').append(line);
  });
  const checks=data.checks;
  text('checkCount',checks.length?checks.filter(c=>c.passed).length+' / '+checks.length+' passed':'');
  el('checks').replaceChildren();
  if (!checks.length) el('checks').append(node('p','Results will appear after the coverage stage.','empty'));
  for (const check of checks.sort((a,b)=>Number(a.passed)-Number(b.passed))) {
    const row=node('div','',check.passed?'check passed':'check failed');
    const title=node('div');
    title.append(node('small',check.id),node('span',check.name));
    row.append(title,node('span',check.passed?'Passed':'Failed','badge'));
    el('checks').append(row);
  }
  el('jobs').replaceChildren();
  if (!data.migrations.length) el('jobs').append(node('p','No database staging runs in this workspace.','empty'));
  for (const run of data.migrations) {
    const card=node('article','',run.status);
    const heading=node('div','','line');
    heading.append(node('h2','Run '+run.id.slice(0,10)),node('span',label(run.status),'badge'));
    card.append(heading,node('p',stamp(run.updated)+' · '+(run.phase || 'Preparing')));
    if (run.total && run.loaded!=null && run.status!=='ROLLED_BACK') {
      const bar=node('progress');
      bar.max=run.total;
      bar.value=run.loaded;
      bar.setAttribute('aria-label','Documents loaded');
      card.append(bar,node('p',Math.floor(100*run.loaded/run.total)+'% loaded · '+run.loaded+' of '+run.total+' documents'));
    }
    const telemetry = [
      (run.loaded??'—')+' records loaded',
      (run.batches??'—')+' batches',
      run.verified+' reconciled',
      run.throughput!=null ? run.throughput+' evt/s' : null,
      run.lagMs!=null ? 'lag '+run.lagMs+'ms' : null,
      run.lastPosition ? 'pos '+run.lastPosition : null
    ].filter(Boolean).join(' · ');
    card.append(node('p', telemetry), node('small', run.id));
    if (opsEnabled) {
      const actions = node('div','','ops-actions');
      if (operatorUser && ['operator','admin'].includes(operatorUser.role) && run.status !== 'ROLLED_BACK') {
        for (const [act, lbl] of [['pause','Pause'],['resume','Resume'],['retry','Retry']]) {
          const btn = node('button', lbl, act === 'resume' ? 'action primary' : 'action');
          btn.type = 'button';
          btn.onclick = () => sendJobCommand(run.id, act, btn);
          actions.append(btn);
        }
      }
      const exp = node('a', 'Export evidence', 'action');
      exp.href = '/api/jobs/' + run.id + '/export';
      actions.append(exp);
      card.append(actions);
    }
    el('jobs').append(card);
  }
}

async function loadReview() {
  try {
    const q = el('reviewQuery').value || '';
    const res = await fetch('/api/review?q=' + encodeURIComponent(q));
    if (!res.ok) return;
    const data = await res.json();
    el('reviewList').replaceChildren();
    if (!data.rules.length && !data.questions.length) {
      el('reviewList').append(node('p','No matching review items.','empty'));
      return;
    }
    for (const r of data.rules) {
      const row = node('div','','check');
      const info = node('div');
      info.append(node('small', r.id + ' · ' + r.type), node('span', (r.source || '—') + (r.line ? ':' + r.line : '')));
      row.append(info, node('span', r.status, 'badge'));
      el('reviewList').append(row);
    }
    for (const qItem of data.questions) {
      const row = node('div','','check');
      const info = node('div');
      info.append(node('small', qItem.id), node('span', qItem.question));
      row.append(info, node('span', qItem.status, 'badge'));
      el('reviewList').append(row);
    }
  } catch {}
}

let request;
async function refresh() {
  request?.abort();
  const controller = request = new AbortController();
  try {
    const response = await fetch('/api/status?run='+encodeURIComponent(el('runs').value),{signal:controller.signal});
    if (!response.ok) throw Error();
    draw(await response.json());
    text('live','Live');
    el('live').className='ok';
    el('error').hidden=true;
    text('updated','Refreshed '+new Date().toLocaleTimeString());
  } catch (e) {
    if (controller.signal.aborted) return;
    text('live','Offline');
    el('live').className='';
    el('error').hidden=false;
  }
}

const tabs = ['overview','data','review'];
const panels = {overview:'application', data:'database', review:'reviewPanel'};
function selectTab(active) {
  for (const name of tabs) {
    const isSel = name === active;
    el(name).setAttribute('aria-pressed', String(isSel));
    el(name).setAttribute('aria-selected', String(isSel));
    el(panels[name]).hidden = !isSel;
  }
  if (active === 'review') loadReview();
  else refresh();
}
tabs.forEach((name, idx) => {
  el(name).onclick = () => selectTab(name);
  el(name).onkeydown = ev => {
    if (ev.key === 'ArrowRight') { ev.preventDefault(); const n = tabs[(idx + 1) % tabs.length]; el(n).focus(); selectTab(n); }
    if (ev.key === 'ArrowLeft') { ev.preventDefault(); const n = tabs[(idx + tabs.length - 1) % tabs.length]; el(n).focus(); selectTab(n); }
  };
});

el('loginForm').onsubmit = async ev => {
  ev.preventDefault();
  const token = el('opToken').value;
  const res = await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({token})});
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) { text('opsMsg', payload.error || 'Sign in failed'); return; }
  el('opToken').value = '';
  operatorUser = payload.user;
  csrfToken = payload.csrf;
  text('opsMsg', 'Signed in as ' + operatorUser.name);
  updateAuthUI();
  refresh();
};
el('logoutBtn').onclick = async () => {
  await fetch('/api/auth/logout',{method:'POST'});
  operatorUser = null;
  csrfToken = null;
  text('opsMsg','Signed out');
  updateAuthUI();
  refresh();
};
el('reviewQuery').oninput = loadReview;
el('runs').onchange = refresh;
el('refresh').onclick = refresh;
checkAuth().then(refresh);
setInterval(()=>{if(!document.hidden) refresh();},4000);
