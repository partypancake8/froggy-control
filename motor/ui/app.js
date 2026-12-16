// Froggy motor control page (HMI panel). Safety rules:
//  - Nothing that moves the motor is sent on load, reload or on a timer. Only /api/status is polled.
//  - START (or APPLY) asks for a one-time token (POST /api/arm) inside the click handler, then sends the run call.
//  - The first START after each page load needs a second click on "Yes, spin the motor" in the confirm dialog.
//  - STOP and EMERGENCY STOP never need a token, a confirmation or the control PIN.
//  - Anything that starts or changes motion needs the control PIN once per browser: the server answers 401 and the
//    page asks for it, then repeats the request once. Downloads and viewing never need it.
//  - START/APPLY is disabled while the link to the motor server is down.
(function () {
  'use strict';
  var API = String(window.FROGGY_API || '').replace(/\/$/, '');
  var POLL_MS = 200, WINDOW_S = 60, DOWN_MS = 5000;

  var $ = function (id) { return document.getElementById(id); };
  var el = {
    connField: $('connfield'), conn: $('conn'), connTxt: $('conntxt'), cmdLink: $('cmdlink'), cmdLinkIc: $('cmdlinkic'), cmdLinkTxt: $('cmdlinktxt'),
    themeIc: $('themeic'), themeLbl: $('themelbl'), diagLbl: $('diaglbl'), startLbl: $('startlbl'),
    hdrAlarmIc: $('hdralarmic'), hdrAlarmTxt: $('hdralarmtxt'), verdictIc: $('verdictic'), verdictTxt: $('verdicttxt'),
    dry: $('drybadge'), ttlDrv: $('ttldrv'), ttlLoop: $('ttlloop'),
    hdrDriver: $('hdrdriver'), hdrLoop: $('hdrloop'), hdrAlarm: $('hdralarm'),
    noPulses: $('nopulses'),
    modeSeg: $('modeseg'), dirSeg: $('dirseg'), rpm: $('rpm'), slider: $('rpmslider'), ticks: $('ticks'),
    rpmUp: $('rpmup'), rpmDn: $('rpmdn'),
    accel: $('accel'), hold: $('hold'), decel: $('decel'), hint: $('modehint'),
    confirm: $('confirm'), confirmTxt: $('confirmtxt'), yes: $('confirmyes'), no: $('confirmno'),
    start: $('start'), stop: $('stop'), estop: $('estop'), msg: $('msg'),
    rCmd: $('r_cmd'), rEnc: $('r_enc'), rFerr: $('r_ferr'), rFerrPct: $('r_ferrpctv'), rEncU: $('r_encu'), rState: $('r_state'),
    rElapsed: $('r_elapsed'), ferrTile: $('ferrtile'), cam: $('cam'), camWrap: $('camwrap'), camLbl: $('camlbl'), camFps: $('camfps'),
    lDrv: $('l_drv'), rDrv: $('r_drv'), lEstop: $('l_estop'), rEstop: $('r_estop'), lAlarm: $('l_alarm'), rAlarm: $('r_alarm'),
    lPulses: $('l_pulses'), rPulses: $('r_pulses'), lRun: $('l_run'), rRun: $('r_run'),
    pDriver: $('p_driver'), pLoop: $('p_loop'), pPpr: $('p_ppr'), pMax: $('p_max'), pAcc: $('p_acc'), pEnc: $('p_enc'), pPins: $('p_pins'),
    cStop: $('c_stop'), cSum: $('c_sum'),
    chart: $('chart'), verdict: $('verdict'), clIdle: $('clidle'), tagCmd: $('tagcmd'), tagEnc: $('tagenc'),
    control: $('control'), themeBtn: $('themebtn'),
    diagBtn: $('diagbtn'), diagClose: $('diagclose'), diagBody: $('diagbody'), enable: $('enable'), disable: $('disable'),
    limits: $('diaglimits'), stopReason: $('diagstop'), summary: $('diagsummary'),
    csvWrap: $('diagcsv'), csv: $('csvlink'), logTail: $('logtail'), raw: $('rawjson'),
    camCap: $('camcap'), camGrp: $('camgrp'), trendTtl: $('trendttl'), tLive: $('t_live'),
    tBody: $('tbody'), tCsv: $('t_csv'), tPdf: $('t_pdf'), tShow: $('t_show'), tMsg: $('tmsg'), tDl: $('t_dl'),
    viewSeg: $('viewseg'), motorPanel: document.querySelector('main.panel:not(.labpanel)'), labPanel: $('labpanel'),
    labLeft: $('lableft'), labSide: $('labside'), labLog: $('lablog'), labMsg: $('labmsg'),
    labName: $('labname'), labNameLbl: $('labnamelbl'), labSum: $('labsum'), labRpm: $('labrpm'), labRamp: $('labramp'),
    labDirSeg: $('labdirseg'), labStart: $('labstart'), labStop: $('labstop'), labSlip: $('labslip'), labMissing: $('labmissing'),
    labNewFrog: $('labnewfrog'), labNotes: $('lab_notes'), labNotesRow: $('labnotesrow'), labTrial: $('labtrial'),
    labOut: $('labout'), labOutSeg: $('laboutseg'), labOutTxt: $('labouttxt'), labSave: $('labsave'), labSaveLbl: $('labsavelbl'),
    labCancel: $('labcancel'), labOutMsg: $('laboutmsg'),
    lvRpm: $('lv_rpm'), lvG: $('lv_g'), lvElapsed: $('lv_elapsed'), lvState: $('lv_state'), lvSlip: $('lv_slip'), lvNum: $('lv_num'),
    labBody: $('labbody'), labCsv: $('lab_csv'), labTCsv: $('lab_tcsv'), labTMsg: $('labtmsg'),
    labSpecies: $('labspecies'), labSurfaces: $('labsurfaces'), radius: $('lab_radius_mm'),
    camRec: $('camrec'), tVid: $('t_vid'), tAll: $('t_all'), labTPdf: $('lab_tpdf'), labTVid: $('lab_tvid'),
    setupBtn: $('setupbtn'), setupBody: $('setupbody'), setupClose: $('setupclose'), setupDot: $('setupdot'),
    hRows: $('hrows'), hAddr: $('h_addr'), hAddrNote: $('h_addrnote'), hHotspot: $('h_hotspot'), hForget: $('h_forget'),
    hOff: $('h_off'), hMsg: $('h_msg'),
    pinDlg: $('pindlg'), pinForm: $('pinform'), pinField: $('pinfield'), pinMsg: $('pinmsg'), pinTxt: $('pintxt'),
    pinCancel: $('pincancel'),
    askDlg: $('askdlg'), askTtl: $('askttl'), askTxt: $('asktxt'), askYes: $('askyes'), askNo: $('askno'),
    offDlg: $('offdlg'), offTxt: $('offtxt'), offBig: $('offbig'),
    labDet: $('labdet'), hdrDet: $('hdrdet'),
    simBand: $('simband'), simSkip: $('simskip'), detMode: $('detmode'), detModeIc: $('detmodeic'), detModeTxt: $('detmodetxt'),
    detBtns: $('detbtns'), detBtnsM: $('detbtnsm'), detModeM: $('detmodem'), detModeTxtM: $('detmodetxtm'), demoBtn: $('demobtn'), lockBtn: $('lockbtn'),
    detBox: $('detbox'), detBoxTag: $('detboxtag'), camVid: $('camvid'), camVidTxt: $('camvidtxt')
  };
  var NOLINK = 'Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.';

  var MODES = {
    speed: { call: '/api/speed', hint: 'Ramps to the speed and holds until you press STOP.' },
    ramp: { call: '/api/ramp', hint: 'Ramps up, holds for the hold time, then decelerates to a stop on its own.' },
    cltest: { call: '/api/cltest', hint: 'Ramps, holds and stops, logging the encoder every 100 ms, then gives a verdict in the Closed-loop test box.' }
  };

  var state = {
    mode: 'speed', dir: 'cw', maxRpm: 600, confirmed: false, running: false, busy: false,
    st: null, t0: null, elapsed: 0, rampDefaultSet: false, lastEdges: null
  };
  var link = { lastOk: 0, missed: 0, loadedAt: Date.now(), host: '', mode: 'wait' };
  var hist = { t: [], c: [], e: [] };

  // Tabler icons come from one vendored sprite (vendor/tabler-icons/sprite.svg); swapping an icon swaps the <use> href.
  var SPRITE = 'vendor/tabler-icons/sprite.svg#ti-';
  function setIc(svg, name) { var u = svg && svg.querySelector('use'); if (u && u.getAttribute('href') !== SPRITE + name) u.setAttribute('href', SPRITE + name); }
  function makeIc(name, cls) {
    var NS = 'http://www.w3.org/2000/svg', svg = document.createElementNS(NS, 'svg'), u = document.createElementNS(NS, 'use');
    svg.setAttribute('class', 'ic' + (cls ? ' ' + cls : '')); svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('focusable', 'false');
    u.setAttribute('href', SPRITE + name); svg.appendChild(u); return svg;
  }

  function msg(t) { el.msg.textContent = t; if (el.labMsg) el.labMsg.textContent = t; }    // Motor and Lab message boxes
  function num(x) { var v = parseFloat(x); return isFinite(v) ? v : NaN; }
  function fmt(v, d) {
    if (v == null || !isFinite(v)) return '--';
    var t = Number(v).toFixed(d);
    return /^-0(\.0+)?$/.test(t) ? t.slice(1) : t;      // never show "-0.00"
  }

  async function api(path, body, retried) {
    var opts = body === undefined ? { cache: 'no-store' }
      : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
    var r = await fetch(API + path, opts);
    var j = {};
    try { j = await r.json(); } catch (e) { j = { ok: false, error: 'bad reply (' + r.status + ')' }; }
    if (r.status === 401 && j.pin_required && !retried && body !== undefined) {
      // the control PIN, once per browser: ask, then send the same request once more
      if (await askPin()) return api(path, body, true);
      return { ok: false, error: 'Nothing was started: the control PIN was not entered.' };
    }
    return j;
  }

  // ---------- control PIN dialog ----------
  var pinWait = null;
  function askPin(why) {
    if (pinWait) return pinWait.p;
    var w = {}; w.p = new Promise(function (res) { w.res = res; }); pinWait = w;
    el.pinTxt.textContent = why || 'Enter the control PIN to start the motor. You only need it once on this device. STOP and EMERGENCY STOP never need a PIN.';
    el.pinMsg.textContent = ''; el.pinField.value = '';
    el.pinDlg.hidden = false; el.pinField.focus();
    return w.p;
  }
  function pinDone(ok) {
    el.pinDlg.hidden = true;
    var w = pinWait; pinWait = null;
    if (w) w.res(ok);
  }
  el.pinForm.addEventListener('submit', async function (e) {
    e.preventDefault();
    var v = el.pinField.value.trim(); if (!v) { el.pinMsg.textContent = 'Type the PIN first.'; return; }
    el.pinMsg.textContent = 'Checking...';
    try {
      var r = await fetch(API + '/api/pin', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pin: v }) });
      var j = await r.json();
      if (j.ok) { pinState.ok = true; pinDone(true); renderSetup(); return; }
      el.pinMsg.textContent = j.error || 'Wrong PIN.'; el.pinField.value = ''; el.pinField.focus();
    } catch (err) { el.pinMsg.textContent = NOLINK; }
  });
  el.pinCancel.addEventListener('click', function () { pinDone(false); });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape' && !el.pinDlg.hidden) pinDone(false); });
  var pinState = { required: null, ok: null };

  // ---------- radio groups ----------
  function setSeg(seg, attr, val) {
    seg.querySelectorAll('button').forEach(function (b) { b.setAttribute('aria-checked', String(b.dataset[attr] === val)); });
  }
  el.modeSeg.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b || b.disabled) return;
    state.mode = b.dataset.mode; setSeg(el.modeSeg, 'mode', state.mode);
    document.querySelectorAll('.extra').forEach(function (f) { f.hidden = f.dataset.for.split(' ').indexOf(state.mode) < 0; });
    el.hint.textContent = el.hint.title = MODES[state.mode].hint;
    hideConfirm(); renderButtons();
  });
  el.dirSeg.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b || b.disabled) return;
    state.dir = b.dataset.dir; setSeg(el.dirSeg, 'dir', state.dir); hideConfirm();
  });

  // ---------- RPM field, spinner and slider stay in sync ----------
  el.slider.addEventListener('input', function () { el.rpm.value = el.slider.value; hideConfirm(); });
  el.rpm.addEventListener('input', function () { var v = num(el.rpm.value); if (isFinite(v)) el.slider.value = String(v); hideConfirm(); });
  function nudge(d) {
    var v = num(el.rpm.value); if (!isFinite(v)) v = 0;
    v = Math.max(0, Math.min(state.maxRpm, Math.round(v / 10) * 10 + d));
    el.rpm.value = el.slider.value = String(v); hideConfirm();
  }
  el.rpmUp.addEventListener('click', function () { nudge(10); });
  el.rpmDn.addEventListener('click', function () { nudge(-10); });
  [el.accel, el.hold, el.decel].forEach(function (i) { i.addEventListener('input', hideConfirm); });

  function setScale(max) {
    var spans = el.ticks.querySelectorAll('span');
    for (var i = 0; i < spans.length; i++) spans[i].textContent = String(Math.round(max * i / (spans.length - 1)));
  }

  function readParams() {
    var rpm = num(el.rpm.value), accel = num(el.accel.value), hold = num(el.hold.value), decel = num(el.decel.value);
    if (!isFinite(rpm) || rpm < 0 || rpm > state.maxRpm) { msg('Speed must be between 0 and ' + state.maxRpm + ' RPM.'); return null; }
    if (!isFinite(accel) || accel < 0) { msg('Ramp time must be 0 s or more.'); return null; }
    var p = { rpm: rpm, dir: state.dir, accel_s: accel };
    if (state.mode !== 'speed') {
      if (!isFinite(hold) || hold < 0 || !isFinite(decel) || decel < 0) { msg('Hold and decel must be 0 s or more.'); return null; }
      p.hold_s = hold; p.decel_s = decel;
    }
    if (rpm === 0 && !state.running) { msg('Enter a speed above 0 RPM to start.'); return null; }
    return p;
  }

  function describe(p) {
    var real = state.st && state.st.dry_run ? 'Dry run: ' : 'This spins the REAL motor: ';
    var s = real + p.rpm + ' RPM ' + p.dir.toUpperCase() + ', ramp ' + p.accel_s + ' s';
    if (state.mode === 'speed') s += ', hold until STOP.';
    else s += ', hold ' + p.hold_s + ' s, decel ' + p.decel_s + ' s' + (state.mode === 'cltest' ? ' (closed-loop test).' : '.');
    return s + ' Area clear?';
  }

  function hideConfirm() { el.confirm.hidden = true; }

  el.start.addEventListener('click', function (e) {
    if (!e.isTrusted || state.busy || link.mode === 'down') return;
    var p = readParams(); if (!p) return;
    if (!state.confirmed) {
      el.confirmTxt.textContent = describe(p);
      el.confirm.hidden = false; el.yes.focus();
      msg('Confirm in the dialog to start the motor.');
      el.yes.onclick = function (ev) {
        if (!ev.isTrusted) return;
        state.confirmed = true; hideConfirm(); armAndRun(p);
      };
      return;
    }
    armAndRun(p);
  });
  el.no.addEventListener('click', function () { hideConfirm(); msg('Cancelled. The motor was not started.'); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && !el.confirm.hidden) { hideConfirm(); msg('Cancelled. The motor was not started.'); }
  });

  async function armAndRun(p) {
    var mode = state.mode, call = MODES[mode].call;
    state.busy = true; renderButtons();
    try {
      var a = await api('/api/arm', { intent: mode });
      if (!a.token) { msg(a.error || 'No start token from the server.'); return; }
      p.token = a.token;
      var j = await api(call, p);
      if (j.ok) msg(state.running ? 'Applied: ' + p.rpm + ' RPM.' : (mode === 'speed' ? 'Ramping to ' + p.rpm + ' RPM, holding until STOP.'
        : mode === 'ramp' ? 'Timed test started.' : 'Closed-loop test started.'));
      else msg(j.error || 'The server refused the command.');
      if (j.status) render(j.status);
    } catch (err) {
      msg('Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.');
    } finally { state.busy = false; renderButtons(); }
  }

  async function simple(path, body, okText) {
    try {
      var j = await api(path, body || {});
      msg(j.ok ? okText : (j.error || 'Request failed.'));
      if (j.status) render(j.status);
    } catch (err) { msg('Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.'); }
  }
  el.stop.addEventListener('click', function () { hideConfirm(); simple('/api/stop', {}, 'Stopping with normal deceleration.'); });
  el.estop.addEventListener('click', function () { hideConfirm(); simple('/api/estop', {}, 'EMERGENCY STOP sent.'); });
  el.enable.addEventListener('click', function () { simple('/api/enable', { on: true }, 'Driver enabled.'); });
  el.disable.addEventListener('click', function () { simple('/api/enable', { on: false }, 'Driver disabled.'); });

  function toggleDiag() {
    var open = el.diagBody.hidden;
    el.diagBody.hidden = !open;
    el.diagBtn.setAttribute('aria-expanded', String(open));
    el.diagLbl.textContent = open ? 'Close diagnostics' : 'Diagnostics';
    if (open && state.st) render(state.st);
  }
  el.diagBtn.addEventListener('click', toggleDiag);
  el.diagClose.addEventListener('click', toggleDiag);

  function renderButtons() {
    el.startLbl.textContent = state.running ? 'APPLY' : 'START';
    el.start.disabled = state.busy || link.mode === 'down';
    el.dirSeg.querySelectorAll('button').forEach(function (b) { b.disabled = state.running; });
    el.modeSeg.querySelectorAll('button').forEach(function (b) { b.disabled = state.running; });
    labButtons();
  }

  // ---------- connection ----------
  function ageText(ms) {
    var s = ms / 1000;
    if (s < 10) return s.toFixed(1) + ' s';
    if (s < 120) return Math.round(s) + ' s';
    return Math.round(s / 60) + ' min';
  }
  function renderLink() {
    var now = Date.now(), host = link.host || location.host || 'this computer';
    var age = link.lastOk ? now - link.lastOk : null, mode, txt;
    if (link.lastOk && link.missed < 2 && age < DOWN_MS) {
      mode = 'ok'; txt = 'CONNECTED ' + host + ', status ' + ageText(age) + ' ago';
    } else if (link.lastOk && age < DOWN_MS) {
      mode = 'retry'; txt = 'RECONNECTING, last status ' + ageText(age) + ' ago';
    } else if (!link.lastOk && now - link.loadedAt < DOWN_MS) {
      mode = 'wait'; txt = 'CONNECTING to ' + host;
    } else {
      mode = 'down'; txt = 'DISCONNECTED from ' + host + (link.lastOk ? ', last status ' + ageText(age) + ' ago' : ', no status yet');
    }
    el.connField.setAttribute('data-link', mode);
    el.connTxt.textContent = txt;
    setIc(el.conn, mode === 'retry' ? 'refresh' : mode === 'down' ? 'plug-connected-x' : 'plug-connected');   // colour from .connfield[data-link]
    el.cmdLink.hidden = mode === 'ok' || mode === 'wait';
    el.cmdLink.className = 'linkline' + (mode === 'retry' ? ' retry' : '');
    setIc(el.cmdLinkIc, mode === 'retry' ? 'refresh' : 'plug-connected-x');
    el.cmdLinkTxt.textContent = mode === 'down' ? 'Link down: ' + txt + '. START is locked until the status comes back.'
      : mode === 'retry' ? 'Link unsteady: ' + txt + '.' : '';
    document.body.setAttribute('data-link', mode);
    if (mode !== link.mode) { link.mode = mode; renderButtons(); }
    if (state.st) renderDetector(state.st);      // the detector mode and box age out even when no status arrives
  }
  setInterval(renderLink, 250);

  // ---------- status ----------
  function motorState(s) {
    var ph = s.phase;
    if (s.alarm_latched || ph === 'alarm' || ph === 'fault') return 'alarm';
    if (ph === 'estop' || (ph === 'idle' && s.estop_latched)) return 'e-stop';
    if (ph === 'idle') return 'off';
    if (ph === 'accel') return 'ramping';
    if (ph === 'hold') return 'holding';
    if (ph === 'decel') return (s.target_rpm > 0 && s.target_rpm < s.rpm_cmd + 0.5) ? 'ramping' : 'stopping';
    if (ph === 'stopping') return 'stopping';
    return String(ph || 'off');
  }

  function encRpm(s) {
    if (s.rpm_encoder != null) return s.rpm_encoder;
    if (s.enc_rpm != null) return s.enc_rpm;
    if (s.rpm_measured != null) return s.rpm_measured;
    return null;
  }

  function lamp(led, txtEl, cls, txt) { led.className = 'led ' + cls; txtEl.textContent = txt; }

  function microstep(s) { var m = /1\/(\d+) step/.exec(s.limits || ''); return m ? +m[1] : null; }
  function pulsesPerRev(s) {
    if (s.pulses_per_rev) return s.pulses_per_rev;
    var ms = microstep(s); return ms ? (s.steps_per_rev || 200) * ms : null;
  }

  function renderParams(s) {
    el.pDriver.textContent = s.driver || '--';
    el.pLoop.textContent = s.closed_loop ? 'Closed loop' : 'Open loop';
    var spr = pulsesPerRev(s);
    el.pPpr.textContent = spr ? String(spr) + (microstep(s) ? ' (1/' + microstep(s) + ')' : '') : '--';
    el.pMax.textContent = s.max_rpm ? s.max_rpm + ' rpm' : '--';
    var acc = s.max_accel_rpm_per_s, m = /accel up to (\d+) rpm\/s/.exec(s.limits || '');
    if (acc == null && m) acc = +m[1];
    el.pAcc.textContent = acc != null ? acc + ' rpm/s' : '--';
    var ppr;
    if (s.enc_ppr) ppr = s.enc_ppr + ' lines/rev' + (s.enc_wired === false ? ', tap not wired' : '');
    else if (s.enc_wired === false) ppr = 'no encoder tap';
    else ppr = 'not in /api/status';
    el.pEnc.textContent = ppr;
    if (s.pins && typeof s.pins === 'object') {
      el.pPins.textContent = Object.keys(s.pins).filter(function (k) { return s.pins[k] != null; })
        .map(function (k) { return k.toUpperCase() + ' ' + s.pins[k]; }).join(', ') || 'none';
    } else {
      var w = function (f) { return f === true ? 'wired' : f === false ? 'none' : '?'; };
      el.pPins.textContent = 'ENA ' + w(s.ena_wired) + ', ALM ' + w(s.alm_wired) + ', PEND ' + w(s.pend_wired) + ', ENC A ' + w(s.enc_wired);
    }
  }

  function render(s) {
    state.st = s;
    if (s.host || s.hostname) link.host = s.host || s.hostname;
    if (s.max_rpm && s.max_rpm !== state.maxRpm) {
      state.maxRpm = s.max_rpm;
      el.slider.max = el.rpm.max = String(s.max_rpm); setScale(s.max_rpm);
      if (num(el.rpm.value) > s.max_rpm) { el.rpm.value = el.slider.value = String(s.max_rpm); }
    }
    if (!state.rampDefaultSet) {
      var d = s.default_accel_s != null ? s.default_accel_s : s.ramp_s;
      if (d != null && isFinite(d)) el.accel.value = String(d);
      state.rampDefaultSet = true;
    }
    el.dry.hidden = !s.dry_run;
    renderSim(s);
    el.ttlDrv.textContent = s.driver || 'driver unknown';
    el.ttlLoop.textContent = s.closed_loop ? 'closed loop' : 'open loop';
    el.hdrDriver.textContent = 'Driver: ' + (s.driver || 'unknown');
    el.hdrLoop.textContent = s.closed_loop ? 'Closed loop' : 'Open loop';
    var alarm = s.alarm_latched || s.phase === 'alarm' || s.phase === 'fault';
    el.hdrAlarmTxt.textContent = alarm ? 'ALARM' : (s.alm_wired === false ? 'Alarm: not wired' : 'Alarm: clear');
    setIc(el.hdrAlarmIc, alarm ? 'alert-octagon' : 'circle-check');
    el.hdrAlarm.className = 'sbp ' + (alarm ? 'bad' : (s.alm_wired === false ? '' : 'ok'));

    var ms = motorState(s);
    var wasRunning = state.running;
    state.running = ['ramping', 'holding', 'stopping'].indexOf(ms) >= 0 || s.rpm_cmd > 0.01;
    if (state.running && !wasRunning) {
      state.t0 = s.t_s;
      if (el.msg.textContent.indexOf('Motor is off') === 0) msg('The motor is already turning. STOP or EMERGENCY STOP to end the run.');
    }
    if (state.running && state.t0 != null) state.elapsed = Math.max(0, s.t_s - state.t0);
    renderButtons();

    // real time readouts: plain value boxes, tabular digits
    el.rCmd.textContent = fmt(s.rpm_cmd, 0);
    var enc = encRpm(s);
    el.rEnc.textContent = enc == null ? '---' : fmt(enc, 0);
    el.rEncU.textContent = s.enc_wired === false && enc == null ? 'no encoder' : 'rpm';
    el.rFerr.textContent = s.follow_err_rev == null ? '-.--' : fmt(s.follow_err_rev, 2);
    el.rFerrPct.textContent = s.follow_err_pct == null ? '--.-' : fmt(s.follow_err_pct, 1);
    el.rState.textContent = ms;
    el.rState.className = 'rvbox w7 state ' + (ms === 'alarm' || ms === 'e-stop' ? 'bad' : ms === 'holding' ? 'hold'
      : (ms === 'ramping' || ms === 'stopping') ? 'amber' : '');
    var fp = s.follow_err_pct == null ? null : Math.abs(s.follow_err_pct);
    el.ferrTile.className = 'rv' + (fp == null || !state.running ? '' : fp < 2 ? ' ok' : fp < 10 ? ' amber' : ' bad');
    el.rElapsed.textContent = fmt(state.elapsed, 1);
    renderCamera(s);

    // I/O lamps
    lamp(el.lDrv, el.rDrv, s.enabled ? 'g' : 'dg', s.enabled ? 'enabled' : 'disabled');
    lamp(el.lEstop, el.rEstop, s.estop || s.estop_latched ? 'e' : 'g', s.estop ? 'OPEN' : (s.estop_latched ? 'OK (latched)' : 'OK'));
    if (alarm) lamp(el.lAlarm, el.rAlarm, 'r', 'ALARM');
    else if (s.alm_wired === false) lamp(el.lAlarm, el.rAlarm, '', 'not wired');
    else lamp(el.lAlarm, el.rAlarm, 'dr', 'clear');
    var noPulses = !!(s.enc_no_pulses || s.encoder_no_pulses);
    var edges = s.enc_edges, moving = state.lastEdges != null && edges != null && edges !== state.lastEdges;
    state.lastEdges = edges;
    if (s.enc_wired === false) lamp(el.lPulses, el.rPulses, '', 'not wired');
    else if (noPulses) lamp(el.lPulses, el.rPulses, 'a', 'NONE');
    else if (moving) lamp(el.lPulses, el.rPulses, 'g', 'counting');
    else lamp(el.lPulses, el.rPulses, 'dg', 'idle');
    lamp(el.lRun, el.rRun, state.running ? 'g' : 'dg', state.running ? 'yes, ' + ms : 'no');
    renderParams(s);

    el.noPulses.hidden = !noPulses;

    if (s.cl_verdict) {
      el.verdict.hidden = false; el.verdictTxt.textContent = 'Closed-loop test ' + s.cl_verdict;
      var vfail = /fail|not reached/i.test(s.cl_verdict), vpass = !vfail && /pass|reached/i.test(s.cl_verdict);
      el.verdict.className = 'verdict' + (vfail ? ' fail' : vpass ? ' pass' : '');
      setIc(el.verdictIc, vfail ? 'circle-x' : 'circle-check');
    } else if (s.cl_running) {
      el.verdict.hidden = false; el.verdictTxt.textContent = 'Closed-loop test running...'; el.verdict.className = 'verdict';
    } else { el.verdict.hidden = true; }
    el.clIdle.hidden = !el.verdict.hidden;
    el.cStop.textContent = el.cStop.title = s.last_stop_reason || 'none';
    el.cSum.textContent = el.cSum.title = s.summary ? String(s.summary).replace(/^summary:\s*/, '').replace(/,?\s*log \S+$/, '') : 'none yet';
    trialsOnStatus(s);
    renderDetector(s);
    labRender(s);
    renderCamVid();

    if (!el.diagBody.hidden) {
      el.limits.textContent = 'Limits: ' + (s.limits || 'n/a');
      el.stopReason.textContent = 'Last stop: ' + (s.last_stop_reason || 'none') +
        (s.warnings && s.warnings.length ? ' | Warnings: ' + s.warnings.join('; ') : '');
      el.summary.textContent = s.summary ? 'Last run: ' + s.summary : '';
      var csv = s.csv_url || s.log_url;
      el.csvWrap.hidden = !csv; if (csv) el.csv.href = API + csv;
      var tail = s.log_tail;
      el.logTail.hidden = !tail; if (tail) el.logTail.textContent = Array.isArray(tail) ? tail.join('\n') : String(tail);
      el.raw.textContent = JSON.stringify(s, null, 2);
    }
  }

  function record(s) {
    var now = performance.now() / 1000;
    hist.t.push(now); hist.c.push(s.rpm_cmd); hist.e.push(encRpm(s));
    while (hist.t.length && hist.t[0] < now - WINDOW_S - 1) { hist.t.shift(); hist.c.shift(); hist.e.shift(); }
  }

  async function poll() {
    try {
      var ctl = new AbortController(); var to = setTimeout(function () { ctl.abort(); }, 1500);
      var r = await fetch(API + '/api/status', { cache: 'no-store', signal: ctl.signal });
      clearTimeout(to);
      var s = await r.json();
      link.lastOk = Date.now(); link.missed = 0;
      render(s); record(s);
      if (s.pin_required != null) { pinState.required = s.pin_required; pinState.ok = s.pin_ok; document.body.classList.toggle('nopin', s.pin_required !== true); }
    } catch (e) { link.missed++; }
    renderLink();
    draw();
    setTimeout(poll, POLL_MS);
  }

  // ---------- Setup and help: health of every part a person can check, the address to type, shut down ----------
  var health = { h: null, busy: false, clockTried: false, off: false };
  function fetchHealth() {
    if (health.busy || health.off) return;
    health.busy = true;
    fetch(API + '/api/health', { cache: 'no-store' }).then(function (r) { return r.json(); })
      .then(function (h) {
        health.h = h;
        if (h.pin_required != null) { pinState.required = h.pin_required; pinState.ok = h.pin_ok; }
        // no clock battery and no internet: set the clock from this device once, so trial times are right
        if (h.pi && h.clock_synced === false && !health.clockTried) {
          health.clockTried = true;
          fetch(API + '/api/clock', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ epoch_ms: Date.now() }) })
            .then(function (r) { return r.json(); }).then(function (j) { health.clockSet = !!j.set; }).catch(function () {});
        }
        renderSetup();
      })
      .catch(function () { health.h = null; renderSetup(); })
      .then(function () { health.busy = false; });
  }
  function hrow(led, name, val, todo) {
    var r = document.createElement('div'); r.className = 'hrow';
    var l = document.createElement('span'); l.className = 'led ' + led; r.appendChild(l);
    var n = document.createElement('span'); n.className = 'hname'; n.textContent = name; r.appendChild(n);
    var v = document.createElement('span'); v.className = 'hval'; v.textContent = val; r.appendChild(v);
    var d = document.createElement('p'); d.className = 'hdo'; d.textContent = todo || ''; r.appendChild(d);
    return r;
  }
  function addressFor(h) {
    var port = location.port && location.port !== '80' ? ':' + location.port : '';
    if (!h || !h.pi) return { main: location.protocol + '//' + location.host + '/', ip: '' };
    var a = (h.addresses || []).filter(function (x) { return x.iface === 'wlan0'; })[0] || (h.addresses || [])[0];
    return { main: 'http://' + (h.mdns_name || 'froggy.local') + '/', ip: a ? 'http://' + a.ip + '/' : '', port: port };
  }
  function setupRows() {
    var s = state.st, h = health.h, c = camInfo.last, rows = [], bad = 0, warn = 0;
    function add(led, name, val, todo) { if (led === 'r' || led === 'e') bad++; else if (led === 'a') warn++; rows.push(hrow(led, name, val, todo)); }
    if (!s || link.mode === 'down') {
      add('r', 'Motor box', 'not reachable', 'Check that the motor box is plugged in and this device is on the same Wi-Fi. It takes about a minute to start.');
    } else {
      add('g', 'Motor box', 'running' + (s.dry_run ? ' (dry run on a computer, no motor)' : '') + (s.software ? ', software ' + s.software : ''));
      var alarm = s.alarm_latched || s.phase === 'alarm' || s.phase === 'fault';
      if (alarm) add('r', 'Motor alarm', 'ALARM', 'The motor driver reports a fault. Press EMERGENCY STOP, shut down, unplug for 10 s, and check the motor cable before starting again.');
      else add('g', 'Motor alarm', s.alm_wired === false ? 'clear (alarm wire not fitted)' : 'clear');
      if (s.estop) add('e', 'Emergency stop', 'PRESSED', 'Twist the red button to release it, then press STOP on this page.');
      else if (s.estop_latched) add('a', 'Emergency stop', 'latched', 'Press STOP on this page to clear it before the next start.');
      else add('g', 'Emergency stop', 'ready');
    }
    if (s && s.cam_port == null && !(typeof s.camera_url === 'string' && s.camera_url)) add('dg', 'Camera Pi', s.dry_run ? 'not used in this dry run' : 'not set up');
    else if (!c) add('r', 'Camera Pi', 'camera service not answering', 'The camera service on the motor box is not running. Shut down and start the machine again.');
    else if (c.camera_found === false) add('r', 'Camera Pi', 'not found', 'Camera Pi not found: check the drum battery is charged and switched on, then wait a minute.');
    else {
      add('g', 'Camera Pi', 'found' + (c.source ? ' at ' + String(c.source).replace(/^tcp:\/\//, '') : ''));
      var f = typeof c.fps === 'number' ? c.fps : null, lv = f == null ? null : fpsLevel(f, null);
      if (f == null) add('dg', 'Camera speed', 'no picture open');
      else if (lv === 2) add('g', 'Camera speed', Math.round(f) + ' fps');
      else if (lv === 1) add('a', 'Camera speed', Math.round(f) + ' fps (slow)', 'The picture is slow. Close other camera pages, or move the Wi-Fi router closer to the machine.');
      else add('r', 'Camera speed', Math.round(f) + ' fps (stalled)', 'The picture has stopped. Check the drum battery; the picture comes back by itself within a few seconds.');
      if (c.video_room_min != null) {
        var room = Math.round(c.video_room_min);
        if (c.rec_note) add('a', 'Trial video', c.rec_note, 'Videos are recorded for every run. Download the videos you need, then old ones are removed automatically.');
        else if (room < 30) add('a', 'Trial video', 'room for about ' + room + ' min', 'The memory card is nearly full. Download the videos you need; the oldest are removed first.');
        else add('g', 'Trial video', (c.recording ? 'recording now, ' : '') + 'room for about ' + room + ' min (' + (c.video_count || 0) + ' saved)');
      }
    }
    if (h && h.pi) {
      if (h.wifi_mode === 'hotspot') add('g', 'Network', 'own Wi-Fi "froggy"' + (h.hotspot_test ? ' (5 minute test, goes back by itself)' : ''));
      else if (h.wifi_mode === 'client') add('g', 'Network', 'Wi-Fi ' + (h.wifi_name || ''));
      else add('r', 'Network', 'no Wi-Fi', 'Shut down and start again. Away from the usual Wi-Fi the machine makes its own Wi-Fi called "froggy".');
      if (h.hotspot_password) add('g', 'Machine Wi-Fi', 'froggy, password ' + h.hotspot_password);
      else if (h.hotspot_password === null) add('dg', 'Machine Wi-Fi', 'froggy (the password shows here after the control PIN is entered)');
      if (h.net_mode === 'hotspot') add('g', 'Start-up network', 'always its own Wi-Fi "froggy"');
      else if (h.net_mode === 'fallback') add('g', 'Start-up network', 'a known Wi-Fi, else its own Wi-Fi "froggy" after 45 s');
      if (h.camera_key === 'changed') add('a', 'Camera Pi control', 'camera Pi key changed', 'Shut down cannot switch off the camera Pi. On the motor box run: bash pi/install.sh --zero-hostkey-scan 10.42.0.2');
      else if (h.camera_key === 'none') add('dg', 'Camera Pi control', 'not paired: Shut down switches off the motor box only');
      if (h.clock_synced) add('g', 'Clock', 'set from the internet');
      else if (health.clockSet) add('g', 'Clock', 'set from this device');
      else add('a', 'Clock', 'not set from the internet', 'Trial times may be off. This page sets the clock from your device when it opens.');
      if (h.throttled && h.throttled !== '0x0') add('a', 'Power supply', 'too weak (' + h.throttled + ')', 'Use the original power supply for the motor box.');
      if (h.temp_c != null && h.temp_c >= 80) add('a', 'Motor box temperature', Math.round(h.temp_c) + ' C', 'Let it cool down and keep its vents open.');
    } else if (h && !h.pi) add('dg', 'Network', 'running on a computer (dry run)');
    // no PIN (the default since 2026-12-07): no PIN line, button or wording at all
    if (pinState.required === false) { /* nothing to show */ }
    else if (pinState.ok) add('g', 'Control PIN', 'unlocked on this device' + (h && h.control_pin ? ' (PIN ' + h.control_pin + ')' : ''));
    else if (pinState.required) add('g', 'Control PIN', 'locked: the first START asks for it');
    return { rows: rows, bad: bad, warn: warn };
  }
  function renderSetup() {
    var r = setupRows();
    el.setupDot.hidden = !(r.bad || r.warn);
    el.setupDot.className = 'tbdot' + (r.bad ? ' bad' : '');
    if (el.setupBody.hidden) return;
    el.hRows.replaceChildren.apply(el.hRows, r.rows);
    var a = addressFor(health.h);
    el.hAddr.textContent = a.main + (a.ip ? '   or   ' + a.ip : '');
    el.hAddrNote.textContent = a.ip ? 'Type either address into a browser on any laptop or phone on the same Wi-Fi. On some campus networks only the number works.'
      : 'Type this address into a browser on any laptop or phone on the same network.';
    el.hForget.disabled = !pinState.ok;
    document.body.classList.toggle('nopin', pinState.required !== true);
  }
  function toggleSetup(force) {
    var open = force != null ? force : el.setupBody.hidden;
    el.setupBody.hidden = !open;
    el.setupBtn.setAttribute('aria-expanded', String(open));
    if (open && !el.diagBody.hidden) toggleDiag();
    if (open) fetchHealth();
    renderSetup();
  }
  el.setupBtn.addEventListener('click', function () { toggleSetup(); });
  el.setupClose.addEventListener('click', function () { toggleSetup(false); });
  setInterval(function () { if (!el.setupBody.hidden || !health.h) fetchHealth(); else renderSetup(); }, 3000);
  setInterval(fetchHealth, 30000);
  function hmsg(t) { el.hMsg.textContent = t; }

  var askDo = null;
  function ask(title, text, yes, fn) {
    el.askTtl.textContent = title; el.askTxt.textContent = text; el.askYes.textContent = yes;
    askDo = fn; el.askDlg.hidden = false; el.askNo.focus();
  }
  el.askNo.addEventListener('click', function () { el.askDlg.hidden = true; askDo = null; });
  el.askYes.addEventListener('click', function () { el.askDlg.hidden = true; var f = askDo; askDo = null; if (f) f(); });

  el.hForget.addEventListener('click', async function () {
    try { await api('/api/pin/forget', {}); pinState.ok = false; hmsg('This device will ask for the PIN again at the next START.'); }
    catch (e) { hmsg(NOLINK); }
    renderSetup();
  });
  el.hHotspot.addEventListener('click', function () {
    ask('Test hotspot', 'For 5 minutes the machine leaves this Wi-Fi and makes its own Wi-Fi called "froggy". This page loses its connection. ' +
        'Join "froggy" and open http://10.42.0.1/ to check it, then the machine goes back to the normal Wi-Fi by itself.', 'Start test', async function () {
      try { var j = await api('/api/hotspot/test', {}); hmsg(j.ok ? (j.message || 'Hotspot test started.') : (j.error || 'Hotspot test refused.')); }
      catch (e) { hmsg(NOLINK); }
    });
  });
  el.hOff.addEventListener('click', function () {
    ask('Shut down', 'Works only while the drum is at rest. This turns off the camera on the drum, then the motor box. Saved trials and videos are kept. ' +
        'Wait for the page to say it is safe before unplugging.', 'Shut down', shutDown);
  });
  async function shutDown() {
    var j;
    try { j = await api('/api/shutdown', {}); } catch (e) { hmsg(NOLINK); return; }
    if (!j.ok) { hmsg(j.error || 'Shut down refused.'); return; }
    el.offDlg.hidden = false;
    var steps = (j.steps || []).join(', ') + '.';
    if (j.dry_run) {
      el.offTxt.textContent = 'Dry run: ' + steps + ' On the machine the motor box would now turn off.';
      el.offBig.textContent = 'Nothing was turned off.';
      setTimeout(function () { el.offDlg.hidden = true; }, 6000);
      return;
    }
    health.off = true;
    var camLine = j.camera_off ? 'The camera on the drum is turning off.' : 'The camera on the drum did not answer: switch its battery off by hand after this.';
    el.offTxt.textContent = steps.charAt(0).toUpperCase() + steps.slice(1) + ' ' + camLine + ' The motor box is turning off now: its green light flashes, then goes dark.';
    el.offBig.textContent = 'Do not unplug yet.';
    var gone = 0, t0 = Date.now();
    (function watch() {
      fetch(API + '/api/status', { cache: 'no-store' }).then(function () { gone = 0; }, function () { gone++; })
        .then(function () {
          if (gone >= 3 || Date.now() - t0 > 90000) {
            var left = 15;
            (function count() {
              if (left > 0) { el.offBig.textContent = 'Almost done: wait ' + left + ' s more.'; left--; setTimeout(count, 1000); return; }
              el.offTxt.textContent = 'The motor box and the camera are off. Only the red power light on the motor box stays on.' + (j.camera_off ? '' : ' Switch off the drum camera battery by hand.');
              el.offBig.textContent = 'Safe to unplug now.';
            })();
          } else setTimeout(watch, 2000);
        });
    })();
  }

  // ---------- theme: night is the default, day is the alternate; only a saved toggle changes it ----------
  function themeNow() { return document.documentElement.getAttribute('data-theme') === 'light' ? 'light' : 'dark'; }
  function cssVar(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
  function applyTheme() {
    var t = themeNow();
    document.documentElement.setAttribute('data-theme-now', t);
    el.themeLbl.textContent = t === 'dark' ? 'Day' : 'Night';
    setIc(el.themeIc, t === 'dark' ? 'sun' : 'moon');
    el.themeBtn.setAttribute('aria-label', t === 'dark' ? 'Switch to day theme' : 'Switch to night theme');
    remakeChart();
  }
  el.themeBtn.addEventListener('click', function () {
    var next = themeNow() === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    try { localStorage.setItem('froggy-theme', next); } catch (e) { /* storage blocked: still switches */ }
    applyTheme();
  });

  // ---------- camera view (Closed-loop test group) ----------
  // The stream is requested only when /api/status says a camera is present; otherwise the placeholder stays.
  // The label text is set here, not in index.html: test_motor.py asserts the served page never names it when camera = false.
  // The drum camera is on its own Pi Zero; `froggy-motor ui` runs a relay on the viewing Mac and the status
  // carries its address in camera_url. That wins over the motor Pi's own /stream.mjpg (none on the bench Pi).
  var camOn = '', camRetry = null;
  el.camCap.textContent = 'Camera';
  el.camGrp.setAttribute('aria-label', 'Camera');
  // camera-off icon above the label; added here (not in index.html) for the same no-camera-name rule
  el.camLbl.appendChild(makeIc('camera-off', 's32 thin'));
  var camLblTxt = document.createElement('span'); el.camLbl.appendChild(camLblTxt);
  camLblTxt.textContent = 'Camera: not connected';
  el.cam.alt = 'Camera view of the turntable';
  function camPresent(s) { return s.camera === true || s.camera_ok === true || s.has_camera === true || s.camera_present === true; }
  // Since 2026-12-02 the camera hub runs on the motor Pi itself: same host as this page, port cam_port (7885), so
  // the picture works from any device that opened the page, by name or by address. An explicit camera_url (an old
  // Mac relay) still wins.
  function camSrc(s) {
    if (typeof s.camera_url === 'string' && /^https?:\/\//.test(s.camera_url)) return s.camera_url;
    if (s.cam_port && location.hostname) return location.protocol + '//' + location.hostname + ':' + s.cam_port + '/stream.mjpg';
    return camPresent(s) ? API + '/stream.mjpg' : '';
  }
  // fps chip colour against the camera's nominal 30 fps: green from FPS_OK, amber from FPS_WARN, red below or stalled.
  // The number is the hub's 2 s rolling count; FPS_HYST keeps the colour from flickering on a threshold.
  var FPS_OK = 27, FPS_WARN = 15, FPS_HYST = 1;
  function fpsLevel(f, prev) {
    if (!(f > 0)) return 0;
    var lvl = f >= FPS_OK ? 2 : f >= FPS_WARN ? 1 : 0;
    if (prev != null && lvl < prev && f >= [FPS_WARN, FPS_OK][prev - 1] - FPS_HYST) return prev;   // dropping: only when clearly below
    return lvl;
  }
  var FPS_CLS = ['lvl-bad', 'lvl-warn', 'lvl-ok'];
  // The relay's /info (same origin as camera_url) says which relay process is serving, and its fps. A multipart img whose
  // stream ends just freezes on its last frame, so when the relay restarts (new boot) or comes back after being
  // unreachable, the img is reopened. Only GETs to the relay; nothing here talks to the motor.
  var camInfo = { boot: null, down: false, busy: false, last: null, lvl: null };
  function camReopen() { if (camOn) el.cam.src = camOn + (camOn.indexOf('?') < 0 ? '?' : '&') + 't=' + Date.now(); }
  setInterval(function () {
    if (!camOn || !/^https?:\/\//.test(camOn) || !window.fetch || camInfo.busy) return;
    camInfo.busy = true;
    fetch(camOn.replace(/\/stream\.mjpg.*$/, '/info'), { cache: 'no-store' })   // /info = /stats on the hub
      .then(function (r) { return r.json(); })
      .then(function (j) {
        var reopen = camInfo.down || (camInfo.boot !== null && j.boot !== camInfo.boot);
        camInfo.boot = j.boot; camInfo.down = false;
        camInfo.last = j;
        // frames the relay actually wrote out per second (0 when stalled); never left showing a stale number
        if (typeof j.fps === 'number' && isFinite(j.fps)) {
          camInfo.lvl = fpsLevel(j.fps, camInfo.lvl);
          el.camFps.textContent = Math.round(j.fps) + ' fps'; el.camFps.hidden = false;
          el.camFps.className = 'camfps ' + FPS_CLS[camInfo.lvl];
        } else { el.camFps.hidden = true; camInfo.lvl = null; }
        el.camRec.hidden = !j.recording;
        if (j.recording) el.camRec.textContent = 'REC ' + (j.rec_s != null ? Math.round(j.rec_s) + ' s' : '');
        if (j.camera_found === false && el.camWrap.getAttribute('data-cam') !== 'live') camLblTxt.textContent = 'Camera Pi not found: check the drum battery';
        if (reopen) camReopen();
      })
      .catch(function () { camInfo.down = true; camInfo.last = null; el.camFps.hidden = true; el.camRec.hidden = true; })
      .then(function () { camInfo.busy = false; });
  }, 1000);
  function renderCamera(s) {
    var want = camSrc(s);
    if (want === camOn) return;
    camOn = want;
    el.camFps.hidden = true;
    clearTimeout(camRetry);
    if (want) {
      el.cam.onload = function () { el.cam.hidden = false; el.camWrap.setAttribute('data-cam', 'live'); };
      el.cam.onerror = function () {
        el.cam.hidden = true; el.camWrap.setAttribute('data-cam', 'none');
        camLblTxt.textContent = camInfo.last && camInfo.last.camera_found === false ? 'Camera Pi not found: check the drum battery' : 'Camera: no stream';
        // relay starting or camera rebooting: try again while this is still the wanted stream
        clearTimeout(camRetry);
        camRetry = setTimeout(function () { if (camOn === want) el.cam.src = want + (want.indexOf('?') < 0 ? '?' : '&') + 't=' + Date.now(); }, 3000);
      };
      el.cam.src = want;
    } else {
      el.cam.removeAttribute('src'); el.cam.hidden = true;
      el.camWrap.setAttribute('data-cam', 'none'); camLblTxt.textContent = 'Camera: not connected';
    }
  }

  // ---------- strip-chart trend (uPlot, vendored) ----------
  var plot = null;
  var view = null;     // a saved trial shown in the Trend chart instead of the live window: {id, t, c, e}
  function chartSize() {
    // exactly the box's size (a floor of 40 px only keeps uPlot sane): a taller floor spilled the canvas out of the
    // Trend group on short windows where the box is smaller (1280 x 860 Lab view with the SIMULATION band, Linux fonts)
    return { width: Math.max(200, Math.floor(el.chart.clientWidth || 600)), height: Math.max(40, Math.floor(el.chart.clientHeight || 240)) };
  }
  function makeChart() {
    if (typeof uPlot === 'undefined') { el.chart.textContent = 'Chart library failed to load.'; return; }
    var axis = cssVar('--t-axis') || '#000', grid = cssVar('--t-grid') || '#3b6e3b', sans = cssVar('--sans') || 'system-ui, sans-serif';
    var big = window.matchMedia('(min-width:1700px)').matches, px = big ? 16 : 14;
    var font = '700 ' + px + 'px ' + sans;
    var ax = { stroke: axis, grid: { stroke: grid, width: 1 }, ticks: { stroke: axis, width: 1, size: 6 }, font: font, labelFont: font, gap: 5 };
    var sz = chartSize();
    plot = new uPlot({
      width: sz.width, height: sz.height, legend: { show: false }, cursor: { show: false },
      padding: [12, big ? 104 : 96, 0, 0],
      scales: { x: { time: false, range: view ? [0, Math.max(1, view.t[view.t.length - 1] || 1)] : [-WINDOW_S, 0] },
                y: { range: function (u, mn, mx) { return [0, Math.max(view ? 10 : state.maxRpm, mx || 0)]; } } },
      axes: [Object.assign(view ? { label: 'seconds into trial', space: 50, labelSize: px + 8, size: px + 16 }
                                : { label: 'seconds ago', space: 40, incrs: [10, 20, 30], labelSize: px + 8, size: px + 16,
                             values: function (u, v) { return v.map(function (x) { return String(Math.abs(x)); }); } }, ax),
             Object.assign({ label: 'rpm', space: px + 10, incrs: view ? [10, 20, 50, 100, 200, 300] : [100, 200, 300], labelSize: px + 8, size: px * 3 + 10 }, ax)],
      series: [{}, { label: 'Commanded', stroke: cssVar('--t-cmd') || '#ffffff', width: 3 },
                   { label: 'Encoder', stroke: cssVar('--t-enc') || '#3b9eff', width: 3, spanGaps: false }],
      hooks: {
        drawClear: [function (u) {
          u.ctx.save(); u.ctx.fillStyle = cssVar('--t-bg') || '#000';
          u.ctx.fillRect(u.bbox.left, u.bbox.top, u.bbox.width, u.bbox.height); u.ctx.restore();
        }],
        draw: [placeTags]
      }
    }, [[], [], []], el.chart);
    draw();
  }
  function remakeChart() {
    if (plot) { plot.destroy(); plot = null; }
    makeChart();
  }
  function lastVal(arr) { for (var i = arr.length - 1; i >= 0; i--) if (arr[i] != null && isFinite(arr[i])) return arr[i]; return null; }
  function placeTags(u) {
    if (view) { el.tagCmd.hidden = el.tagEnc.hidden = true; return; }
    var box = el.chart.parentNode.getBoundingClientRect(), ov = u.over.getBoundingClientRect();
    [[el.tagCmd, lastVal(hist.c), 'CMD'], [el.tagEnc, lastVal(hist.e), 'ENC']].forEach(function (t) {
      if (t[1] == null) { t[0].hidden = true; return; }
      var y = u.valToPos(t[1], 'y');
      t[0].hidden = false;
      t[0].textContent = t[2];
      var b = document.createElement('b'); b.textContent = fmt(t[1], 0); t[0].appendChild(b);
      t[0].style.top = (ov.top - box.top + y) + 'px';
    });
    if (!el.tagCmd.hidden && !el.tagEnc.hidden) {
      var a = parseFloat(el.tagCmd.style.top), b = parseFloat(el.tagEnc.style.top), h = el.tagCmd.offsetHeight + 2;
      if (Math.abs(a - b) < h) { var m = (a + b) / 2; el.tagCmd.style.top = (m - h / 2) + 'px'; el.tagEnc.style.top = (m + h / 2) + 'px'; }
    }
  }
  function resized() {
    if (!plot) return;
    var sz = chartSize();
    if (sz.width !== plot.width || sz.height !== plot.height) plot.setSize(sz);
  }
  if (window.ResizeObserver) {
    var ro = new ResizeObserver(resized);
    ro.observe(el.chart);
  }
  window.addEventListener('resize', resized);
  function draw() {
    if (!plot) return;
    if (view) { if (plot.data[0].length !== view.t.length) plot.setData([view.t, view.c, view.e]); return; }
    var now = performance.now() / 1000;
    plot.setData([hist.t.map(function (t) { return t - now; }), hist.c.slice(), hist.e.slice()]);
  }

  // ---------- trials: list, select, export CSV / PDF, show in the Trend chart ----------
  var TRIAL_COLS = ['t_s', 'rpm_cmd', 'rpm_target', 'rpm_encoder', 'follow_err_rev', 'follow_err_pct', 'ena', 'alm', 'estop', 'phase'];
  var trials = { list: [], sel: null, lastId: undefined, curId: undefined, cur: null, loading: false };

  function pad2(n) { return (n < 10 ? '0' : '') + n; }
  function hhmmss(epoch) {
    if (epoch == null || !isFinite(epoch)) return '--:--:--';
    var d = new Date(epoch * 1000);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
  }
  function idEpoch(id) {     // 20261109T171512.345Z-a3f9c2 -> epoch seconds (UTC)
    var m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})\.(\d{3})Z/.exec(id || '');
    return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6], +m[7]) / 1000 : null;
  }
  function tmsg(t) { el.tMsg.textContent = t; }

  async function loadTrials() {
    try {
      var l = await api('/api/trials');
      if (Array.isArray(l)) trials.list = l;
    } catch (e) { /* link loss: the status poll reports it */ }
    renderTrials();
  }
  async function loadCurrent() {
    try {
      var c = await api('/api/trials/current');
      trials.cur = c && c.meta ? c.meta : null;
    } catch (e) { trials.cur = null; }
    renderTrials();
  }
  function trialsOnStatus(s) {
    if (s.last_trial_id !== trials.lastId) { trials.lastId = s.last_trial_id; loadTrials(); }
    var cur = s.trial_id || null;
    if (cur !== trials.curId) {
      trials.curId = cur;
      if (cur) loadCurrent(); else { trials.cur = null; renderTrials(); }
    }
  }

  function cell(tr, text, cls) {
    var td = document.createElement('td'); td.textContent = text; if (cls) td.className = cls; tr.appendChild(td);
  }
  function renderTrials() {
    var rows = [];
    if (trials.curId) {
      var m = trials.cur && trials.cur.id === trials.curId ? trials.cur : {};
      rows.push({ id: trials.curId, rec: true, start_epoch: m.start_epoch != null ? m.start_epoch : idEpoch(trials.curId),
                  mode: m.mode, rpm: m.rpm, duration_s: null, stop_cause: 'recording', max_rpm_encoder: null });
    }
    trials.list.forEach(function (t) { if (t.id !== trials.curId) rows.push(t); });
    if (trials.sel && !rows.some(function (r) { return r.id === trials.sel; })) trials.sel = null;
    var body = el.tBody;
    while (body.firstChild) body.removeChild(body.firstChild);
    if (!rows.length) {
      var e = document.createElement('tr'); e.className = 'empty';
      var td = document.createElement('td'); td.colSpan = 6; td.textContent = 'No trials recorded yet'; e.appendChild(td);
      body.appendChild(e);
    }
    rows.forEach(function (r) {
      var tr = document.createElement('tr');
      tr.dataset.id = r.id;
      if (r.rec) { tr.className = 'rec'; tr.dataset.rec = '1'; }
      tr.setAttribute('aria-selected', String(r.id === trials.sel));
      tr.title = r.id;
      cell(tr, hhmmss(r.start_epoch));
      cell(tr, r.demo ? 'demo' : r.mode || '--');
      cell(tr, r.rpm == null ? '--' : fmt(r.rpm, 0) + (r.dir ? ' ' + String(r.dir).toUpperCase() : ''), 'n');
      cell(tr, r.rec ? 'rec' : fmt(r.duration_s, 1), 'n');
      cell(tr, r.stop_label || r.stop_cause || '--');      // "frog gone" / "slip": the detector stopped the drum
      cell(tr, r.max_rpm_encoder == null ? '--' : fmt(r.max_rpm_encoder, 0), 'n');
      body.appendChild(tr);
    });
    renderTrialButtons();
  }
  // download file name: the automatic lab name for Lab view trials, froggy-trial-<id> for the rest
  function fileStem(id) {
    var e = trials.list.filter(function (t) { return t.id === id; })[0] || labLog.rows.filter(function (r) { return r.trial_id === id; })[0];
    var n = e && (e.lab ? e.lab.name : e.name);
    return n || 'froggy-trial-' + id;
  }
  function selectedSaved() {
    return trials.sel && trials.sel !== trials.curId ? trials.sel : null;
  }
  // Exports work on the selected row, or on the newest saved trial when nothing is selected, so the buttons are
  // usable at once (2026-12-02: they used to stay disabled until a row was clicked, which read as broken).
  function exportTarget() {
    var id = selectedSaved();
    if (id) return { id: id, how: 'selected' };
    var t = trials.list.filter(function (x) { return x.id !== trials.curId; })[0];
    return t ? { id: t.id, how: 'newest' } : null;
  }
  function entryOf(id) { return trials.list.filter(function (t) { return t.id === id; })[0] || null; }
  function hasVideo(id) {
    var e = entryOf(id); if (e) return !!e.video;
    var r = labLog.rows.filter(function (x) { return x.trial_id === id; })[0];
    return !!(r && (r.video === true || r.video === 'True'));
  }
  function renderTrialButtons() {
    var tg = exportTarget(), ok = !!tg && !trials.loading;
    el.tCsv.disabled = el.tPdf.disabled = !ok;
    el.tVid.disabled = !ok || !hasVideo(tg.id);
    el.tVid.title = ok && !hasVideo(tg.id) ? 'No video for this trial' : '';
    el.tShow.disabled = !selectedSaved() || trials.loading;
    el.tAll.disabled = !trials.list.length;
    renderCamVid();
    if (ok && !selectedSaved() && !el.tMsg.dataset.busy) tmsg('Exports: newest trial. Click a row for another.');
  }
  function download(href, name, say) {
    el.tDl.href = API + href; el.tDl.download = name; el.tDl.click();
    say('Download: ' + name);
  }
  el.tBody.addEventListener('click', function (e) {
    var tr = e.target.closest('tr'); if (!tr || !tr.dataset.id) return;
    trials.sel = tr.dataset.id;
    el.tBody.querySelectorAll('tr').forEach(function (r) { r.setAttribute('aria-selected', String(r === tr)); });
    tmsg(tr.dataset.rec ? 'Trial ' + trials.sel + ' is still recording. Export after the motor stops.' : 'Selected ' + trials.sel);
    renderTrialButtons();
  });

  el.tCsv.addEventListener('click', function () {
    var tg = exportTarget(); if (!tg) return;
    download('/api/trials/' + tg.id + '.csv', fileStem(tg.id) + '.csv', tmsg);
  });
  el.tVid.addEventListener('click', function () {
    var tg = exportTarget(); if (!tg || !hasVideo(tg.id)) return;
    download('/api/trials/' + tg.id + '.mp4', fileStem(tg.id) + '.mp4', tmsg);
  });
  el.tAll.addEventListener('click', function () {
    download('/api/trials.csv', stamp(new Date()) + '_all-trials.csv', tmsg);
  });

  async function fetchTrial(id) {
    var r = await fetch(API + '/api/trials/' + id + '.json', { cache: 'no-store' });
    if (!r.ok) throw new Error('server answered ' + r.status);
    return r.json();
  }
  function column(rec, name) {
    var cols = (rec.meta && rec.meta.columns) || TRIAL_COLS, i = cols.indexOf(name);
    return (rec.samples || []).map(function (row) { var v = i < 0 ? null : row[i]; return v == null ? null : +v; });
  }

  // replay a saved trial in the Trend chart (Motor view Show, Lab view row selection)
  async function showTrial(id, say) {
    var rec = await fetchTrial(id);
    view = { id: id, t: column(rec, 't_s'), c: column(rec, 'rpm_cmd'), e: column(rec, 'rpm_encoder') };
    var lab = rec.meta.lab;
    el.trendTtl.textContent = lab && lab.name ? 'Trial ' + lab.name + ', ' + fmt(rec.meta.rpm, 0) + ' rpm target'
      : 'Trial ' + hhmmss(rec.meta.start_epoch) + ' (' + id + '), ' + (rec.meta.mode || '') + ' ' + fmt(rec.meta.rpm, 0) + ' rpm';
    el.tLive.hidden = false;
    remakeChart();
    say('Trend shows trial ' + (lab && lab.name ? lab.name : id) + '. Press Live to return.');
    return rec;
  }
  el.tShow.addEventListener('click', async function () {
    var id = selectedSaved(); if (!id) return;
    trials.loading = true; renderTrialButtons();
    try {
      await showTrial(id, tmsg);
    } catch (err) { tmsg('Could not load trial ' + id + ': ' + err.message); }
    finally { trials.loading = false; renderTrialButtons(); }
  });
  el.tLive.addEventListener('click', function () {
    view = null; el.tLive.hidden = true; el.trendTtl.textContent = 'Speed, last 60 s';
    remakeChart(); tmsg('Trend back to live.');
  });

  // ---------- PDF report (jsPDF, vendored) ----------
  function ascii(v) { return String(v == null ? '' : v).replace(/[–—]/g, '-').replace(/[^\x20-\x7e]/g, '?'); }
  function niceStep(span, n) {
    var raw = span / n, p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 5 ? 5 : 10) * p;
  }
  function chartPng(w, h, t, series, yLabel, sym, mark) {
    var cv = document.createElement('canvas'); cv.width = w; cv.height = h;
    var g = cv.getContext('2d');
    g.fillStyle = '#ffffff'; g.fillRect(0, 0, w, h);
    var L = 130, R = 30, T = 60, B = 80, pw = w - L - R, ph = h - T - B;
    var tmax = Math.max(1, t.length ? t[t.length - 1] : 1);
    var vals = [];
    series.forEach(function (s) { s.y.forEach(function (v) { if (v != null && isFinite(v)) vals.push(v); }); });
    var ymin = 0, ymax = 10;
    if (vals.length) {
      ymin = Math.min(0, Math.min.apply(null, vals)); ymax = Math.max.apply(null, vals);
      if (sym) { var a = Math.max(Math.abs(ymin), Math.abs(ymax), 1e-3); ymin = -a; ymax = a; }
      if (ymax - ymin < 1e-6) ymax = ymin + 1;
      var pad = (ymax - ymin) * 0.08; ymax += pad; if (ymin < 0) ymin -= pad;
    }
    var ys = niceStep(ymax - ymin, 6); ymin = Math.floor(ymin / ys) * ys; ymax = Math.ceil(ymax / ys) * ys;
    var xs = niceStep(tmax, 10);
    var X = function (v) { return L + v / tmax * pw; }, Y = function (v) { return T + (1 - (v - ymin) / (ymax - ymin)) * ph; };
    g.font = '24px ' + (cssVar('--sans') || 'system-ui, sans-serif'); g.fillStyle = '#000'; g.strokeStyle = '#c8c8c8'; g.lineWidth = 1;
    g.textAlign = 'right'; g.textBaseline = 'middle';
    var dec = ys < 1 ? Math.min(4, Math.ceil(-Math.log10(ys))) : 0;
    for (var y = ymin; y <= ymax + ys / 2; y += ys) {
      g.beginPath(); g.moveTo(L, Y(y)); g.lineTo(L + pw, Y(y)); g.stroke();
      g.fillText(fmt(y, dec), L - 10, Y(y));
    }
    g.textAlign = 'center'; g.textBaseline = 'top';
    for (var x = 0; x <= tmax + 1e-9; x += xs) {
      g.beginPath(); g.moveTo(X(x), T); g.lineTo(X(x), T + ph); g.stroke();
      g.fillText(fmt(x, xs < 1 ? 1 : 0), X(x), T + ph + 8);
    }
    g.strokeStyle = '#000'; g.lineWidth = 2; g.strokeRect(L, T, pw, ph);
    g.fillText('time since start, s', L + pw / 2, T + ph + 42);
    g.save(); g.translate(30, T + ph / 2); g.rotate(-Math.PI / 2); g.textBaseline = 'middle'; g.fillText(yLabel, 0, 0); g.restore();
    g.save(); g.beginPath(); g.rect(L, T, pw, ph); g.clip();
    series.forEach(function (s) {
      g.strokeStyle = s.color; g.lineWidth = 3; g.beginPath();
      var pen = false;
      for (var i = 0; i < t.length; i++) {
        var v = s.y[i];
        if (v == null || !isFinite(v) || t[i] == null) { pen = false; continue; }
        if (pen) g.lineTo(X(t[i]), Y(v)); else { g.moveTo(X(t[i]), Y(v)); pen = true; }
      }
      g.stroke();
    });
    if (mark && mark.t != null && isFinite(mark.t)) {        // the marked slip: a dashed red line with its label
      g.strokeStyle = '#c00000'; g.lineWidth = 3; g.setLineDash([12, 8]);
      g.beginPath(); g.moveTo(X(mark.t), T); g.lineTo(X(mark.t), T + ph); g.stroke(); g.setLineDash([]);
      g.fillStyle = '#c00000'; g.textAlign = X(mark.t) > L + pw * 0.7 ? 'right' : 'left'; g.textBaseline = 'top';
      g.fillText(mark.label, X(mark.t) + (g.textAlign === 'right' ? -10 : 10), T + 8); g.fillStyle = '#000';
    }
    g.restore();
    var lx = L; g.textAlign = 'left'; g.textBaseline = 'middle';
    series.forEach(function (s) {
      g.strokeStyle = s.color; g.lineWidth = 4; g.beginPath(); g.moveTo(lx, 28); g.lineTo(lx + 50, 28); g.stroke();
      g.fillStyle = '#000'; g.fillText(s.label, lx + 60, 28); lx += 80 + g.measureText(s.label).width;
    });
    if (!vals.length) { g.textAlign = 'center'; g.fillText('no data for this signal in this trial', L + pw / 2, T + ph / 2); }
    return cv.toDataURL('image/png');
  }
  function flatConfig(obj, pre, out) {
    Object.keys(obj || {}).sort().forEach(function (k) {
      var v = obj[k], key = pre ? pre + '.' + k : k;
      if (v && typeof v === 'object' && !Array.isArray(v)) flatConfig(v, key, out);
      else out.push(key + ' = ' + (v == null ? 'none' : Array.isArray(v) ? JSON.stringify(v) : v));
    });
    return out;
  }

  function buildPdf(rec) {
    var J = window.jspdf && window.jspdf.jsPDF;
    if (!J) throw new Error('PDF library failed to load');
    var m = rec.meta || {}, sm = m.summary || {}, lab = m.lab && typeof m.lab === 'object' ? m.lab : null, vid = rec.video || null;
    var doc = new J({ unit: 'pt', format: 'letter', compress: true });
    var W = 612, H = 792, M = 40, y = M;
    var title = lab ? 'Froggy Turntable frog trial' : 'Froggy Turntable motor trial';
    doc.setProperties({ title: title + ' ' + (lab && lab.name ? lab.name : m.id), subject: lab ? 'Frog trial report' : 'Motor trial report', creator: 'froggy motor HMI' });
    doc.setFont('helvetica', 'bold'); doc.setFontSize(16);
    doc.text(title, M, y + 8); y += 22;
    doc.setFont('courier', 'normal'); doc.setFontSize(9);
    doc.text(ascii(lab && lab.name ? lab.name + '   ' + m.id : m.id) + (m.dry_run ? '   (DRY RUN, fake pigpio)' : ''), M, y + 6); y += 16;
    doc.setDrawColor(0); doc.setLineWidth(0.8); doc.line(M, y, W - M, y); y += 12;
    var voff = vid && vid.video_offset_s != null ? +vid.video_offset_s : null;
    if (lab) {
      // the frog trial block: subject, conditions, the slip and what it means, and where it is in the video
      var force = lab.mass_g != null && lab.slip_g != null ? lab.mass_g * lab.slip_g * 9.80665 : null;
      var L1 = [['Species', lab.species], ['Frog ID', lab.frog_id], ['Trial number', lab.trial_number],
                ['Mass', lab.mass_g == null ? '' : fmt(lab.mass_g, 2) + ' g'], ['Snout-vent length', lab.svl_mm == null ? '' : fmt(lab.svl_mm, 1) + ' mm'],
                ['Sex', lab.sex], ['Operator', lab.operator], ['Surface', lab.surface],
                ['Temperature', lab.temp_c == null ? '' : fmt(lab.temp_c, 1) + ' C'], ['Humidity', lab.humidity_pct == null ? '' : fmt(lab.humidity_pct, 0) + ' %'],
                ['Radius from axis', lab.radius_mm == null ? '' : fmt(lab.radius_mm, 1) + ' mm']];
      var L2 = [['Date and time', new Date((m.start_epoch || 0) * 1000).toLocaleString()],
                ['Target / ramp', fmt(m.rpm, 0) + ' rpm ' + ascii(m.dir).toUpperCase() + ', ramp ' + fmt(m.accel_s, 1) + ' s'],
                ['Outcome', lab.outcome || (lab.saved === false ? 'not saved yet' : '')],
                ['Slip speed', lab.slip_rpm == null ? 'not marked' : fmt(lab.slip_rpm, 1) + ' rpm (' + ascii(lab.slip_source) + ')'],
                ['Slip time', lab.slip_t_s == null ? '' : fmt(lab.slip_t_s, 2) + ' s after START'],
                ['Slip acceleration', lab.slip_g == null ? '' : fmt(lab.slip_g, 2) + ' g (body weights)'],
                ['Slip force F = m w^2 r', force == null ? '' : fmt(force, 1) + ' mN'],
                ['Video', vid ? ascii(fileStem(m.id)) + '.mp4' : 'no video for this trial'],
                ['Slip in the video', vid && voff != null && lab.slip_t_s != null ? fmt(lab.slip_t_s - voff, 2) + ' s into the video file' : ''],
                ['Stop cause', ascii(m.stop_cause || '')]];
      var yA = y, yB = y;
      doc.setFontSize(9);
      L1.forEach(function (r) { doc.setFont('helvetica', 'bold'); doc.text(r[0], M, yA); doc.setFont('helvetica', 'normal'); doc.text(doc.splitTextToSize(ascii(r[1] == null ? '' : r[1]), 150), M + 100, yA); yA += 12; });
      L2.forEach(function (r) { doc.setFont('helvetica', 'bold'); doc.text(r[0], M + 270, yB); doc.setFont('helvetica', 'normal'); var ls = doc.splitTextToSize(ascii(r[1] == null ? '' : r[1]), W - M - (M + 380)); doc.text(ls, M + 380, yB); yB += 12 * Math.max(1, ls.length); });
      y = Math.max(yA, yB) + 2;
      doc.setFont('helvetica', 'bold'); doc.text('Notes', M, y); doc.setFont('helvetica', 'normal');
      var nl = doc.splitTextToSize(ascii(lab.notes || 'none'), W - 2 * M - 100); doc.text(nl, M + 100, y); y += 12 * nl.length + 4;
      doc.setLineWidth(0.5); doc.line(M, y, W - M, y); y += 12;
    }

    if (lab) { doc.setFont('helvetica', 'bold'); doc.setFontSize(10); doc.text('Motor run', M, y); doc.setFontSize(9); y += 14; }
    var info = [
      ['Start', ascii(m.start) + '  (' + new Date((m.start_epoch || 0) * 1000).toLocaleString() + ')'],
      ['Video', vid ? 'first frame at ' + fmt(voff, 2) + ' s, ' + fmt(vid.fps, 2) + ' fps (video time = trial time ' + (voff < 0 ? '+ ' + fmt(-voff, 2) : '- ' + fmt(voff, 2)) + ' s)' : 'none'],
      ['End', ascii(m.end)],
      ['Duration', fmt(m.duration_s, 2) + ' s'],
      ['Mode', ascii(m.mode)],
      ['Target', fmt(m.rpm, 1) + ' rpm ' + ascii(m.dir).toUpperCase()],
      ['Ramp / hold / decel', [m.accel_s, m.hold_s, m.decel_s].map(function (v) { return v == null ? 'until STOP' : fmt(v, 2) + ' s'; }).join(' / ')],
      ['Stop cause', ascii(m.stop_cause || 'none')],
      ['Host', ascii(m.hostname)],
      ['Software', ascii(m.software)]
    ];
    if (m.cl_verdict) info.push(['CL verdict', ascii(m.cl_verdict)]);
    var y0 = y, colW = 300;
    doc.setFontSize(9);
    info.forEach(function (r) {
      doc.setFont('helvetica', 'bold'); doc.text(r[0], M, y);
      doc.setFont('helvetica', 'normal');
      var lines = doc.splitTextToSize(r[1], colW - 100); doc.text(lines, M + 100, y); y += 12 * lines.length;
    });
    // summary stats table on the right
    var sx = M + colW + 12, sw = W - M - sx, sy = y0;
    var stats = [
      ['Max commanded rpm', fmt(sm.max_rpm_cmd, 1)], ['Max encoder rpm', sm.max_rpm_encoder == null ? 'n/a' : fmt(sm.max_rpm_encoder, 1)],
      ['Mean |follow err| rev', sm.follow_err_rev_mean == null ? 'n/a' : fmt(sm.follow_err_rev_mean, 4)],
      ['Max |follow err| rev', sm.follow_err_rev_max == null ? 'n/a' : fmt(sm.follow_err_rev_max, 4)],
      ['Alarm edges', String(sm.alarm_edges == null ? 'n/a' : sm.alarm_edges)],
      ['E-stop events', String(sm.estop_events == null ? 'n/a' : sm.estop_events)],
      ['Samples (100 ms)', String(sm.samples == null ? (rec.samples || []).length : sm.samples)],
      ['Duration s', fmt(sm.duration_s, 2)]
    ];
    doc.setFont('helvetica', 'bold'); doc.text('Summary', sx, sy); sy += 4;
    doc.setLineWidth(0.5);
    stats.forEach(function (r) {
      doc.rect(sx, sy, sw, 13);
      doc.setFont('helvetica', 'normal'); doc.text(r[0], sx + 4, sy + 9.5);
      doc.setFont('courier', 'bold'); doc.text(r[1], sx + sw - 4, sy + 9.5, { align: 'right' });
      sy += 13;
    });
    y = Math.max(y, sy) + 6;
    doc.setFont('helvetica', 'bold'); doc.text('Driver', M, y);
    doc.setFont('helvetica', 'normal');
    var dl = doc.splitTextToSize(ascii(m.driver_settings), W - 2 * M - 100); doc.text(dl, M + 100, y); y += 12 * dl.length + 6;

    var t = column(rec, 't_s');
    var slipMark = lab && lab.slip_t_s != null ? { t: lab.slip_t_s, label: 'slip ' + fmt(lab.slip_rpm, 0) + ' rpm, ' + fmt(lab.slip_t_s, 2) + ' s' +
      (voff != null ? ' (video ' + fmt(lab.slip_t_s - voff, 2) + ' s)' : '') } : null;
    var h1 = lab ? 480 : 700, h2 = lab ? 340 : 420;     // frog trials: shorter charts so the report stays 2 pages
    var img1 = chartPng(1600, h1, t, [{ y: column(rec, 'rpm_cmd'), color: '#111111', label: 'Commanded rpm' },
                                       { y: column(rec, 'rpm_encoder'), color: '#004fc0', label: 'Encoder rpm' }], 'rpm', false, slipMark);
    var cw = W - 2 * M, ch1 = cw * h1 / 1600;
    doc.setFont('helvetica', 'bold'); doc.setFontSize(10); doc.text('Speed: commanded and encoder', M, y + 4); y += 8;
    doc.addImage(img1, 'PNG', M, y, cw, ch1); y += ch1 + 10;
    var img2 = chartPng(1600, h2, t, [{ y: column(rec, 'follow_err_rev'), color: '#a3007a', label: 'Following error, rev' }], 'rev', true);
    var ch2 = cw * h2 / 1600, broke = false;
    if (y + ch2 + 14 > H - M) { doc.addPage(); y = M; broke = true; }
    doc.text('Following error', M, y + 4); y += 8;
    doc.addImage(img2, 'PNG', M, y, cw, ch2); y += ch2 + 10;

    // page two: events table and the config snapshot (under the following error chart if that already moved there)
    if (broke) y += 6; else { doc.addPage(); y = M; }
    function need(h) { if (y + h > H - M) { doc.addPage(); y = M; } }
    doc.setFont('helvetica', 'bold'); doc.setFontSize(11); doc.text('Events', M, y + 4); y += 12;
    doc.setFontSize(8); doc.setLineWidth(0.5);
    var cx = [M, M + 50, M + 120];
    doc.text('t, s', cx[0] + 3, y + 8); doc.text('event', cx[1] + 3, y + 8); doc.text('detail', cx[2] + 3, y + 8);
    doc.line(M, y + 11, W - M, y + 11); y += 13;
    doc.setFont('courier', 'normal');
    (rec.events || []).forEach(function (ev) {
      var det = Object.keys(ev).filter(function (k) { return k !== 't_s' && k !== 'kind'; })
        .map(function (k) { return k + '=' + (ev[k] == null ? '-' : ev[k]); }).join('  ');
      var lines = doc.splitTextToSize(ascii(det), W - M - cx[2] - 6);
      need(10 * lines.length + 2);
      doc.text(fmt(ev.t_s, 3), cx[0] + 3, y + 7); doc.text(ascii(ev.kind), cx[1] + 3, y + 7); doc.text(lines, cx[2] + 3, y + 7);
      y += 10 * lines.length; doc.setDrawColor(190); doc.line(M, y + 1, W - M, y + 1); doc.setDrawColor(0); y += 2;
    });
    if (!(rec.events || []).length) { doc.text('no events', M + 3, y + 7); y += 10; }
    y += 14; need(40);
    doc.setFont('helvetica', 'bold'); doc.setFontSize(11); doc.text('Config snapshot', M, y + 4); y += 10;
    doc.setFont('courier', 'normal'); doc.setFontSize(7);
    var cfgLines = [];
    flatConfig(m.config, '', []).forEach(function (l) { cfgLines = cfgLines.concat(doc.splitTextToSize(ascii(l), (W - 2 * M) / 2 - 12)); });
    var half = Math.ceil(cfgLines.length / 2), lh = 8.4, boxH = half * lh + 8;
    if (y + boxH > H - M) { half = cfgLines.length; boxH = half * lh + 8; }
    need(Math.min(boxH, H - 2 * M));
    doc.setLineWidth(0.5); doc.rect(M, y, W - 2 * M, Math.min(boxH, H - M - y));
    var bx = [M + 5, M + (W - 2 * M) / 2 + 5], by = y + 8;
    cfgLines.forEach(function (l, i) {
      var col = i < half ? 0 : 1, row = i < half ? i : i - half;
      doc.text(l, bx[col], by + row * lh + 2);
    });
    var n = doc.getNumberOfPages();
    for (var pnum = 1; pnum <= n; pnum++) {
      doc.setPage(pnum); doc.setFont('helvetica', 'normal'); doc.setFontSize(7);
      doc.text('froggy-trial-' + ascii(m.id) + '   page ' + pnum + ' of ' + n + '   generated ' + new Date().toLocaleString(), M, H - 20);
    }
    return doc;
  }

  async function exportPdf(id, say) {
    say('Building PDF for ' + fileStem(id) + '...');
    try {
      var rec = await fetchTrial(id);
      var doc = buildPdf(rec), name = (rec.meta.lab && rec.meta.lab.name ? rec.meta.lab.name : 'froggy-trial-' + id) + '.pdf';
      var bytes = new Uint8Array(doc.output('arraybuffer'));
      window.__lastPdf = bytes;          // the ui test reads this
      window.__lastPdfName = name;
      doc.save(name);
      say('PDF saved: ' + name + ' (' + doc.getNumberOfPages() + ' pages, ' + Math.round(bytes.length / 1024) + ' KB)');
    } catch (err) { say('PDF export failed: ' + err.message); }
  }
  el.tPdf.addEventListener('click', async function () {
    var tg = exportTarget(); if (!tg) return;
    trials.loading = true; el.tMsg.dataset.busy = '1'; renderTrialButtons();
    try { await exportPdf(tg.id, tmsg); }
    finally { trials.loading = false; delete el.tMsg.dataset.busy; renderTrialButtons(); }
  });

  // ---------- view switch: Motor (tuning) and Lab (frog trials) share the Trend, Camera and E-STOP ----------
  // The shared groups are moved, not copied, so there is one E-STOP, one chart and one camera stream.
  var VIEW_KEY = 'froggy-view', LAB_KEY = 'froggy-lab-fields';
  var shared = [document.querySelector('.estopwrap'), document.querySelector('section.trend'), el.camGrp].map(function (n) {
    var mark = document.createComment('home of ' + n.className); n.parentNode.insertBefore(mark, n); return { n: n, home: mark };
  });
  var ui = { view: 'motor' };
  function setView(v, save) {
    ui.view = v === 'lab' ? 'lab' : 'motor';
    var lab = ui.view === 'lab';
    el.motorPanel.hidden = lab; el.labPanel.hidden = !lab;
    document.body.setAttribute('data-view', ui.view);
    setSeg(el.viewSeg, 'view', ui.view);
    if (lab) {
      el.labSide.insertBefore(shared[0].n, el.labSide.firstChild);      // E-STOP: top of the right column, always
      el.labPanel.insertBefore(shared[1].n, el.labSide);
      el.labPanel.insertBefore(shared[2].n, el.labSide);                 // Camera: the big bottom-middle group
    } else {
      shared.forEach(function (x) { x.home.parentNode.insertBefore(x.n, x.home.nextSibling); });
    }
    if (save) { try { localStorage.setItem(VIEW_KEY, ui.view); } catch (e) { /* storage blocked: still switches */ } }
    resized();
    renderCamVid();
  }
  el.viewSeg.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b) return;
    setView(b.dataset.view, true);
  });

  // ---------- Lab view: a one-way guided flow ----------
  // Steps: 1 Subject, 2 Conditions, 3 Trial, 4 Outcome. The phase comes from /api/status, so a reload lands on
  // the right step: a trial id means running, lab_pending means the finished trial waits for SAVE TRIAL.
  var REQ = [['species', 'Species'], ['frog_id', 'Frog ID'], ['mass_g', 'Mass'], ['operator', 'Operator'],
             ['surface', 'Surface'], ['temp_c', 'Temperature'], ['humidity_pct', 'Humidity'], ['radius_mm', 'Radius from axis']];
  var SUBJECT_KEYS = ['species', 'frog_id', 'mass_g', 'operator'];
  var labState = { dir: 'cw', lastId: undefined, sel: null, phase: 'setup', outFor: null, outPick: null, draft: null };
  var labLog = { rows: [] };
  var labFieldEls = Array.prototype.slice.call(document.querySelectorAll('[data-lab]'));
  function fieldEl(k) { return labFieldEls.filter(function (f) { return f.dataset.lab === k; })[0]; }
  function labFields() {
    var o = {};
    labFieldEls.forEach(function (f) { o[f.dataset.lab] = f.value; });
    o.notes = el.labNotes.value;
    return o;
  }
  function labSay(t) { el.labMsg.textContent = t; }
  function outSay(t) { el.labOutMsg.textContent = t; }
  function labTMsg(t) { el.labTMsg.textContent = t; }

  // the same slug and name rules as lab_name() in froggy_motor.py (the server name is the one stored)
  function slug(t, lower) {
    var a = String(t || '').normalize('NFKD').replace(/[^\x00-\x7f]/g, '').replace(/[^A-Za-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
    return lower ? a.toLowerCase() : a;
  }
  function stamp(d) { return d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) + '-' + pad2(d.getHours()) + pad2(d.getMinutes()); }
  function labNameFor(d, species, frog, n) {
    var p = [stamp(d), slug(species, true) || 'unknown'], f = slug(frog, false);
    if (f) p.push(f);
    p.push('t' + (n < 10 ? '0' : '') + n);
    return p.join('_');
  }
  function nextNumber() {
    var fid = String(effFields().frog_id || '').trim();
    return labLog.rows.filter(function (r) { return (r.frog_id || '') === fid; }).length + 1;
  }
  function radiusMm() { var r = num(el.radius.value); return isFinite(r) && r >= 0 ? r : 76.2; }
  function gAt(rpm, mm) { if (rpm == null || !isFinite(rpm)) return null; var w = 2 * Math.PI * rpm / 60; return w * w * mm / 1000 / 9.80665; }

  // validity: required text must be non-blank; numbers finite and 0 or more (humidity at most 100), as the server checks
  function numOk(v, max) {
    if (!/^\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$/.test(v)) return false;
    var x = parseFloat(v); return isFinite(x) && x >= 0 && (max == null || x <= max);
  }
  function fieldOk(k, v) {
    if (k === 'mass_g' || k === 'temp_c' || k === 'radius_mm') return numOk(v);
    if (k === 'humidity_pct') return numOk(v, 100);
    if (k === 'svl_mm') return !String(v).trim() || numOk(v);
    return !!String(v || '').trim();
  }
  function rpmOk() { var v = el.labRpm.value; return numOk(v, state.maxRpm) && parseFloat(v) > 0; }
  function rampOk() { return numOk(el.labRamp.value); }
  // ---------- simulation (dry run only) ----------
  // A page whose status says dry_run === true shows the SIMULATION band, and its checkbox "Simulation: skip required
  // fields" (on by default) lets START go with empty fields: the empty or unusable required fields are sent as SIM
  // placeholders (the server checks the same list, so it gets complete values), the frog ID and so the trial name
  // carry SIM, and the notes start with [sim]. Anything typed and valid is kept. On the real machine (dry_run false or
  // missing) none of this applies, whatever the checkbox element says: simSkip() is false.
  var SIM_FILL = { species: 'SIMULATED', frog_id: 'SIM', mass_g: '5', operator: 'simulation', surface: 'SIMULATED surface',
                   temp_c: '22', humidity_pct: '50', radius_mm: '76.2' };
  var SIM_NOTE = '[sim] simulated trial, not real data';
  function isDry() { return !!(state.st && state.st.dry_run === true); }
  function simSkip() { return isDry() && el.simSkip.checked; }
  // Demo: the subject and conditions are not asked for; clear DEMO placeholders go with the trial, which the server
  // marks demo (lab.demo true) so it never mixes with frog data
  var DEMO_FILL = { species: 'DEMO frog', frog_id: 'DEMO', mass_g: '0', operator: 'demo', surface: 'DEMO top face',
                    temp_c: '22', humidity_pct: '50', radius_mm: '76.2' };
  var DEMO_NOTE = '[demo] Demo run, not real frog data';
  function demoMode() { return demoOn(state.st); }
  function renderSim(s) {
    var on = !!(s && s.dry_run === true);
    el.simBand.hidden = !on;
    if (on) document.body.setAttribute('data-sim', ''); else document.body.removeAttribute('data-sim');
  }
  function simNoted(v) { return /^\s*\[sim\]/i.test(String(v || '')); }
  // a simulated trial keeps its [sim] marker when its notes are edited later (running, SAVE TRIAL, a correction)
  function keepSim(v, old) { return simNoted(old) && !simNoted(v) ? ('[sim] ' + String(v || '')).trim().slice(0, 2000) : v; }
  // the subject and conditions sent with START: the typed values, or with SIM placeholders while simSkip()
  function effFields() {
    var f = labFields();
    if (demoMode()) {
      Object.keys(DEMO_FILL).forEach(function (k) { f[k] = DEMO_FILL[k]; });
      f.svl_mm = '';
      var dn = String(f.notes || '').trim();
      if (dn.indexOf('[demo]') !== 0) f.notes = (DEMO_NOTE + (dn ? ': ' + dn : '')).slice(0, 2000);
      return f;
    }
    if (!simSkip()) return f;
    Object.keys(SIM_FILL).forEach(function (k) { if (!fieldOk(k, f[k])) f[k] = SIM_FILL[k]; });
    if (!fieldOk('svl_mm', f.svl_mm)) f.svl_mm = '';
    var fid = String(f.frog_id).trim();
    if (!/sim/i.test(fid)) f.frog_id = (fid + '-SIM').slice(-60);
    var n = String(f.notes || '').trim();
    if (!simNoted(n)) f.notes = (SIM_NOTE + (n ? ': ' + n : '')).slice(0, 2000);
    return f;
  }
  function labRpmVal() { return rpmOk() ? parseFloat(el.labRpm.value) : simSkip() ? Math.min(300, state.maxRpm) : NaN; }
  function labRampVal() { return rampOk() ? parseFloat(el.labRamp.value) : simSkip() ? 30 : NaN; }
  el.simSkip.addEventListener('change', function () { hideConfirm(); renderLab(); });
  function rawMissing() {
    var f = labFields(), out = [];
    REQ.forEach(function (r) { if (!fieldOk(r[0], f[r[0]])) out.push(r[1]); });
    if (!rpmOk()) out.push('Target RPM');
    if (!rampOk()) out.push('Ramp time');
    if (!fieldOk('svl_mm', f.svl_mm)) out.push('Snout-vent length (not a number)');
    return out;
  }
  function missing() {
    if (simSkip()) return [];
    if (demoMode()) return rawMissing().filter(function (m) { return m === 'Target RPM' || m === 'Ramp time'; });
    return rawMissing();
  }
  function renderReq() {
    var f = effFields();
    REQ.forEach(function (r) {
      var star = document.querySelector('.frow[data-row="' + r[0] + '"] .req');
      if (star) star.hidden = fieldOk(r[0], f[r[0]]);
    });
    document.querySelector('.frow[data-row="rpm"] .req').hidden = rpmOk() || simSkip();
    document.querySelector('.frow[data-row="ramp"] .req').hidden = rampOk() || simSkip();
  }

  // subject and conditions are remembered in this browser between page loads (a convenience; the record is on the server)
  try {
    var saved = JSON.parse(localStorage.getItem(LAB_KEY) || 'null');
    if (saved) labFieldEls.forEach(function (f) { if (saved[f.dataset.lab] != null) f.value = saved[f.dataset.lab]; });
  } catch (e) { /* no storage: defaults */ }
  function keepFields() {
    var o = {}; labFieldEls.forEach(function (f) { o[f.dataset.lab] = f.value; });
    try { localStorage.setItem(LAB_KEY, JSON.stringify(o)); } catch (e) { /* ignore */ }
  }
  labFieldEls.concat([el.labRpm, el.labRamp]).forEach(function (f) {
    f.addEventListener('input', function () { keepFields(); hideConfirm(); renderLab(); });
  });
  // the one Notes field belongs to the trial: typed before or during the run, edited at Outcome, cleared after SAVE TRIAL
  el.labNotes.addEventListener('change', function () {
    if (labState.phase !== 'running' || !(state.st && state.st.trial_lab)) return;
    api('/api/lab/current', { notes: keepSim(el.labNotes.value, state.st.trial_lab.notes) }).then(function (j) {
      labSay(j.ok ? 'Notes saved on the running trial.' : (j.error || 'The server refused the notes.'));
    }).catch(function () { labSay('Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.'); });
  });
  el.labNewFrog.addEventListener('click', function () {
    ['frog_id', 'mass_g', 'svl_mm'].forEach(function (k) { fieldEl(k).value = ''; });
    fieldEl('sex').value = 'unknown';
    keepFields(); renderLab(); fieldEl('frog_id').focus();
  });
  el.labDirSeg.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b || b.disabled) return;
    labState.dir = b.dataset.dir; setSeg(el.labDirSeg, 'dir', labState.dir); hideConfirm();
  });

  function summary(o) {
    var p = [];
    function add(v, unit) { if (v != null && String(v).trim() !== '') p.push(String(v).trim() + (unit || '')); }
    add(o.species); add(o.frog_id); add(o.mass_g, ' g'); add(o.svl_mm, ' mm SVL');
    if (o.sex && o.sex !== 'unknown') p.push(o.sex);
    add(o.surface); add(o.temp_c, ' C'); add(o.humidity_pct, ' %'); add(o.radius_mm, ' mm radius'); add(o.operator);
    return p.length ? p.join(', ') : 'nothing yet';
  }

  function phaseOf(s) { return !s ? 'setup' : s.trial_id ? 'running' : s.lab_pending ? 'outcome' : 'setup'; }
  function setStep(sec, cls) { sec.classList.remove('step-now', 'step-done', 'step-next'); sec.classList.add(cls); }
  function moveNotes(toOutcome) {
    var inOut = el.labNotesRow.parentNode === el.labOut;
    if (toOutcome && !inOut) el.labOut.insertBefore(el.labNotesRow, el.labSave.parentNode);
    if (!toOutcome && inOut) el.labTrial.insertBefore(el.labNotesRow, el.labStart.parentNode);
  }

  // a finished Demo run needs no outcome step: it is saved at once (object gone: "slipped", else "aborted") so the
  // next Demo START is not held up; it stays marked demo in the trial log
  var demoSaving = null;
  async function demoAutoSave(pend) {
    if (!pend || !pend.demo || demoSaving === pend.id) return;
    demoSaving = pend.id;
    lastDemo = pend.slip_source === 'auto' && pend.slip_rpm != null ? { rpm: pend.slip_rpm, stopped: true } : null;
    try {
      var j = await api('/api/lab/trial', { id: pend.id, outcome: pend.slip_source === 'auto' && pend.slip_rpm != null ? 'slipped' : 'aborted',
                                            notes: pend.notes || DEMO_NOTE, save: true });
      if (j.ok) { if (j.status) render(j.status); loadLabLog(); }
      else demoSaving = null;
    } catch (err) { demoSaving = null; }
  }
  function renderLab() {
    var s = state.st, ph = phaseOf(s), tl = s && s.trial_lab, pend = s && s.lab_pending;
    if (ph === 'outcome' && pend && pend.demo) demoAutoSave(pend);
    labState.phase = ph;
    var locked = ph !== 'setup';
    labFieldEls.concat([el.labRpm, el.labRamp, el.labNewFrog]).forEach(function (f) { f.disabled = locked; });
    el.labDirSeg.querySelectorAll('button').forEach(function (b) { b.disabled = locked; });
    renderReq();

    // steps
    var ef = effFields(), miss = missing(), subjMiss = REQ.some(function (r) { return SUBJECT_KEYS.indexOf(r[0]) >= 0 && !fieldOk(r[0], ef[r[0]]); });
    var condMiss = REQ.some(function (r) { return SUBJECT_KEYS.indexOf(r[0]) < 0 && !fieldOk(r[0], ef[r[0]]); });
    var now = ph === 'outcome' ? 4 : ph === 'running' ? 3 : subjMiss ? 1 : condMiss ? 2 : 3;
    [$('labsubject'), $('labcond'), el.labTrial, el.labOut].forEach(function (sec, i) {
      setStep(sec, i + 1 < now ? 'step-done' : i + 1 === now ? 'step-now' : 'step-next');
    });

    // name, attached summary, the line next to START
    if (ph === 'running' && tl) { el.labNameLbl.textContent = 'Name'; el.labName.textContent = tl.name; el.labSum.textContent = summary(tl); }
    else if (ph === 'outcome') { el.labNameLbl.textContent = 'Name'; el.labName.textContent = pend.name || pend.id; el.labSum.textContent = summary(labFields()); }
    else {
      var f = ef;
      el.labNameLbl.textContent = 'Next name';
      el.labName.textContent = labNameFor(new Date(), f.species, f.frog_id, nextNumber());
      el.labSum.textContent = summary(f);
    }
    el.labName.title = el.labName.textContent;
    el.labSum.title = el.labSum.textContent;              // shown in at most three lines (app.css); all of it here
    var line, cls;
    if (ph === 'outcome') { line = 'Save the outcome of ' + (pend.name || pend.id) + ' first'; cls = ''; }
    else if (ph === 'running') { line = tl && demoMode() ? 'Demo running: the drum stops when the frog is gone' : tl ? 'Running: press MARK SLIP the moment the frog slips' : 'The motor is running from the Motor view'; cls = 'run'; }
    else if (miss.length) { line = 'Missing: ' + miss.join(', '); cls = ''; }
    else if (demoMode() && demoReady(s)) { line = demoReady(s); cls = ''; }
    else if (demoMode()) { line = 'Ready (Demo: stops when the frog is gone)'; cls = 'ok'; }
    else if (simSkip()) { line = rawMissing().length ? 'Ready (simulation, SIM placeholders)' : 'Ready (simulation, marked SIM)'; cls = 'ok'; }
    else { line = 'Ready'; cls = 'ok'; }
    el.labMissing.textContent = line;
    el.labMissing.className = 'labmissing' + (cls ? ' ' + cls : '');

    labButtons();
    renderOutcome();
    renderLive();
  }

  function labButtons() {
    var s = state.st, tl = s && s.trial_lab, ph = phaseOf(s);
    el.labStart.disabled = state.busy || link.mode === 'down' || ph !== 'setup' || missing().length > 0 || (demoMode() && !!demoReady(s));
    // MARK SLIP works in every detector mode: after an automatic slip the press is still stored as the manual time
    var marked = !!(tl && (tl.manual_slip_rpm != null || (tl.slip_rpm != null && tl.slip_source !== 'auto')));
    el.labSlip.disabled = state.busy || link.mode === 'down' || ph !== 'running' || !(s.rpm_cmd > 0.01) || marked;
  }

  // ---------- slip detector app (runs on a laptop; the motor never depends on it) ----------
  // Its mode reaches the page as status.detector {connected, mode: off | shadow | active, age_s, video, state,
  // lost_in_trial, auto_slip}. DET_FRESH_S is the server's DetectorLink.TIMEOUT_S: a heartbeat older than that (its
  // age on the server plus the age of this page's last status) is never shown as Shadow or Active.
  var DET_FRESH_S = 3;
  function detLive(s) {
    var d = s && s.detector;
    if (!d || !d.connected || !link.lastOk || link.mode === 'down') return null;
    var age = (Date.now() - link.lastOk) / 1000 + (typeof d.age_s === 'number' && isFinite(d.age_s) ? d.age_s : 0);
    return age < DET_FRESH_S ? d : null;
  }
  function detMode(s) { var d = detLive(s); return d && (d.mode === 'shadow' || d.mode === 'active') ? d.mode : 'off'; }
  // The words a person reads (2026-12-07): Off, Auto (the detector stops the drum), Manual (it shows and records, the
  // operator stops the drum). On the wire the values stay off / active / shadow, so older apps and servers still work.
  var MODE_WORD = { off: 'Off', active: 'Auto', shadow: 'Manual' };
  function modeWord(m) { return MODE_WORD[m] || String(m || '?'); }
  var DET_MODES = {
    off: { t: 'DETECTOR: OFF', ic: 'camera-off', w: 'OFF', d: 'Off: mark slips by hand with MARK SLIP.' },
    paused: { t: 'DETECTOR: OFF', ic: 'camera-off', w: 'OFF', d: 'Off: the detector app is connected but not watching.' },
    shadow: { t: 'DETECTOR: MANUAL', ic: 'movie', w: 'MANUAL', d: 'Manual: shows and records the slip; you stop the drum.' },
    active: { t: 'DETECTOR: AUTO', ic: 'alert-octagon', w: 'AUTO', d: 'Auto: stops the drum when it sees the slip.' }
  };
  // ---------- Demo: the Presence detector watches an object on the top face (the blue eraser) ----------
  // Demo is on when the connected detector app reports kind "presence" (its heartbeat, never just the request). It
  // always runs as Auto: when the object is gone the drum stops like a slip stop. START is refused (here and on the
  // server) unless the app reports PRESENT with live video.
  var DEMO_PREV = 'froggy-demo-prev-mode';
  // Sawyer 2026-12-07: "change object to frog". The thing on the drum is called the frog wherever a person reads it;
  // the wire keeps its values (state "no object", reason "object gone"). A detector note is shown through this too.
  function frogWords(t) {
    return String(t || '').replace(/\b(an|the|any) object\b/gi, 'the frog').replace(/\bobjects\b/gi, 'frogs')
      .replace(/\bOBJECT\b/g, 'FROG').replace(/\bObject\b/g, 'Frog').replace(/\bobject\b/g, 'frog');
  }
  var lastDemo = null;
  // the big state line stays one line: a long one ("Frog gone at 176 rpm, stopped") steps its font down to fit
  function fitLine(e) {
    e.style.fontSize = '';
    for (var i = 0; i < 10 && e.clientWidth > 0 && e.scrollWidth > e.clientWidth; i++)
      e.style.fontSize = (parseFloat(getComputedStyle(e).fontSize) * 0.92) + 'px';
  }
  function demoOn(s) { var d = detLive(s); return !!(d && d.kind === 'presence' && d.demo === true); }
  // Sawyer 2026-12-07 "just remove auto and manual for now": the page offers Off and Demo only. Auto / Manual set
  // from elsewhere (the app's API) are still shown truthfully in the state line.
  var WATCH_WORD = { presence: 'BLUE FROG', slip: 'DETECTOR' };
  function demoReady(s) {
    var d = detLive(s);
    if (!d) return 'Demo needs the detector app running on the laptop.';
    if (d.kind !== 'presence' || d.mode !== 'active') return 'Switching the detector app to Demo...';
    if (d.video === false) return 'Demo: the detector app has no camera picture.';
    if (d.state !== 'present') return 'Demo: put the frog on the drum, drum stopped, and wait for FROG ON.';
    return '';
  }
  function demoGone(s) {
    var pend = s && s.lab_pending, d = s && s.detector, a = d && d.auto_slip;
    if (s && s.trial_id && a && a.detector === 'presence') return { rpm: a.rpm, stopped: !!a.acted };
    if (!s || s.trial_id) return null;
    if (pend && pend.demo) return pend.slip_source === 'auto' && pend.slip_rpm != null ? { rpm: pend.slip_rpm, stopped: true } : null;
    return lastDemo;          // the finished Demo's result stays shown until the next START
  }
  function demoHead(s) {
    var d = detLive(s), g = demoGone(s);
    if (g) return { t: 'Frog gone at ' + fmt(g.rpm, 0) + ' rpm' + (g.stopped ? ', stopped' : ''), obj: 'gone' };
    if (!d || d.kind !== 'presence') return { t: 'DEMO: switching the detector app', obj: 'none' };
    if (d.state === 'detector error') return { t: 'DEMO: DETECTOR ERROR', obj: 'gone' };
    if (d.state === 'present') return { t: s.trial_id ? 'DEMO: FROG ON, watching' : 'DEMO: FROG ON, ready', obj: 'present' };
    if (d.state === 'gone') return { t: 'DEMO: FROG GONE', obj: 'gone' };
    return { t: 'DEMO: NO FROG', obj: 'none' };
  }
  function detectorText(s) {
    var d = s.detector || {}, live = detLive(s), running = !!s.trial_id, a = d.auto_slip;
    var t, cls = '';
    if (live) {
      t = 'connected, ' + (d.demo === true ? 'Demo' : (d.kind === 'presence' ? 'blue frog, ' : '') + modeWord(d.mode)) + (d.mode === 'active' ? ' (stops the drum)' : d.mode === 'shadow' ? ' (you stop the drum)' : ' (not watching)');
      if (d.video === false) { t += ', no picture'; cls = 'amber'; } else cls = d.mode === 'off' ? '' : 'ok';
    } else if (d.connected) {
      t = 'last report too old, treated as not connected'; cls = 'amber';
    } else if (running && d.lost_in_trial) {
      t = 'DISCONNECTED (motor runs on: MARK SLIP)'; cls = 'amber';
    } else t = 'not connected';
    if (running && a) t += (a.detector === 'presence' ? '; frog gone ' : '; auto slip ') + fmt(a.rpm, 0) + ' rpm at ' + fmt(a.t_s, 2) + ' s' + (a.acted ? ', stopping' : '');
    return { t: t, cls: cls };
  }
  function renderDetector(s) {
    var x = detectorText(s), m = detMode(s), d = s.detector || {}, live = detLive(s);
    var M = DET_MODES[m === 'off' && live ? 'paused' : m], h = detHint(live, m, d, s), cls = h ? h.cls : x.cls;
    var demo = demoOn(s), t;
    if (h) t = h.t;                                          // a hint (under the buttons) is a sentence of its own
    else if (demo) { t = d.note ? 'Detector: ' + frogWords(d.note) : 'Demo: stops the drum when the frog is gone.'; cls = d.video === false || d.state === 'detector error' ? 'amber' : 'ok'; }
    else if (live && d.state === 'detector error') { t = 'Detector: ' + frogWords(d.note || 'detector error'); cls = 'amber'; }
    else t = live && d.video !== false ? M.d : 'Slip detector: ' + x.t;
    el.labDet.textContent = t; el.labDet.className = 'detmoded' + (cls ? ' ' + cls : '') + (h ? ' wrap' : ''); el.labDet.title = t;
    var kind = live && live.kind === 'presence' ? 'presence' : 'slip';
    var head = demo ? demoHead(s) : null, ht = head ? head.t : (m === 'off' ? M.t : M.t.replace('DETECTOR', WATCH_WORD[kind]));
    if (el.detModeTxt.textContent !== ht) { el.detModeTxt.textContent = ht; fitLine(el.detModeTxt); }
    el.detMode.setAttribute('data-mode', demo ? 'demo' : m);
    el.detMode.setAttribute('data-obj', head ? head.obj : '');
    if (el.detModeM) {                                      // the Motor view's copy: the same state line, same colours
      if (el.detModeTxtM.textContent !== ht) { el.detModeTxtM.textContent = ht; fitLine(el.detModeTxtM); }
      el.detModeTxtM.title = ht;
      el.detModeM.setAttribute('data-mode', demo ? 'demo' : m);
      el.detModeM.setAttribute('data-obj', head ? head.obj : '');
    }
    setIc(el.detModeIc, demo ? (head.obj === 'gone' ? 'alert-octagon' : 'circle-check') : M.ic);
    el.hdrDet.textContent = 'Detector: ' + (demo ? 'DEMO (stops when the frog is gone)' : m !== 'off' ? (kind === 'presence' ? 'BLUE FROG ' : '') + M.w + (m === 'active' ? ' (stops the drum)' : ' (you stop the drum)')
      : 'OFF, ' + (live ? 'detector connected' : s.trial_id && d.lost_in_trial ? 'DISCONNECTED' : 'no detector app'));
    el.hdrDet.className = 'sbp' + (x.cls ? ' ' + x.cls : '');
    renderDetButtons(live, m);
    renderDetBox(s);
  }

  // Off / Shadow / Active on the page. A press asks the motor program (POST /api/detector/mode, the same PIN as
  // START, never a start token: it cannot move the motor); the detector app gets the request in its next heartbeat
  // reply, switches, and its following heartbeat confirms it. The filled button is always the mode the app reports,
  // never just the request; while they differ the requested one is outlined and the detector line says so.
  var detAsk = { busy: false, err: '', errT: 0 };
  function detHint(live, m, d, s) {
    var req = live && live.request;
    if (detAsk.err && Date.now() - detAsk.errT < 8000) return { t: detAsk.err, cls: 'amber' };
    if (!live && (d.connected || (s.trial_id && d.lost_in_trial))) return null;      // a stale or lost app: said above
    if (!live) return { t: isDry() ? 'No detector app: froggy-sim starts it.' : 'No detector app: start FroggyDetector on the laptop.', cls: '' };
    if (!live.remote) return { t: 'Old detector app: update FroggyDetector to switch it from here.', cls: 'amber' };
    var rk = req && req.kind;
    if (req && (req.mode !== m || (rk && rk !== (live.kind || 'slip')))) {
      var w = req.demo ? 'DEMO' : (rk === 'presence' ? 'BLUE FROG ' : rk === 'slip' ? 'FROG SLIP ' : '') + modeWord(req.mode).toUpperCase();
      return { t: 'Requested ' + w + ', waiting for the detector app' + (req.age_s >= 3 ? ' (' + fmt(req.age_s, 0) + ' s)' : ''), cls: 'amber' };
    }
    return null;
  }
  function renderDetButtons(live, m) {
    var req = live && live.request, remote = !!(live && live.remote), demo = !!(live && live.kind === 'presence' && live.demo === true);
    var running = !!(state.st && state.st.trial_id);
    // Off / Auto / Manual / Demo are one choice, shown in the Lab AND the Motor view, always visible: the current one
    // is checked (in Demo only Demo); pressing Off, Auto or Manual while Demo is on leaves Demo for that mode
    el.lockBtn.hidden = !demo || (live.state === 'present') || running;
    el.lockBtn.disabled = detAsk.busy;
    [el.detBtns, el.detBtnsM].forEach(function (g) {
      if (!g) return;
      g.setAttribute('data-demo', demo ? '1' : '0');
      g.querySelectorAll('.demobtn').forEach(function (b) {
        b.setAttribute('aria-checked', String(demo));
        b.disabled = detAsk.busy || running || !live;
      });
      g.querySelectorAll('button[data-det]').forEach(function (b) {
        b.setAttribute('aria-checked', String(!demo && b.dataset.det === m));
        b.disabled = !remote || detAsk.busy;
        if (req && req.mode === b.dataset.det && (req.mode !== m || req.kind === 'slip' && demo)) b.setAttribute('data-pending', '1');
        else b.removeAttribute('data-pending');
      });
    });
  }
  async function detClick(e) {
    var b = e.target.closest('button');
    if (!b || b.disabled) return;
    var body, live = detLive(state.st);
    var isDemo = b.classList.contains('demobtn');
    if (isDemo && live && live.kind === 'presence' && live.demo === true) return;  // already in Demo: leave it with Off, Auto or Manual
    if (isDemo || b === el.lockBtn) {
      if (!live) { detAsk.err = 'Demo needs the detector app running on the laptop.'; detAsk.errT = Date.now(); if (state.st) renderDetector(state.st); return; }
      if (b === el.lockBtn) body = { mode: 'active', kind: 'presence', lock: true, demo: true };
      else body = { mode: 'active', kind: 'presence', demo: true };
    } else body = { mode: b.dataset.det, demo: false };   // Off: nothing watching (the detector kind is left alone)
    detAsk.busy = true; detAsk.err = '';
    if (state.st) renderDetector(state.st);
    try {
      var j = await api('/api/detector/mode', body);
      if (!j.ok) { detAsk.err = j.error || 'The server refused the mode change.'; detAsk.errT = Date.now(); }
    } catch (err) { detAsk.err = NOLINK; detAsk.errT = Date.now(); }
    detAsk.busy = false;
    if (state.st) renderDetector(state.st);
  }
  el.detBtns.addEventListener('click', detClick);
  if (el.detBtnsM) el.detBtnsM.addEventListener('click', detClick);

  // Detector box over the drum picture. Data shape: status.detector.box = [x, y, w, h], normalised 0..1 on the
  // UPRIGHT picture (froggy_slip.box_norm and the detector app's operator box; the camera hangs upside down and the
  // hub turns its picture 180 degrees, so this page's picture is upright too), status.detector.state = 'tracking' or
  // 'fired' (froggy_slip.SlipDetector.state). Drawn over the img, scaled to the shown picture inside its letterbox;
  // hidden when the detector is not fresh (detLive), there is no picture, or the box is not valid.
  function validBox(b) {
    if (!Array.isArray(b) || b.length !== 4) return false;
    for (var i = 0; i < 4; i++) if (typeof b[i] !== 'number' || !isFinite(b[i])) return false;
    return b[0] >= 0 && b[1] >= 0 && b[2] > 0 && b[3] > 0 && b[0] + b[2] <= 1.0001 && b[1] + b[3] <= 1.0001;
  }
  function renderDetBox(s) {
    var d = detLive(s), b = d && d.box;
    var pic = el.camWrap.getAttribute('data-cam') === 'live' && !el.cam.hidden;
    // never the slip detector's old hand-drawn box: the page only offers Off and Demo (Sawyer 2026-12-07)
    if (d && d.box_source === 'operator') b = null;
    if (!d || !validBox(b) || !pic) { el.detBox.hidden = true; return; }
    var nw = el.cam.naturalWidth || 640, nh = el.cam.naturalHeight || 480;
    var W = el.camWrap.clientWidth, H = el.camWrap.clientHeight, k = Math.min(W / nw, H / nh), dw = nw * k, dh = nh * k;
    var ox = (W - dw) / 2, oy = (H - dh) / 2;
    var st = el.detBox.style;
    st.left = (ox + b[0] * dw) + 'px'; st.top = (oy + b[1] * dh) + 'px'; st.width = (b[2] * dw) + 'px'; st.height = (b[3] * dh) + 'px';
    var slip = d.state === 'fired' || !!(s.trial_id && d.auto_slip), m = detMode(s), kind, tag;
    if (d.kind === 'presence') {
      var gone = d.state === 'gone' || slip;
      kind = gone ? 'slip' : d.state === 'present' ? 'track' : 'frog';
      tag = gone ? 'FROG GONE' : d.state === 'present' ? 'FROG' : 'frog seen, hold still';
    } else {
      kind = slip ? 'slip' : d.state === 'tracking' ? 'track' : 'frog';
      tag = (slip ? 'SLIP' : d.state === 'tracking' ? 'FROG, tracking' : 'FROG box') +
        (m === 'off' ? ', detection off' : ', ' + modeWord(m));
    }
    el.detBox.setAttribute('data-kind', kind);
    el.detBox.classList.toggle('tagin', oy + b[1] * dh < 22);       // no room above the box: the tag goes inside it
    if (el.detBoxTag.textContent !== tag) el.detBoxTag.textContent = tag;
    el.detBox.hidden = false;
  }
  el.cam.addEventListener('load', function () { if (state.st) renderDetBox(state.st); });
  window.addEventListener('resize', function () { if (state.st) renderDetBox(state.st); });
  if (window.ResizeObserver) new ResizeObserver(function () { if (state.st) renderDetBox(state.st); }).observe(el.camWrap);

  function labRow(id) { return labLog.rows.filter(function (r) { return r.trial_id === id; })[0]; }
  // Outcome step: the finished trial waiting for SAVE TRIAL, or (at rest, nothing waiting) a Trial log row being corrected
  function renderOutcome() {
    var s = state.st, ph = labState.phase, pend = s && s.lab_pending;
    var target = null, mode = 'idle';
    if (ph === 'outcome' && pend) { target = pend; mode = 'save'; }
    else if (ph === 'setup' && labState.sel) { var r = labRow(labState.sel); if (r) { target = { id: r.trial_id, name: r.name, outcome: r.outcome, notes: r.notes }; mode = 'fix'; } }
    if (target && labState.outFor !== target.id) {        // a new target: preset from the server, notes into the one Notes field
      if (mode === 'fix' && labState.draft === null) labState.draft = el.labNotes.value;    // keep the next trial's notes aside
      labState.outFor = target.id; labState.outPick = target.outcome || null; labState.outNotes = target.notes || '';
      if (mode === 'fix' || !el.labNotes.value) el.labNotes.value = target.notes || '';
      outSay('');
    }
    if (!target && labState.outFor) {                       // leaving a correction: the next trial's notes come back
      labState.outFor = null; labState.outPick = null;
      if (labState.draft !== null) { el.labNotes.value = labState.draft; labState.draft = null; }
    }
    moveNotes(!!target);
    el.labNotes.disabled = false;
    el.labOutSeg.querySelectorAll('button').forEach(function (b) {
      b.disabled = !target; b.setAttribute('aria-checked', String(!!target && b.dataset.out === labState.outPick));
    });
    el.labSave.hidden = !target; el.labCancel.hidden = mode !== 'fix';
    el.labSaveLbl.textContent = mode === 'fix' ? 'SAVE CORRECTION' : 'SAVE TRIAL';
    el.labSave.disabled = !target || !labState.outPick || state.busy;
    el.labOutTxt.textContent = mode === 'save' ? 'Outcome of ' + (target.name || target.id) + (labState.outPick ? '' : ': choose one, then SAVE TRIAL.')
      : mode === 'fix' ? 'Correcting ' + (target.name || target.id) + ' from the Trial log.'
      : 'Shown after the motor comes to rest.';
  }
  el.labOutSeg.addEventListener('click', function (e) {
    var b = e.target.closest('button'); if (!b || b.disabled) return;
    labState.outPick = b.dataset.out; renderOutcome();
  });
  el.labSave.addEventListener('click', async function () {
    var id = labState.outFor, fix = labState.phase !== 'outcome'; if (!id || !labState.outPick) return;
    var body = { id: id, outcome: labState.outPick, notes: keepSim(el.labNotes.value, labState.outNotes) };
    if (!fix) body.save = true;
    state.busy = true; renderLab();
    try {
      var j = await api('/api/lab/trial', body);
      if (!j.ok) { outSay(j.error || 'The server refused the change.'); return; }
      var name = (j.lab && j.lab.name) || id;
      if (fix) { labState.sel = null; markSel(); }
      else { el.labNotes.value = ''; labSay(''); }
      labState.outFor = null; labState.outPick = null;
      if (fix && labState.draft !== null) { el.labNotes.value = labState.draft; labState.draft = null; }
      outSay(fix ? 'Correction saved for ' + name + '.' : '');
      labTMsg((fix ? 'Corrected ' : 'Saved ') + name + ': ' + body.outcome + '.');
      if (j.status) render(j.status);
      await loadLabLog();
    } catch (err) { outSay('Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.'); }
    finally { state.busy = false; renderLab(); }
  });
  el.labCancel.addEventListener('click', function () { labState.sel = null; markSel(); renderLab(); });

  el.labStart.addEventListener('click', function (e) {
    if (!e.isTrusted || el.labStart.disabled) return;
    var sim = simSkip(), demo = demoMode();
    var p = { rpm: labRpmVal(), dir: labState.dir, accel_s: labRampVal(), lab: effFields() };
    if (demo) {
      var why = demoReady(state.st);
      if (why) { labSay(why); return; }
      p.demo = true;
      lastDemo = null;
    }
    if (!state.confirmed) {
      el.confirmTxt.textContent = (sim ? 'Simulation (dry run): ' : state.st && state.st.dry_run ? 'Dry run: ' : 'This spins the REAL motor: ') + (demo ? 'DEMO, ramp to ' +
        p.rpm + ' RPM ' + p.dir.toUpperCase() + ' over ' + p.accel_s + ' s; the drum stops when the frog is gone (or at STOP). Area clear?' : 'lab trial ' +
        el.labName.textContent + ', ramp to ' + p.rpm + ' RPM ' + p.dir.toUpperCase() + ' over ' + p.accel_s + ' s, hold until MARK SLIP or STOP. Area clear?');
      el.confirm.hidden = false; el.yes.focus();
      labSay('Confirm in the dialog to start the trial.');
      el.yes.onclick = function (ev) { if (!ev.isTrusted) return; state.confirmed = true; hideConfirm(); labRun(p); };
      return;
    }
    labRun(p);
  });
  async function labRun(p) {
    state.busy = true; renderButtons();
    try {
      var a = await api('/api/arm', { intent: 'speed' });
      if (!a.token) { labSay(a.error || 'No start token from the server.'); return; }
      p.token = a.token;
      var j = await api('/api/speed', p);
      if (j.ok) {
        labState.sel = null; markSel();
        if (p.lab && simNoted(p.lab.notes)) el.labNotes.value = p.lab.notes;     // the trial's notes, [sim] marker included
        var tl = j.status && j.status.trial_lab;
        msg(p.demo ? 'Demo started: ramping to ' + p.rpm + ' RPM. The drum stops when the frog is gone.' :
          'Trial ' + (tl ? tl.name : '') + ' started: ramping to ' + p.rpm + ' RPM. Press MARK SLIP when the frog slips.');
      } else labSay(j.error || 'The server refused the trial.');
      if (j.status) render(j.status);
    } catch (err) { labSay('Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.'); }
    finally { state.busy = false; renderButtons(); }
  }
  el.labStop.addEventListener('click', function () { hideConfirm(); simple('/api/stop', {}, 'Stopping with normal deceleration.'); });
  el.labSlip.addEventListener('click', async function () {
    try {
      var j = await api('/api/lab/slip', {});
      if (j.ok && j.slip) msg('Slip marked at ' + fmt(j.slip.slip_rpm, 0) + ' rpm (' + j.slip.slip_source + '), ' + fmt(j.slip.slip_g, 2) +
        ' g, ' + fmt(j.slip.slip_t_s, 1) + ' s into the trial. ' + (j.slip.after_auto ? 'Stored beside the automatic slip; the motor is already stopping.' : 'Stopping with normal deceleration.'));
      else labSay(j.error || 'The server refused the slip mark.');
      if (j.status) render(j.status);
    } catch (err) { labSay('Server not reachable. Check that the machine is on and this device is on the same Wi-Fi.'); }
  });

  async function loadLabLog() {
    try {
      var l = await api('/api/lab/trials');
      if (Array.isArray(l)) labLog.rows = l;
    } catch (e) { /* link loss: the status poll reports it */ }
    renderLabLog();
  }
  function fillList(dl, key) {
    var seen = {}, vals = [];
    labLog.rows.forEach(function (r) { var v = (r[key] || '').trim(); if (v && !seen[v.toLowerCase()]) { seen[v.toLowerCase()] = 1; vals.push(v); } });
    while (dl.firstChild) dl.removeChild(dl.firstChild);
    vals.sort().forEach(function (v) { var o = document.createElement('option'); o.value = v; dl.appendChild(o); });
  }
  // the long automatic name may wrap after each underscore (<wbr>, so a copied name has no extra characters)
  function nameCell(tr, name) {
    var td = document.createElement('td'); td.className = 'name';
    String(name).split('_').forEach(function (part, i, all) {
      td.appendChild(document.createTextNode(part + (i < all.length - 1 ? '_' : '')));
      if (i < all.length - 1) td.appendChild(document.createElement('wbr'));
    });
    tr.appendChild(td);
  }
  // Lab exports: the selected row, else the newest lab trial (selecting a row also opens its correction, so the
  // default never selects one by itself)
  // Download video on the picture: the trial video the server already records and serves (/api/trials/<id>.mp4),
  // for the trial the view's exports use (the selected row, else the newest trial)
  function camVidTarget() {
    if (ui.view === 'lab') return labTarget();
    var tg = exportTarget(); return tg ? tg.id : null;
  }
  function renderCamVid() {
    var id = camVidTarget(), ok = !!id && hasVideo(id);
    el.camVid.disabled = !ok;
    el.camVid.hidden = !ok && el.camWrap.getAttribute('data-cam') !== 'live';   // nothing to offer over the empty placeholder
    var t = ok ? 'Download video' : 'No trial video yet';
    if (el.camVidTxt.textContent !== t) el.camVidTxt.textContent = t;
    el.camVid.title = ok ? 'Download the video of ' + fileStem(id) : id ? 'No video for this trial' : 'No trial recorded yet';
  }
  el.camVid.addEventListener('click', function () {
    var id = camVidTarget(); if (!id || !hasVideo(id)) return;
    download('/api/trials/' + id + '.mp4', fileStem(id) + '.mp4', ui.view === 'lab' ? labTMsg : tmsg);
  });
  function labTarget() {
    if (labState.sel) return labState.sel;
    return labLog.rows.length ? labLog.rows[0].trial_id : null;
  }
  function markSel() {
    el.labBody.querySelectorAll('tr[data-id]').forEach(function (r) { r.setAttribute('aria-selected', String(r.dataset.id === labState.sel)); });
    var id = labTarget();
    el.labTCsv.disabled = el.labTPdf.disabled = !id;
    el.labTVid.disabled = !id || !hasVideo(id);
    el.labTVid.title = id && !hasVideo(id) ? 'No video for this trial' : '';
    renderCamVid();
    if (id && !labState.sel && !el.labTMsg.dataset.busy) labTMsg('Trial CSV, PDF and Video use the newest trial. Select a row to pick another or correct its outcome.');
  }
  function renderLabLog() {
    var body = el.labBody;
    while (body.firstChild) body.removeChild(body.firstChild);
    if (labState.sel && !labRow(labState.sel)) labState.sel = null;
    if (!labLog.rows.length) {
      var e = document.createElement('tr'); e.className = 'empty';
      var td = document.createElement('td'); td.colSpan = 9; td.textContent = 'No lab trials recorded yet'; e.appendChild(td);
      body.appendChild(e);
    }
    labLog.rows.forEach(function (r) {
      var tr = document.createElement('tr');
      tr.dataset.id = r.trial_id; tr.title = r.trial_id;
      nameCell(tr, r.name || '--');
      cell(tr, hhmmss(r.start_epoch));
      cell(tr, r.species || '--');
      cell(tr, r.frog_id || '--');
      cell(tr, r.trial_number == null ? '--' : String(r.trial_number), 'n');
      cell(tr, r.slip_rpm == null ? '--' : fmt(r.slip_rpm, 0), 'n');
      cell(tr, r.slip_g == null ? '--' : fmt(r.slip_g, 2), 'n');
      cell(tr, r.outcome || (r.saved === false ? 'not saved' : '--'));
      cell(tr, (r.notes || '').length > 60 ? r.notes.slice(0, 57) + '...' : (r.notes || ''), 'notes');
      tr.lastChild.title = r.notes || '';
      body.appendChild(tr);
    });
    markSel();
    el.labCsv.disabled = !labLog.rows.length;
    fillList(el.labSpecies, 'species'); fillList(el.labSurfaces, 'surface');
    renderLab();
  }
  el.labBody.addEventListener('click', async function (e) {
    var tr = e.target.closest('tr'); if (!tr || !tr.dataset.id) return;
    if (labState.phase !== 'setup') { labTMsg(labState.phase === 'running' ? 'A trial is running: the log opens again at rest.'
      : 'Save the outcome of the finished trial first.'); return; }
    var id = tr.dataset.id;
    labState.sel = id; markSel(); renderLab();
    try { await showTrial(id, labTMsg); } catch (err) { labTMsg('Could not load trial ' + id + ': ' + err.message); }
  });
  el.labCsv.addEventListener('click', function () {
    download('/api/lab/trials.csv', stamp(new Date()) + '_lab-trials.csv', labTMsg);
  });
  el.labTCsv.addEventListener('click', function () {
    var id = labTarget(); if (!id) return;
    download('/api/trials/' + id + '.csv', fileStem(id) + '.csv', labTMsg);
  });
  el.labTVid.addEventListener('click', function () {
    var id = labTarget(); if (!id || !hasVideo(id)) return;
    download('/api/trials/' + id + '.mp4', fileStem(id) + '.mp4', labTMsg);
  });
  el.labTPdf.addEventListener('click', async function () {
    var id = labTarget(); if (!id) return;
    el.labTPdf.disabled = true; el.labTMsg.dataset.busy = '1';
    try { await exportPdf(id, labTMsg); }
    finally { delete el.labTMsg.dataset.busy; markSel(); }
  });

  // Live cluster: at rest it describes the NEXT trial (blank slip, 0.0 s); running or awaiting its outcome, the current one
  function renderLive() {
    var s = state.st; if (!s) return;
    var ph = labState.phase, tl = s.trial_lab, pend = s.lab_pending, enc = encRpm(s);
    el.lvRpm.textContent = enc == null ? '---' : fmt(enc, 0);
    var rad = ph === 'running' && tl && tl.radius_mm != null ? tl.radius_mm : radiusMm();
    el.lvG.textContent = fmt(gAt(enc != null ? enc : s.rpm_cmd, rad), 2);
    el.lvState.textContent = el.rState.textContent;
    el.lvState.className = el.rState.className;
    if (ph === 'running') {
      el.lvElapsed.textContent = fmt(state.elapsed, 1);
      el.lvSlip.textContent = tl && tl.slip_rpm != null ? fmt(tl.slip_rpm, 0) : '';
      el.lvNum.textContent = tl && tl.trial_number != null ? String(tl.trial_number) : '--';
    } else if (ph === 'outcome') {
      el.lvElapsed.textContent = fmt(pend.duration_s != null ? pend.duration_s : state.elapsed, 1);
      el.lvSlip.textContent = pend.slip_rpm != null ? fmt(pend.slip_rpm, 0) : '';
      el.lvNum.textContent = pend.trial_number != null ? String(pend.trial_number) : '--';
    } else {
      el.lvElapsed.textContent = '0.0';
      el.lvSlip.textContent = '';
      el.lvNum.textContent = String(nextNumber());
    }
  }

  function labRender(s) {
    if (s.last_trial_id !== labState.lastId) { labState.lastId = s.last_trial_id; loadLabLog(); }
    renderLab();
  }

  (function () {
    var v = null;
    try { v = new URLSearchParams(location.search).get('view'); } catch (e) { /* old browser */ }
    if (v !== 'lab' && v !== 'motor') { try { v = localStorage.getItem(VIEW_KEY); } catch (e) { v = null; } }
    setView(v === 'lab' ? 'lab' : 'motor', false);
  })();
  renderLab();

  applyTheme();
  renderButtons();
  renderLink();
  poll();
})();
