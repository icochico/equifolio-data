"""Self-contained HTML ops dashboard (vanilla JS, no build step). Served at
/dashboard; it calls /v1/admin/stats with an admin token entered by the operator
(kept in localStorage)."""

DASHBOARD_HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>findata · metrics dashboard</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 14px/1.5 system-ui, sans-serif; margin: 0; background:#0f1115; color:#e6e6e6; }
  header { padding:16px 24px; border-bottom:1px solid #262a33; display:flex;
           gap:12px; align-items:center; flex-wrap:wrap; }
  h1 { font-size:16px; margin:0; font-weight:600; }
  h2 { font-size:13px; text-transform:uppercase; letter-spacing:.06em; color:#8b93a1; margin:24px 0 8px; }
  main { padding:24px; max-width:1100px; margin:0 auto; }
  input { background:#171a21; border:1px solid #2b303b; color:#e6e6e6; padding:6px 10px; border-radius:6px; }
  button { background:#2d6cdf; color:#fff; border:0; padding:6px 14px; border-radius:6px; cursor:pointer; }
  .cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(160px,1fr)); gap:12px; }
  .card { background:#171a21; border:1px solid #262a33; border-radius:10px; padding:14px 16px; }
  .card .n { font-size:26px; font-weight:700; }
  .card .l { color:#8b93a1; font-size:12px; }
  table { width:100%; border-collapse:collapse; background:#171a21; border-radius:10px; overflow:hidden; }
  th,td { text-align:left; padding:8px 12px; border-bottom:1px solid #22262f; }
  th { color:#8b93a1; font-weight:600; font-size:12px; }
  td.num, th.num { text-align:right; font-variant-numeric:tabular-nums; }
  .ok { color:#4ade80; } .err { color:#f87171; } .stale { color:#fbbf24; }
  #err { color:#f87171; }
</style></head>
<body>
<header>
  <h1>findata · metrics dashboard</h1>
  <input id="tok" type="password" placeholder="admin token" size="24">
  <button onclick="load()">Load</button>
  <span id="err"></span>
</header>
<main id="app"><p style="color:#8b93a1">Enter the admin token and press Load.</p></main>
<script>
const $ = (h) => { const d=document.createElement('div'); d.innerHTML=h; return d.firstElementChild; };
function num(n){ return n==null ? '—' : Number(n).toLocaleString(); }
async function load(){
  const tok = document.getElementById('tok').value || localStorage.getItem('findata_admin') || '';
  localStorage.setItem('findata_admin', tok);
  document.getElementById('err').textContent = '';
  let s, q, hl;
  try {
    const h = { headers: { 'X-Admin-Token': tok } };
    const [rs, rq, rh] = await Promise.all([
      fetch('/v1/admin/stats', h), fetch('/v1/admin/quality', h),
      fetch('/v1/admin/health', h)]);
    if (!rs.ok) throw new Error('HTTP '+rs.status);
    s = await rs.json();
    q = rq.ok ? await rq.json() : { finding_count: 0, findings: [] };
    hl = rh.ok ? await rh.json() : null;
  } catch(e){ document.getElementById('err').textContent = 'load failed: '+e.message; return; }
  render(s, q, hl);
}
function render(s, q, hl){
  const c = s.coverage, cat = s.catalog;
  const cards = [
    ['metrics in catalog', cat.total], ['— of which scores', cat.scores],
    ['metrics with data', c.metrics_with_data], ['coverage', c.pct + '%'],
    ['symbols covered', c.symbols], ['metric rows', num(c.metric_values_rows)],
    ['latest data', c.latest_dt || '—'],
  ].map(([l,n]) => `<div class="card"><div class="n">${typeof n==='number'?num(n):n}</div><div class="l">${l}</div></div>`).join('');

  const tbl = Object.entries(s.tables).map(([t,n]) =>
    `<tr><td>${t}</td><td class="num">${num(n)}</td></tr>`).join('');

  const jobs = s.jobs.map(j => {
    const cls = j.last_status==='ok' ? 'ok' : (j.last_status==='error' ? 'err':'');
    const fresh = j.hours_since_success==null ? '—' :
      (j.hours_since_success>36?'<span class="stale">':'<span>')+j.hours_since_success+'h</span>';
    return `<tr><td>${j.job}</td><td class="${cls}">${j.last_status||'—'}</td>`+
           `<td class="num">${num(j.last_rows)}</td><td>${j.last_finished||'—'}</td><td>${fresh}</td></tr>`;
  }).join('') || '<tr><td colspan=5 style="color:#8b93a1">no runs recorded yet</td></tr>';

  const top = s.top_metrics.map(m =>
    `<tr><td>${m.metric}</td><td class="num">${m.symbols}</td><td class="num">${num(m.rows)}</td></tr>`).join('');

  const qn = (q && q.finding_count) || 0;
  const qhdr = qn ? `<span class="err">${qn} finding${qn>1?'s':''}</span>` : `<span class="ok">clean</span>`;
  const qrows = (q && q.findings || []).map(f => f.kind==='out_of_range' ?
      `<tr><td>${f.symbol}</td><td>${f.metric}</td><td class="num err">${Number(f.value).toFixed(2)}</td>`+
      `<td class="num">[${f.band[0]}, ${f.band[1]}]</td></tr>` :
      `<tr><td colspan=4 class="stale">stale: ${f.detail||('newest '+f.latest_dt+', '+f.age_days+'d old')}</td></tr>`
    ).join('') || '<tr><td colspan=4 class="ok">no issues</td></tr>';

  let health = '';
  if (hl) {
    const badge = hl.healthy ? '<span class="ok">all healthy</span>'
      : `<span class="err">${hl.problems.length} problem(s) — ${hl.status}</span>`;
    const hrows = hl.checks.map(c => {
      const cls = c.state==='ok' ? 'ok' : (c.state==='failing' ? 'err' : 'stale');
      const age = c.age_minutes==null ? '—'
        : (c.age_minutes < 90 ? c.age_minutes+'m' : (c.age_minutes/60).toFixed(1)+'h');
      return `<tr><td>${c.job}</td><td class="${cls}">${c.state}</td>`+
             `<td class="num">${age}</td><td class="num">${c.sla_minutes}m</td>`+
             `<td>${c.detail||''}</td></tr>`;
    }).join('');
    health = `<h2>pipeline health &nbsp; ${badge}</h2><table>`+
      `<tr><th>job</th><th>state</th><th class="num">since ok</th>`+
      `<th class="num">SLA</th><th>detail</th></tr>${hrows}</table>`;
  }

  document.getElementById('app').innerHTML =
    `<div class="cards">${cards}</div>`+
    health+
    `<h2>data quality &nbsp; ${qhdr}</h2><table><tr><th>symbol</th><th>metric</th><th class="num">value</th><th class="num">plausible band</th></tr>${qrows}</table>`+
    `<h2>datasets (row counts)</h2><table><tr><th>table</th><th class="num">rows</th></tr>${tbl}</table>`+
    `<h2>jobs</h2><table><tr><th>job</th><th>last</th><th class="num">rows</th><th>finished</th><th>since ok</th></tr>${jobs}</table>`+
    `<h2>metric coverage (top 30 by symbols)</h2><table><tr><th>metric</th><th class="num">symbols</th><th class="num">rows</th></tr>${top}</table>`;
}
if (localStorage.getItem('findata_admin')) { document.getElementById('tok').value = localStorage.getItem('findata_admin'); load(); }
</script>
</body></html>"""
