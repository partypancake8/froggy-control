// Froggy motor page, Results view: pick a saved trial and see the holding force it took.
// Read only: this file only ever GETs /api/trials and /api/trials/<id>.json. It never sends anything that moves or
// configures the motor. The sums match froggy_results.py (tested there against hand worked numbers):
//   w = 2 pi rpm / 60 (rad/s), a = w^2 r (m/s^2), F = m a (N), a / g = force as a multiple of body weight.
// Hooked into the page by one entry in the view switch (#viewseg a[data-view=results]) and one empty
// <main id="respanel">; app.js knows nothing about it. Leaving the view by the Motor or Lab entry is app.js's
// own setView, which also puts the E-STOP back where it belongs.
(function () {
  'use strict';
  var API = String(window.FROGGY_API || '').replace(/\/$/, '');
  var G0 = 9.80665, DEFAULT_RADIUS_MM = 76.2, INPUT_KEY = 'froggy-results-inputs', VIEW_KEY = 'froggy-view';
  var $ = function (id) { return document.getElementById(id); };
  var panel = $('respanel'), seg = $('viewseg');
  if (!panel || !seg) return;

  // ---------- maths (same as froggy_results.py) ----------
  function omega(rpm) { return 2 * Math.PI * rpm / 60; }
  function accel(rpm, rmm) { var w = omega(rpm); return w * w * rmm / 1000; }
  function posNum(v) {
    if (v == null || v === '') return null;
    var f = typeof v === 'number' ? v : parseFloat(String(v).replace(',', '.'));
    return isFinite(f) && f > 0 ? f : null;
  }
  function colIdx(rec, name) { var c = (rec.meta && rec.meta.columns) || []; var i = c.indexOf(name); return i < 0 ? null : i; }
  function series(rec) {
    var it = colIdx(rec, 't_s'), ic = colIdx(rec, 'rpm_cmd'), ie = colIdx(rec, 'rpm_encoder');
    var t = [], c = [], e = [], u = [];
    (rec.samples || []).forEach(function (row) {
      var tv = it == null ? null : row[it]; if (tv == null) return;
      var cv = ic == null ? null : row[ic], ev = ie == null ? null : row[ie];
      t.push(tv); c.push(cv); e.push(ev); u.push(ev != null ? ev : cv);
    });
    return { t: t, c: c, e: e, u: u };
  }
  function peak(rec) {
    var s = series(rec), srcs = [s.e, s.c];
    for (var k = 0; k < srcs.length; k++) {
      var best = null, bt = null;
      for (var i = 0; i < s.t.length; i++) { var v = srcs[k][i]; if (v != null && (best == null || v > best)) { best = v; bt = s.t[i]; } }
      if (best != null) return { rpm: best, t_s: bt };
    }
    return { rpm: null, t_s: null };
  }
  function release(rec) {
    var m = rec.meta || {}, a = m.auto_slip;
    if (a && typeof a === 'object' && a.t_s != null && a.rpm != null) {
      var d = null;
      if (a.arrived_t_s != null) d = a.arrived_t_s - a.t_s;
      else if (a.fire_t_s != null) d = a.fire_t_s - a.t_s + (a.delay_s || 0);
      return { t_s: a.t_s, rpm: a.rpm, source: 'detector', label: a.detector === 'presence' ? 'frog gone (detector)' : 'detector saw the slip',
               stop_delay_s: d == null ? null : Math.round(d * 1000) / 1000 };
    }
    var lab = m.lab && typeof m.lab === 'object' ? m.lab : {};
    if (lab.slip_t_s != null && lab.slip_rpm != null) {
      return { t_s: lab.slip_t_s, rpm: lab.slip_rpm, source: 'lab', label: 'slip marked (' + (lab.slip_source || 'button') + ')', stop_delay_s: null };
    }
    var ev = (rec.events || []).filter(function (x) { return (x.kind === 'slip' || x.kind === 'auto_slip') && x.rpm != null; })[0];
    if (ev) return { t_s: ev.slip_t_s != null ? ev.slip_t_s : ev.t_s, rpm: ev.rpm, source: 'event', label: 'slip event', stop_delay_s: null };
    return null;
  }
  function compute(rec, massG, radiusMm) {
    var m = rec.meta || {}, rel = release(rec), pk = rel ? null : peak(rec);
    var rpm = rel ? rel.rpm : pk.rpm, out = {
      released: !!rel, release: rel, rpm: rpm, t_s: rel ? rel.t_s : pk.t_s, ramp_s: m.accel_s, target_rpm: m.rpm,
      stop_delay_s: rel ? rel.stop_delay_s : null, mass_g: massG, radius_mm: radiusMm,
      accel: null, g: null, force_N: null, per_gram_N: null };
    if (rpm != null && radiusMm != null) {
      var a = accel(rpm, radiusMm);
      out.accel = a; out.g = a / G0; out.per_gram_N = a / 1000;
      if (massG != null) out.force_N = massG / 1000 * a;
    }
    return out;
  }

  // ---------- small helpers ----------
  function fmt(v, d) {
    if (v == null || !isFinite(v)) return '--';
    var t = Number(v).toFixed(d);
    return /^-0(\.0+)?$/.test(t) ? t.slice(1) : t;
  }
  function sig(v, n) {        // a readable number of decimals for values from 0.001 to 1000s
    if (v == null || !isFinite(v)) return '--';
    var a = Math.abs(v), d = a >= 100 ? 1 : a >= 10 ? 2 : a >= 1 ? 3 : 4;
    return fmt(v, n == null ? d : n);
  }
  function sigN(v) {         // a force in newtons to 3 significant figures, never 0.00 for a nonzero force
    if (v == null || !isFinite(v)) return '--';
    if (v === 0) return '0';
    var d = Math.max(0, Math.min(8, 2 - Math.floor(Math.log10(Math.abs(v)))));
    return fmt(v, d);
  }
  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function idEpoch(id) {
    var m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})\.(\d{3})Z/.exec(id || '');
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6], +m[7]) / 1000 : null;
  }
  function when(epoch) {
    if (epoch == null || !isFinite(epoch)) return '--';
    var d = new Date(epoch * 1000);
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' +
      pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  function cssVar(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  var CAUSE = { stop: 'stopped', complete: 'finished', estop: 'e-stop', alarm: 'driver alarm', exit: 'program closed', fault: 'fault' };
  function outcome(t) {
    if (t.lab && t.lab.outcome) return t.lab.outcome;
    if (t.lab && t.lab.slip_rpm != null) return 'slipped';
    return CAUSE[t.stop_cause] || t.stop_cause || '--';
  }
  function peakRpm(t) { return t.max_rpm_encoder != null ? t.max_rpm_encoder : t.max_rpm_cmd; }
  function loadInputs() { try { return JSON.parse(localStorage.getItem(INPUT_KEY) || '{}') || {}; } catch (e) { return {}; } }
  function saveInputs(o) { try { localStorage.setItem(INPUT_KEY, JSON.stringify(o)); } catch (e) { /* storage blocked */ } }
  function ic(name) {
    return '<svg class="ic" aria-hidden="true" focusable="false"><use href="vendor/tabler-icons/sprite.svg#ti-' + name + '"></use></svg>';
  }

  // ---------- markup ----------
  function tile(id, label, unit) {
    return '<div class="rstile" id="' + id + 't"><span class="rslbl" id="' + id + 'l">' + label + '</span>' +
      '<span class="rsval"><b id="' + id + '">--</b><span class="rsunit">' + unit + '</span></span><span class="rssub" id="' + id + 's"></span></div>';
  }
  panel.innerHTML =
    '<div class="resleft" id="resleft">' +
    '<section class="grp respick" id="respick" aria-label="Pick a trial"><h2 class="cap">Pick a trial</h2>' +
      '<div class="tblwrap"><table class="ttbl rstbl" id="restbl" aria-label="Saved trials, newest first">' +
        '<thead><tr><th>Date and time / ID</th><th>Outcome</th><th class="n">Peak rpm</th></tr></thead>' +
        '<tbody id="restbody"><tr class="empty"><td colspan="3">Loading the saved trials</td></tr></tbody></table></div>' +
      '<div class="rsbtns"><button type="button" class="pb" id="resrefresh">' + ic('refresh') + 'Refresh list</button></div>' +
    '</section>' +
    '<section class="grp resinfo" id="resinfo" aria-label="Trial details"><h2 class="cap">Trial details</h2><dl id="rs_info"><dd>Pick a trial above.</dd></dl>' +
      '<p class="rsmsg" id="rs_msg" role="status" aria-live="polite"></p></section>' +
    '</div>' +
    '<section class="grp resnums" id="resnums" aria-label="Holding force"><h2 class="cap">Holding force</h2>' +
      '<div class="rsin">' +
        '<label class="rsf" for="rs_mass"><span class="flbl">Mass</span><span class="numf"><input id="rs_mass" type="text" inputmode="decimal" autocomplete="off"><span class="unit">g</span></span></label>' +
        '<span class="rsfrom" id="rs_massfrom"></span>' +
        '<label class="rsf" for="rs_radius"><span class="flbl">Radius from axis</span><span class="numf"><input id="rs_radius" type="text" inputmode="decimal" autocomplete="off"><span class="unit">mm</span></span></label>' +
        '<span class="rsfrom" id="rs_radfrom"></span>' +
        '<button type="button" class="pb" id="rs_csv" disabled>' + ic('file-type-csv') + 'Download CSV</button>' +
      '</div>' +
      '<div class="rsgrid">' +
        '<div class="rstile force" id="rs_forcet"><span class="rslbl" id="rs_forcel">Holding force at release</span>' +
          '<span class="rsval"><b id="rs_force">--</b><span class="rsunit">N</span></span>' +
          '<span class="rssub" id="rs_forces"></span></div>' +
        tile('rs_rpm', 'Speed at release', 'rpm') + tile('rs_bw', 'Body weights', 'x') +
        tile('rs_acc', 'Acceleration', 'm/s<sup>2</sup>') + tile('rs_trel', 'Time to release', 's') +
        tile('rs_ramp', 'Ramp time', 's') + tile('rs_delay', 'Stop delay', 's') +
      '</div>' +
      '<p class="rsformula" id="rs_formula">Formula: F = m &times; &omega;<sup>2</sup> &times; r, &omega; = 2&pi; &times; rpm / 60 in rad/s, m in kg, r in m</p>' +
    '</section>' +
    '<section class="grp resgraphs" id="resgraphs" aria-label="Graphs"><h2 class="cap">Graphs</h2>' +
      '<div class="rshead"><span class="rslegend"><span class="sw cmd"></span>Commanded <span class="sw enc"></span>Measured ' +
        '<span class="sw rel"></span><span id="rs_relnote">Release</span></span></div>' +
      '<div class="rschart" id="rs_c1"></div>' +
      '<div class="rschart" id="rs_c2"></div>' +
    '</section>' +
    '<div class="resside" id="resside">' +
      '<section class="grp resshots" id="resshots" aria-label="Frog gone pictures"><h2 class="cap">Frog gone pictures</h2>' +
        '<div class="rsshots" id="rs_shots"><p class="rsnoshot">Pick a trial to see its pictures.</p></div></section>' +
    '</div>';

  var el = {
    body: $('restbody'), refresh: $('resrefresh'), mass: $('rs_mass'), radius: $('rs_radius'), massFrom: $('rs_massfrom'),
    radFrom: $('rs_radfrom'), csv: $('rs_csv'), c1: $('rs_c1'), c2: $('rs_c2'), relNote: $('rs_relnote'), info: $('rs_info'),
    msg: $('rs_msg'), side: $('resside'), shots: $('rs_shots')
  };
  var st = { on: false, list: [], sel: null, rec: null, res: null, plots: [], timer: null, loadSeq: 0 };
  window.froggyResults = st;      // read by ui/test_results_ui.py (chart scales, computed numbers)

  // ---------- view switch ----------
  var entry = seg.querySelector('[data-view="results"]');
  function show() {
    st.on = true;
    var mp = document.querySelector('main.panel:not(.labpanel)'), lp = $('labpanel');
    if (mp) mp.hidden = true;
    if (lp) lp.hidden = true;
    panel.hidden = false;
    document.body.setAttribute('data-view', 'results');
    seg.querySelectorAll('[data-view]').forEach(function (b) { b.setAttribute('aria-checked', String(b === entry)); });
    var es = document.querySelector('.estopwrap');           // the one E-STOP: top of the right column here too
    if (es) el.side.insertBefore(es, el.side.firstChild);
    loadList();
    clearInterval(st.timer); st.timer = setInterval(function () { if (st.on) loadList(); }, 10000);
    sizePlots();
  }
  function hide() {
    st.on = false; clearInterval(st.timer);
    panel.hidden = true;
    if (entry) entry.setAttribute('aria-checked', 'false');
  }
  // capture phase: runs before app.js's own handler on #viewseg, which only knows Motor and Lab
  document.addEventListener('click', function (e) {
    var t = e.target.closest && e.target.closest('#viewseg [data-view]');
    if (!t) return;
    if (t.dataset.view === 'results') {
      e.preventDefault(); e.stopPropagation();
      show();
      try { localStorage.setItem(VIEW_KEY, 'results'); } catch (x) { /* storage blocked: still switches */ }
    } else if (st.on) {
      hide();                     // app.js setView shows the Motor or Lab panel and puts the E-STOP back
    }
  }, true);

  // ---------- trial list ----------
  async function getJson(path) {
    var r = await fetch(API + path, { cache: 'no-store' });
    if (!r.ok) throw new Error('server said ' + r.status);
    return r.json();
  }
  async function loadList() {
    try {
      var l = await getJson('/api/trials');
      if (Array.isArray(l)) st.list = l;
      renderList();
    } catch (e) { if (!st.list.length) { el.body.innerHTML = '<tr class="empty"><td colspan="3">Could not load the trial list (' + esc(e.message) + ')</td></tr>'; } }
  }
  function renderList() {
    var rows = st.list.slice().sort(function (a, b) { return a.id < b.id ? 1 : a.id > b.id ? -1 : 0; });
    if (!rows.length) { el.body.innerHTML = '<tr class="empty"><td colspan="3">No trials saved yet</td></tr>'; return; }
    el.body.innerHTML = rows.map(function (t) {
      var ep = t.start_epoch != null ? t.start_epoch : idEpoch(t.id);
      var name = t.lab && t.lab.name ? t.lab.name : t.id;
      return '<tr data-id="' + esc(t.id) + '" tabindex="0" aria-selected="' + (t.id === st.sel) + '" title="' + esc(t.id) + '">' +
        '<td><span class="rswhen">' + when(ep) + '</span><span class="rsid">' + esc(name) + '</span></td>' +
        '<td>' + esc(outcome(t)) + '</td><td class="n">' + fmt(peakRpm(t), 0) + '</td></tr>';
    }).join('');
  }
  function pick(tr) {
    if (!tr || !tr.dataset.id) return;
    el.body.querySelectorAll('tr').forEach(function (r) { r.setAttribute('aria-selected', String(r === tr)); });
    loadTrial(tr.dataset.id);
  }
  el.body.addEventListener('click', function (e) { pick(e.target.closest('tr')); });
  el.body.addEventListener('keydown', function (e) {
    var tr = e.target.closest('tr'); if (!tr) return;
    if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(tr); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      var n = e.key === 'ArrowDown' ? tr.nextElementSibling : tr.previousElementSibling;
      if (n && n.dataset.id) { n.focus(); pick(n); }
    }
  });
  el.refresh.addEventListener('click', loadList);

  async function loadTrial(id) {
    var seq = ++st.loadSeq;
    st.sel = id; el.msg.textContent = 'Loading trial ' + id;
    try {
      var rec = await getJson('/api/trials/' + id + '.json');
      if (seq !== st.loadSeq) return;
      st.rec = rec; el.msg.textContent = '';
      prefill(rec);
      recompute();
      panel.setAttribute('data-trial', id);
      loadShots(id, rec, seq);
    } catch (e) {
      if (seq === st.loadSeq) el.msg.textContent = 'Could not load trial ' + id + ': ' + e.message;
    }
  }

  // ---------- frog gone pictures: the last picture with the frog on (box drawn) and the one where it was gone ----------
  // Saved by the detector app in Demo (froggy_snaps.py, GET /api/frames/<id>.json). Older trials, manual stops and
  // an older machine have none: one plain line then, never a broken picture.
  function rpmAt(rec, t) {
    var s = series(rec), best = null;
    if (t == null) return null;
    for (var i = 0; i < s.t.length; i++) {
      if (s.u[i] == null) continue;
      if (s.t[i] <= t) best = s.u[i];
      else {
        if (best == null) return s.u[i];
        var j = i - 1; while (j >= 0 && s.u[j] == null) j--;
        if (j < 0) return s.u[i];
        return s.u[j] + (s.u[i] - s.u[j]) * (t - s.t[j]) / (s.t[i] - s.t[j]);
      }
    }
    return best;
  }
  var NO_SHOT = 'No frog gone picture saved for this trial (older trial, no detector app, or stopped by hand).';
  function noShots(text) {
    el.shots.innerHTML = '<p class="rsnoshot" id="rs_noshot">' + esc(text || NO_SHOT) + '</p>';
    el.shots.setAttribute('data-shots', '0');
  }
  async function loadShots(id, rec, seq) {
    var m = null;
    try {
      var r = await fetch(API + '/api/frames/' + id + '.json', { cache: 'no-store' });
      if (r.ok) m = await r.json();
    } catch (e) { m = null; }
    if (seq !== st.loadSeq) return;
    if (!m || (!m.present && !m.gone)) { noShots(); return; }
    el.shots.innerHTML = '';
    el.shots.setAttribute('data-shots', '1');
    [['present', 'Before: frog on'], ['gone', 'After: frog gone']].forEach(function (w) {
      var f = m[w[0]], fig = document.createElement('figure');
      fig.className = 'rsshot'; fig.id = 'rs_shot_' + w[0];
      if (!f || !f.url) {
        fig.innerHTML = '<p class="rsnoshot">' + (w[0] === 'gone' ? 'No frog gone picture saved.' : 'No picture with the frog on saved.') + '</p>';
        el.shots.appendChild(fig); return;
      }
      var rpm = rpmAt(rec, f.t_s);
      var cap = w[0] === 'gone' ? 'Frog gone at ' + fmt(rpm, 1) + ' rpm, ' + fmt(f.t_s, 2) + ' s'
                                : 'Frog on at ' + fmt(rpm, 1) + ' rpm, ' + fmt(f.t_s, 2) + ' s';
      var img = document.createElement('img');
      img.alt = w[1] + ', ' + cap; img.id = 'rs_img_' + w[0];
      img.onerror = function () { fig.innerHTML = '<p class="rsnoshot">That picture could not be loaded.</p>'; };
      img.src = API + f.url;
      var lbl = document.createElement('figcaption');
      lbl.innerHTML = '<b>' + esc(w[1]) + '</b><span id="rs_cap_' + w[0] + '">' + esc(cap) + '</span>';
      fig.appendChild(img); fig.appendChild(lbl);
      el.shots.appendChild(fig);
    });
  }

  // ---------- mass and radius: the trial's own, then what was typed last, then (radius) the 6 inch drum ----------
  function prefill(rec) {
    var lab = rec.meta && rec.meta.lab && typeof rec.meta.lab === 'object' ? rec.meta.lab : {};
    var typed = loadInputs();
    var m = posNum(lab.mass_g), mf = 'from the trial';
    if (m == null) { m = posNum(typed.mass_g); mf = m == null ? 'not recorded: enter mass' : 'typed earlier'; }
    var r = posNum(lab.radius_mm), rf = 'from the trial';
    if (r == null) { r = posNum(typed.radius_mm); rf = 'typed earlier'; }
    if (r == null) { r = DEFAULT_RADIUS_MM; rf = 'default, 6 inch drum'; }
    el.mass.value = m == null ? '' : String(m);
    el.radius.value = String(r);
    el.massFrom.textContent = mf; el.radFrom.textContent = rf;
  }
  function onType(which) {
    var o = loadInputs(), v = posNum(el[which].value);
    o[which === 'mass' ? 'mass_g' : 'radius_mm'] = v;
    saveInputs(o);
    el[which === 'mass' ? 'massFrom' : 'radFrom'].textContent = v == null ? (which === 'mass' ? 'enter mass' : 'enter a radius') : 'typed';
    recompute();
  }
  el.mass.addEventListener('input', function () { onType('mass'); });
  el.radius.addEventListener('input', function () { onType('radius'); });

  // ---------- numbers ----------
  function setT(id, val, sub, lbl) {
    $(id).textContent = val;
    $(id + 's').textContent = sub || '';
    if (lbl != null) $(id + 'l').textContent = lbl;
  }
  function recompute() {
    var rec = st.rec; if (!rec) return;
    var m = posNum(el.mass.value), r = posNum(el.radius.value);
    var res = st.res = compute(rec, m, r);
    var t = $('rs_rpmt'); t.classList.toggle('peak', !res.released);
    setT('rs_rpm', fmt(res.rpm, 1), res.released ? res.release.label : 'no release recorded, showing peak',
         res.released ? 'Speed at release' : 'Peak speed');
    var noMass = m == null;
    $('rs_forcet').classList.toggle('need', noMass || r == null);
    $('rs_forcel').textContent = res.released ? 'Holding force at release' : 'Force at peak speed';
    if (r == null) {
      setT('rs_force', 'enter radius', ''); setT('rs_acc', '--', ''); setT('rs_bw', '--', '');
    } else {
      setT('rs_force', noMass ? 'enter mass' : sigN(res.force_N), noMass ? sigN(res.per_gram_N) + ' N per gram of mass' : 'for ' + m + ' g at ' + r + ' mm from the axis');
      setT('rs_acc', fmt(res.accel, res.accel >= 10 ? 1 : 2), fmt(res.g, 3) + ' g');
      setT('rs_bw', fmt(res.g, 2), 'a / g');
    }
    setT('rs_trel', fmt(res.t_s, 2), res.released ? 'START to release' : 'START to peak', res.released ? 'Time to release' : 'Time to peak');
    setT('rs_ramp', fmt(res.ramp_s, 1), res.target_rpm != null ? '0 to ' + fmt(res.target_rpm, 0) + ' rpm' : '');
    setT('rs_delay', res.stop_delay_s == null ? '--' : fmt(res.stop_delay_s, 3), res.stop_delay_s == null ? 'not recorded' : res.release && /^frog gone/.test(res.release.label) ? 'gone seen to stop' : 'slip seen to stop');
    el.csv.disabled = false;
    renderInfo(rec, res);
    drawPlots();
  }
  function renderInfo(rec, res) {
    var m = rec.meta || {}, lab = m.lab && typeof m.lab === 'object' ? m.lab : null;
    var rows = [['Trial', lab && lab.name ? lab.name : m.id], ['ID', m.id], ['Started', when(m.start_epoch != null ? m.start_epoch : idEpoch(m.id))],
      ['Mode', (m.mode || '--') + (m.dry_run ? ' (dry run)' : '')], ['Target', fmt(m.rpm, 0) + ' rpm ' + String(m.dir || '').toUpperCase()],
      ['Length', fmt(m.duration_s, 1) + ' s'], ['Stopped by', CAUSE[m.stop_cause] || m.stop_cause || '--'],
      ['Outcome', lab && lab.outcome ? lab.outcome : (res.released ? 'released' : '--')],
      ['Release', res.released ? res.release.label : 'none recorded']];
    if (lab) rows.push(['Subject', [lab.species, lab.frog_id].filter(Boolean).join(', ') || '--'], ['Surface', lab.surface || '--']);
    el.info.innerHTML = rows.map(function (r) { return '<dt>' + esc(r[0]) + '</dt><dd>' + esc(r[1]) + '</dd>'; }).join('');
  }

  // ---------- graphs (uPlot, vendored, same as the Trend chart) ----------
  function forceSeries(s, m, r) {
    return s.u.map(function (v) {
      if (v == null || r == null) return null;
      var a = accel(v, r); return m == null ? a / G0 : m / 1000 * a;
    });
  }
  function relHook(u) {
    var res = st.res; if (!res || res.t_s == null) return;
    var x = Math.round(u.valToPos(res.t_s, 'x', true)), ctx = u.ctx, dpr = window.devicePixelRatio || 1;
    ctx.save();
    ctx.strokeStyle = cssVar('--bad') || '#c00'; ctx.lineWidth = 2 * dpr; ctx.setLineDash([6 * dpr, 4 * dpr]);
    ctx.beginPath(); ctx.moveTo(x, u.bbox.top); ctx.lineTo(x, u.bbox.top + u.bbox.height); ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = cssVar('--bad') || '#c00'; ctx.font = '700 ' + Math.round(13 * dpr) + 'px ' + (cssVar('--sans') || 'sans-serif');
    var txt = (res.released ? 'release ' : 'peak ') + fmt(res.t_s, 2) + ' s', w = ctx.measureText(txt).width;
    var tx = x + 6 * dpr; if (tx + w > u.bbox.left + u.bbox.width) tx = x - 6 * dpr - w;
    ctx.fillText(txt, tx, u.bbox.top + u.bbox.height - 6 * dpr);      // bottom: the traces are high at the release
    ctx.restore();
    u.root.parentNode.setAttribute('data-release-x', String(Math.round(u.valToPos(res.t_s, 'x'))));
    u.root.parentNode.setAttribute('data-release-t', String(res.t_s));
  }
  function bgHook(u) {
    u.ctx.save(); u.ctx.fillStyle = cssVar('--t-bg') || '#fff';
    u.ctx.fillRect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height); u.ctx.restore();
  }
  function boxSize(n) { return { width: Math.max(200, Math.floor(n.clientWidth || 600)), height: Math.max(60, Math.floor(n.clientHeight || 200)) }; }
  function drawPlots() {
    st.plots.forEach(function (p) { p.destroy(); }); st.plots = [];
    var rec = st.rec, res = st.res;
    if (!rec || typeof uPlot === 'undefined') { if (typeof uPlot === 'undefined') el.c1.textContent = 'Chart library failed to load.'; return; }
    var s = series(rec), m = posNum(el.mass.value), r = posNum(el.radius.value);
    var tmax = Math.max(1, s.t.length ? s.t[s.t.length - 1] : 1);
    var axis = cssVar('--t-axis') || '#000', grid = cssVar('--t-grid') || '#ccc', sans = cssVar('--sans') || 'system-ui, sans-serif';
    var px = window.matchMedia('(min-width:1700px)').matches ? 16 : 14, font = '700 ' + px + 'px ' + sans;
    var ax = { stroke: axis, grid: { stroke: grid, width: 1 }, ticks: { stroke: axis, width: 1, size: 6 }, font: font, labelFont: font, gap: 5 };
    function mk(node, ylabel, ser, data, xlabel) {
      var ymax = 0; data.slice(1).forEach(function (d) { d.forEach(function (v) { if (v != null && v > ymax) ymax = v; }); });
      ymax = ymax > 0 ? ymax * 1.08 : 1;
      var p = new uPlot({
        width: boxSize(node).width, height: boxSize(node).height, legend: { show: false }, cursor: { show: false },
        padding: [10, 16, 0, 0],
        scales: { x: { time: false, range: [0, tmax] }, y: { range: [0, ymax] } },
        axes: [Object.assign({ label: xlabel ? 'seconds into trial (s)' : '', labelSize: xlabel ? px + 8 : 0, size: px + 16, space: 50 }, ax),
               Object.assign({ label: ylabel, labelSize: px + 8, size: px * 3 + 14, space: px + 12 }, ax)],
        series: [{}].concat(ser),
        hooks: { drawClear: [bgHook], draw: [relHook] }
      }, data, node);
      st.plots.push(p);
    }
    mk(el.c1, 'speed (rpm)', [{ label: 'Commanded', stroke: cssVar('--t-cmd') || '#111', width: 3 },
                              { label: 'Measured', stroke: cssVar('--t-enc') || '#004fc0', width: 3, spanGaps: false }], [s.t, s.c, s.e], false);
    var noMass = m == null;
    mk(el.c2, noMass ? 'accel (g)' : 'force (N)',
       [{ label: noMass ? 'Acceleration' : 'Force', stroke: cssVar('--t-ferr') || '#a3007a', width: 3 }], [s.t, forceSeries(s, m, r)], true);
    el.c2.setAttribute('data-y', noMass ? 'g' : 'N');
    el.relNote.textContent = res && res.t_s != null ? (res.released ? 'Release at ' : 'No release recorded, peak at ') + fmt(res.t_s, 2) + ' s' : 'No release recorded';
  }
  function sizePlots() {
    st.plots.forEach(function (p) {
      var sz = boxSize(p.root.parentNode);
      if (sz.width !== p.width || sz.height !== p.height) p.setSize(sz);
    });
  }
  if (window.ResizeObserver) { var ro = new ResizeObserver(sizePlots); ro.observe(el.c1); ro.observe(el.c2); }
  window.addEventListener('resize', sizePlots);
  // the Day / Night toggle (app.js) changes the colours: redraw with the new ones
  new MutationObserver(function () { if (st.rec) drawPlots(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

  // ---------- CSV of the picked trial, made in the browser ----------
  el.csv.addEventListener('click', function () {
    var rec = st.rec; if (!rec) return;
    var s = series(rec), m = posNum(el.mass.value), r = posNum(el.radius.value);
    var lines = ['t_s,rpm_cmd,rpm_encoder,rpm_used,accel_m_s2,accel_g,force_N'];
    for (var i = 0; i < s.t.length; i++) {
      var u = s.u[i], a = u == null || r == null ? null : accel(u, r);
      lines.push([s.t[i], s.c[i], s.e[i], u, a == null ? null : a.toFixed(4), a == null ? null : (a / G0).toFixed(5),
                  a == null || m == null ? null : (m / 1000 * a).toFixed(7)].map(function (v) { return v == null ? '' : String(v); }).join(','));
    }
    var meta = rec.meta || {}, stem = meta.lab && meta.lab.name ? meta.lab.name : 'froggy-trial-' + meta.id;
    var a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([lines.join('\r\n') + '\r\n'], { type: 'text/csv' }));
    a.download = stem + '_results.csv';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 5000);
    el.msg.textContent = 'Download: ' + a.download;
  });

  // ---------- start in Results when that was the last view, or ?view=results ----------
  var want = null;
  try { want = new URLSearchParams(location.search).get('view'); } catch (e) { /* old browser */ }
  if (want == null) { try { want = localStorage.getItem(VIEW_KEY); } catch (e) { want = null; } }
  if (want === 'results') show();
})();
