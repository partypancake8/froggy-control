// Froggy slip detector page. Talks only to this laptop's detector program (http://127.0.0.1:7896). The motor is
// controlled on the machine's own page (Motor controls button); nothing here can start the motor.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var S = null, polling = true, camOn = false, camRetry = null, drag = null;
  // Status only: the mode and the detector are chosen on the motor control page (the app follows it). The words a
  // person reads are Off, Auto (stops the drum) and Manual (shows and records; the operator stops the drum).
  var WORD = { off: 'OFF', active: 'AUTO', shadow: 'MANUAL' };
  var HINT = {
    off: 'Off: not watching. Set on the motor control page.',
    shadow: 'Manual: shows and records the slip; the operator stops the drum. Set on the motor control page.',
    active: 'Auto: stops the drum when it sees the slip. Set on the motor control page.',
    demo: 'Demo: stops the drum when the frog is gone. Set on the motor control page.'
  };
  // the thing on the drum is "the frog" wherever a person reads it (wire values unchanged)
  function frogWords(t) {
    return String(t || '').replace(/\b(an|the|any) object\b/gi, 'the frog').replace(/\bobjects\b/gi, 'frogs')
      .replace(/\bOBJECT\b/g, 'FROG').replace(/\bObject\b/g, 'Frog').replace(/\bobject\b/g, 'frog');
  }
  function fmt(v, d) { return v == null || !isFinite(v) ? '--' : Number(v).toFixed(d); }
  function msg(t) { $('msg').textContent = t || ''; }

  async function post(path, body) {
    try {
      var r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
      var j = await r.json();
      if (!j.ok) msg(j.error || 'refused');
      else msg('');
      if (j.state) render(j.state);
      return j;
    } catch (e) { msg('The detector program is not answering. Start it again (double-click Froggy Detector).'); return { ok: false }; }
  }


  // ---------- frog box: drag to draw, drag inside to move, corner to resize ----------
  var layer = $('boxlayer'), opbox = $('opbox');
  function place(el, b) {
    el.style.left = (b[0] * 100) + '%'; el.style.top = (b[1] * 100) + '%';
    el.style.width = (b[2] * 100) + '%'; el.style.height = (b[3] * 100) + '%';
  }
  function pt(e) {
    var r = layer.getBoundingClientRect();
    return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))];
  }
  function clampBox(b) {
    var w = Math.min(1, Math.max(0.03, b[2])), h = Math.min(1, Math.max(0.03, b[3]));
    var x = Math.min(1 - w, Math.max(0, b[0])), y = Math.min(1 - h, Math.max(0, b[1]));
    return [x, y, w, h].map(function (v) { return Math.round(v * 10000) / 10000; });
  }
  function locked() { return !!(S && S.status && S.status.trial_id); }
  layer.addEventListener('pointerdown', function (e) {
    if (locked()) { msg('The frog box is locked while a trial runs.'); return; }
    var p = pt(e), cur = S && S.op_box;
    if (e.target.id === 'handle' && cur) drag = { kind: 'size', start: p, box: cur.slice() };
    else if (cur && (e.target === opbox || opbox.contains(e.target))) drag = { kind: 'move', start: p, box: cur.slice() };
    else drag = { kind: 'new', start: p, box: [p[0], p[1], 0, 0] };
    layer.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  layer.addEventListener('pointermove', function (e) {
    if (!drag) return;
    var p = pt(e), dx = p[0] - drag.start[0], dy = p[1] - drag.start[1], b;
    if (drag.kind === 'move') b = [drag.box[0] + dx, drag.box[1] + dy, drag.box[2], drag.box[3]];
    else if (drag.kind === 'size') b = [drag.box[0], drag.box[1], drag.box[2] + dx, drag.box[3] + dy];
    else b = [Math.min(p[0], drag.start[0]), Math.min(p[1], drag.start[1]), Math.abs(dx), Math.abs(dy)];
    drag.now = clampBox(b);
    opbox.hidden = false; place(opbox, drag.now);
  });
  layer.addEventListener('pointerup', function () {
    if (!drag) return;
    var b = drag.now; drag = null;
    if (b) post('/api/box', { box: b }).then(function (j) { if (j.ok) msg('Frog box saved. It is used from the next START.'); });
  });
  $('autobtn').addEventListener('click', function () {
    post('/api/box', { box: null }).then(function (j) { if (j.ok) msg('Automatic box: the frog is found once the drum turns.'); });
  });

  // ---------- memory cards (card setup) and the machine's setup progress ----------
  function cardButtons(c) {
    var i = c.info || {}, b = [];
    if (c.busy) return b;
    if (i.pi && i.ok && !i.froggy && i.state === 'fresh') b.push(['prepare', 'Yes, this card came out of the Froggy machine: set it up', true]);
    else if (i.ok && i.state === 'pending') { b.push(['undo', 'Undo (put the card back as it was)']); b.push(['redo', 'Redo (get it ready again)']); }
    else if (i.ok && (i.state === 'done' || i.state === 'failed' || i.state === 'undone' || i.state === 'fresh')) b.push(['redo', i.state === 'fresh' ? 'Set it up' : 'Set it up again']);
    return b;
  }
  var cardKey = '';
  function renderCards(s) {
    var cards = s.cards || [], box = $('cardlist');
    $('cardstrip').hidden = !cards.length;
    var key = JSON.stringify(cards);
    if (key === cardKey) return;
    cardKey = key;
    box.textContent = '';
    cards.forEach(function (c) {
      var row = document.createElement('div'); row.className = 'cardrow';
      var t = document.createElement('p'); t.className = 'big'; t.textContent = c.message || c.summary; row.appendChild(t);
      if (c.message) { var u = document.createElement('p'); u.textContent = c.summary; row.appendChild(u); }
      var i = c.info || {};
      if (i.status) { var st = document.createElement('p'); st.className = 'hint'; st.textContent = i.status; row.appendChild(st); }
      var bs = document.createElement('div'); bs.className = 'btns';
      cardButtons(c).forEach(function (b) {
        var btn = document.createElement('button'); btn.type = 'button'; btn.className = 'pb'; btn.textContent = b[1];
        btn.addEventListener('click', function () {
          btn.disabled = true; msg('Working on the card...');
          post('/api/card/' + b[0], { path: c.path, confirm: !!b[2] }).then(function (j) {
            if (j.ok && j.card) msg(j.card.message || '');
          });
        });
        bs.appendChild(btn);
      });
      row.appendChild(bs);
      box.appendChild(row);
    });
  }
  function renderSetup(s) {
    var su = s.setup || {}, p = su.progress || {}, strip = $('setupstrip');
    var show = p.stage && p.stage !== 'unknown' && !(p.stage === 'video' && s.video && s.video.state === 'live' && !su.motor_way);
    strip.hidden = !show;
    strip.setAttribute('data-stage', p.stage || '');
    $('setupline').textContent = p.line || '';
    $('setuphint').textContent = p.stage === 'failed' ? 'Press Copy help report and paste it into ChatGPT for the next steps.' :
      p.stage === 'warming' ? 'The two computers try up to three Wi-Fi ways, about 4 minutes each. Keep the drum at rest.' : '';
    $('copyhelp').hidden = p.stage === 'video';
  }
  async function copyHelp() {
    msg('Making the help report...');
    var text = null;
    try { var r = await fetch('/api/help/report', { cache: 'no-store' }); text = (await r.json()).report; } catch (e) { text = null; }
    var done = false;
    if (text && navigator.clipboard && navigator.clipboard.writeText) {
      try { await navigator.clipboard.writeText(text); done = true; } catch (e) { done = false; }
    }
    if (!done) { var j = await post('/api/help/copy', {}); done = !!j.ok; }
    msg(done ? 'Help report copied (no passwords in it). Paste it into ChatGPT.' : 'Could not copy the help report.');
  }
  $('helpbtn').addEventListener('click', copyHelp);
  $('copyhelp').addEventListener('click', copyHelp);

  // ---------- machine address ----------
  $('addrform').addEventListener('submit', function (e) { e.preventDefault(); post('/api/address', { address: $('addr').value }); });
  $('retry').addEventListener('click', function () { post('/api/retry', {}); });
  $('quit').addEventListener('click', function () {
    post('/api/quit', {}).then(function () {
      polling = false;
      document.body.innerHTML = '<p style="padding:24px;font-size:18px">The Froggy slip detector has stopped. You can close this tab. ' +
        'Double-click Froggy Detector to start it again.</p>';
    });
  });

  // ---------- camera picture ----------
  var img = $('live');
  img.onload = function () { img.hidden = false; $('camwrap').setAttribute('data-cam', 'live'); };
  img.onerror = function () {
    img.hidden = true; $('camwrap').setAttribute('data-cam', 'none'); camOn = false;
    clearTimeout(camRetry); camRetry = setTimeout(function () { camOn = false; }, 2000);
  };
  function renderCamera(s) {
    var live = s.video && s.video.state === 'live';
    if (live && !camOn) { camOn = true; img.src = '/live.mjpg?t=' + Date.now(); }
    if (!live) {
      $('camlbltxt').textContent = s.machine.state !== 'found' ? 'No camera picture: the machine is not connected'
        : 'Camera warming up' + (s.video.error ? ' (' + s.video.error + ')' : '');
      if (s.video.state === 'lost' && camOn) { camOn = false; img.removeAttribute('src'); img.hidden = true; $('camwrap').setAttribute('data-cam', 'none'); }
    }
  }

  // ---------- meter ----------
  function drawMeter(s) {
    var c = $('meter'), dpr = window.devicePixelRatio || 1, W = c.clientWidth, H = c.clientHeight;
    c.width = W * dpr; c.height = H * dpr;
    var g = c.getContext('2d'); g.scale(dpr, dpr); g.clearRect(0, 0, W, H);
    var css = getComputedStyle(document.documentElement);
    var grid = css.getPropertyValue('--t-grid').trim(), cd = css.getPropertyValue('--t-disp').trim(), ct = css.getPropertyValue('--t-thr').trim();
    var fg = css.getPropertyValue('--fg').trim();
    var h = s.hist || [], L = 34, R = 8, T = 8, B = 18;
    var thr = h.length ? h[h.length - 1][2] : null, top = Math.max(thr ? thr * 2 : 10, 1);
    h.forEach(function (r) { top = Math.max(top, Math.min(r[1], thr ? thr * 6 : 60)); });
    var now = h.length ? h[h.length - 1][0] : 0;
    var X = function (t) { return L + (W - L - R) * (1 - (now - t) / 10); }, Y = function (v) { return T + (H - T - B) * (1 - Math.min(v, top) / top); };
    g.strokeStyle = grid; g.fillStyle = fg; g.font = '11px system-ui,sans-serif'; g.lineWidth = 1;
    for (var i = 0; i <= 4; i++) { var v = top * i / 4, y = Y(v); g.beginPath(); g.moveTo(L, y); g.lineTo(W - R, y); g.stroke(); g.fillText(v.toFixed(v < 10 ? 1 : 0), 2, y + 4); }
    g.fillText('-10 s', L, H - 4); g.fillText('now', W - R - 22, H - 4);
    if (thr) { g.strokeStyle = ct; g.lineWidth = 2; g.setLineDash([6, 4]); g.beginPath(); g.moveTo(L, Y(thr)); g.lineTo(W - R, Y(thr)); g.stroke(); g.setLineDash([]); }
    g.strokeStyle = cd; g.lineWidth = 2.5; g.beginPath();
    var on = false;
    h.forEach(function (r) { if (now - r[0] > 10) return; var x = X(r[0]), y = Y(r[1]); if (!on) { g.moveTo(x, y); on = true; } else g.lineTo(x, y); });
    g.stroke();
    if (!h.length) { g.fillStyle = fg; g.fillText('Shows the frog\'s movement while a trial runs', L + 8, T + 18); }
  }

  // ---------- everything else ----------
  function render(s) {
    S = s;
    var m = s.machine, cf = $('connfield');
    if (m.state === 'found') {
      cf.setAttribute('data-link', 'ok'); $('conntxt').textContent = 'Machine: ' + m.url.replace(/^https?:\/\//, '') + (s.status.dry_run ? ' (dry run)' : '');
      $('motorlink').hidden = false; $('motorlink').href = m.url + '/?view=lab';
    } else if (m.state === 'searching') {
      cf.setAttribute('data-link', 'wait'); $('conntxt').textContent = 'Looking for the Froggy machine'; $('motorlink').hidden = true;
    } else {
      cf.setAttribute('data-link', 'down'); $('conntxt').textContent = m.state === 'lost' ? 'Machine lost: looking again' : 'Machine not found'; $('motorlink').hidden = true;
    }
    $('nomachine').hidden = m.state === 'found' || m.state === 'searching';
    $('tried').textContent = m.tried && m.tried.length ? 'Tried: ' + m.tried.join(', ') : '';
    var pres = s.kind === 'presence';
    $('modestate').textContent = pres ? (s.mode === 'off' ? 'DEMO, OFF' : 'DEMO') : (WORD[s.mode] || 'OFF');
    $('modestate').setAttribute('data-obj', s.mode === 'off' ? 'none' : 'present');
    $('modehint').textContent = HINT[pres ? 'demo' : s.mode] || '';
    renderCamera(s);
    renderCards(s);
    renderSetup(s);
    $('presbox').hidden = !pres;
    if (pres) {
      var dst = (s.detector || {}).state, obj = dst === 'present' ? 'present' : dst === 'gone' ? 'gone' : 'none';
      $('objstate').setAttribute('data-obj', obj);
      $('objstate').textContent = s.mode === 'off' ? 'OFF' : obj === 'present' ? 'PRESENT' : obj === 'gone' ? 'GONE' : 'NO FROG';
      $('objnote').textContent = frogWords((s.detector || {}).note || '');
    }

    // boxes: yours (solid) always wins; the automatic one (dashed) only shows when you drew none
    var d = s.detector || {}, fired = !!s.fired;
    if (!drag) {
      opbox.hidden = !s.op_box; if (s.op_box) place(opbox, s.op_box);
      opbox.classList.toggle('fired', fired && !!s.op_box);
    }
    var ab = $('autobox'), showAuto = !s.op_box && d.box && d.box_source === 'auto';
    if (pres) {
      opbox.hidden = true;
      showAuto = !!d.box && s.mode !== 'off';
      fired = d.state === 'gone';
      ab.querySelector('.tag').textContent = fired ? 'GONE' : d.state === 'present' ? 'FROG' : 'frog seen, hold still';
    } else ab.querySelector('.tag').textContent = 'automatic';
    ab.hidden = !showAuto; if (showAuto) place(ab, d.box);
    ab.classList.toggle('fired', fired && showAuto);
    ab.classList.toggle('present', pres && d.state === 'present');
    layer.classList.toggle('locked', locked());
    $('autobtn').disabled = locked() || !s.op_box;
    $('boxhint').textContent = locked() ? 'The frog box is locked while a trial runs.' : (s.op_box ?
      'Your box is used. Drag inside it to move it, drag its corner to resize, or drag elsewhere to draw a new one.' :
      'Drag on the picture to draw a box around the frog before START. Without one, the frog is found automatically once the drum turns.');

    var hl = $('health'), st = d.state || '';
    hl.textContent = 'Detector: ' + frogWords(d.note || st) + (d.proc_ms_mean != null ? ' (' + fmt(d.proc_ms_mean, 1) + ' ms per picture)' : '');
    hl.className = 'health ' + (st === 'lost video' || st === 'no machine' || st === 'fired' || st === 'detector error' ? 'bad' : st === 'tracking' ? 'ok' : st === 'no frog' ? 'amber' : '');

    var last = s.hist && s.hist.length ? s.hist[s.hist.length - 1] : null;
    $('r_disp').textContent = last ? fmt(last[1], 1) : '--';
    $('r_disp').className = 'rvbox' + (last && last[1] > last[2] ? ' bad' : '');
    $('r_thr').textContent = last ? fmt(last[2], 1) : (d.thr_px != null ? fmt(d.thr_px, 1) : '--');
    $('r_score').textContent = s.score != null ? fmt(s.score, 2) : '--';
    $('r_fps').textContent = s.video.state === 'live' ? fmt(s.video.fps, 0) : '--';
    drawMeter(s);

    // the slip banner stays until the next trial starts
    var sl = s.slip, bn = $('slipbanner');
    bn.hidden = !sl;
    if (sl) {
      var rep = sl.reply || {}, txt;
      bn.classList.toggle('shadow', sl.mode !== 'active' || rep.acted === false);
      if (!sl.sent) txt = sl.error ? 'Could not tell the machine: ' + sl.error + '. Use STOP or MARK SLIP on the motor page.' : 'Telling the machine...';
      else if (rep.error) txt = 'The machine did not take it: ' + rep.error;
      else if (sl.mode === 'active' && rep.acted) txt = 'Auto: the machine is decelerating. Slip at ' + fmt(rep.rpm, 0) + ' rpm, ' + fmt(rep.g, 2) + ' g, ' + fmt(rep.t_s, 2) + ' s into the trial (frame ' + sl.fire_frame + ').';
      else if (sl.mode === 'active') txt = 'Auto, but the motor was not stopped (the run was ' + (rep.phase || 'not accelerating or holding') + '). Slip at ' + fmt(rep.rpm, 0) + ' rpm.';
      else txt = 'Manual: recorded only, the motor was not stopped. Slip at ' + fmt(rep.rpm, 0) + ' rpm, ' + fmt(rep.g, 2) + ' g, ' + fmt(rep.t_s, 2) + ' s into the trial.';
      if (sl.detector === 'presence') txt = txt.replace(/Slip at/g, 'Gone at');
      $('sliptitle').textContent = sl.detector === 'presence' ? 'FROG GONE (auto)' : 'SLIP DETECTED (auto): frog ' + (sl.reason || 'moved');
      $('sliptxt').textContent = txt;
    }

    var t = s.status || {};
    $('t_name').textContent = t.trial_id ? (t.trial_name || t.trial_id) : 'none running';
    $('t_motor').textContent = m.state !== 'found' ? '--' : (t.phase || '--') + ', ' + fmt(t.rpm_encoder != null ? t.rpm_encoder : t.rpm_cmd, 0) + ' rpm';
    var up = s.uploads && s.uploads.length ? s.uploads[s.uploads.length - 1] : null, ut = $('t_upload');
    ut.textContent = up ? (up.ok ? 'detector record saved with the trial' : 'saving the detector record (' + (up.error || 'try ' + up.tries) + ')') : '--';
    ut.className = 'pv' + (up ? (up.ok ? ' ok' : ' amber') : '');
  }

  async function poll() {
    if (!polling) return;
    try {
      var r = await fetch('/api/state', { cache: 'no-store' });
      render(await r.json());
    } catch (e) {
      $('connfield').setAttribute('data-link', 'down');
      $('conntxt').textContent = 'The detector program is not running';
    }
    setTimeout(poll, 200);
  }
  poll();
})();
