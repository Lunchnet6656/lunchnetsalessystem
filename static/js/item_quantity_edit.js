/* item_quantity_edit.js — 持参数の修正（修正の表・消し込み・編集バー）。
 * 数の変更は［保存］でまとめて送る（同時修正の検出はサーバー）。✓は押した瞬間に画面へ出し、裏でまとめて送る。 */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var root = $('iq');
  var D = JSON.parse($('iq-data').textContent);
  var CSRF = root.querySelector('[name=csrfmiddlewaretoken]').value;
  var STORE_KEY = 'iq-edit-restore';

  var products = D.products, locations = D.locations;
  var bentos = products.filter(function (p) { return !p.extra; });
  // 列のidは "L<販売場所id>" / "X<振分だけの項目id>"（文字のまま扱う）。skip＝消し込み不要（振分設定）
  var offIds = {}, skipIds = {}, activeCount = 0;
  locations.forEach(function (l) {
    if (l.off) offIds[l.id] = true;
    else if (l.skip) skipIds[l.id] = true;
    else activeCount++;
  });
  // 便の区切り：振分設定の順に並べ、便が変わる所で切る。便なしの列は1列で1区切り
  var segments = [], segStart = {};
  locations.forEach(function (l) {
    var last = segments[segments.length - 1];
    if (last && l.route && last.route === l.route) { last.locs.push(l); return; }
    segments.push({ route: l.route, name: l.route ? l.routeName : '', time: l.routeTime, locs: [l] });
    segStart[l.id] = true;
  });

  var dirty = {};          // key → 未保存の数
  var sel = null;          // {p, l}（l=null はメニュー行だけ選択）
  var mode = 'edit';
  var saving = false;
  var pend = {};           // ✓の送信待ち key → true/false
  var inflight = null;     // 送信中の✓
  var unsent = {};         // 送信に失敗して再送待ちの key
  var timer = null, retryDelay = 1000;
  var leaving = false;
  var lastAction = null;   // 直前の✓操作 [{p, l, prev}]（［戻す］用・1回分）

  function key(p, l) { return p + ':' + l; }
  function cell(p, l) { return D.cells[key(p, l)] || (D.cells[key(p, l)] = { cur: 0, plan: 0, ck: false }); }
  function val(p, l) { var k = key(p, l); return k in dirty ? dirty[k] : cell(p, l).cur; }
  function nDirty() { return Object.keys(dirty).length; }
  function nPending() { return Object.keys(pend).length + (inflight ? Object.keys(inflight).length : 0); }
  function esc(s) { return String(s).replace(/[&<>"']/g, function (c) { return '&#' + c.charCodeAt(0) + ';'; }); }
  function fmt(n) { return n.toLocaleString('ja-JP'); }
  function sgn(n) { return n > 0 ? '+' + n : n < 0 ? '−' + (-n) : '±0'; }
  function diffText(d) { return '（' + sgn(d) + '）'; }
  function productOf(id) { for (var i = 0; i < products.length; i++) if (products[i].id === id) return products[i]; }
  function locationOf(id) { for (var i = 0; i < locations.length; i++) if (locations[i].id === id) return locations[i]; }
  function rowTotals(p) {
    var now = 0, plan = 0;
    locations.forEach(function (l) { now += val(p, l.id); plan += cell(p, l.id).plan; });
    return { now: now, plan: plan };
  }
  // 持っていく数が0のマスは配るものが無いので、✓しなくても済み
  // 消し込み不要の列は✓の対象外（済みにも未にも数えない）
  function isZeroDone(p, l) { return !offIds[l] && !skipIds[l] && val(p, l) === 0; }
  function isDone(p, l) { return !offIds[l] && !skipIds[l] && (val(p, l) === 0 || cell(p, l).ck); }
  function doneCount(p) {
    var n = 0;
    locations.forEach(function (l) { if (isDone(p, l.id)) n++; });
    return n;
  }
  // 2面はサーバーが受信の時に決めたもの。修正で入れ替わらないよう画面で計算し直さない
  function twoBadge(p) { return productOf(p).two ? '<span class="iq-2men" aria-label="2面">2面</span>' : ''; }

  /* ── 製造の±：あと＝記録の合計 −（現在の合計 − 最初の記録の時の合計）。記録より前の修正は数えない ── */
  function memosOf(p) { return D.memos[p] || []; }
  function memoSum(p) { return memosOf(p).reduce(function (s, m) { return s + (m.voided ? 0 : m.n); }, 0); }
  function memoBase(p) {
    var live = memosOf(p).filter(function (m) { return !m.voided; });
    return live.length ? live[0].base : rowTotals(p).now;
  }
  // 現在の合計は未保存の修正込み（−を押した瞬間に減る方が分かりやすい）
  function remain(p) { return memoSum(p) - (rowTotals(p).now - memoBase(p)); }
  function adjBadge(p, attr) {
    if (!memoSum(p)) return '';
    var r = remain(p);
    return r === 0 ? '<span class="iq-adj iq-adj--ok"' + (attr || '') + '>調整済み</span>'
      : '<span class="iq-adj"' + (attr || '') + '>あと ' + sgn(r) + '</span>';
  }
  // (大2)：持参数のうち大盛り。修正画面では直さないので、未保存込みの数より多ければ赤枠で知らせる
  function bigHtml(p, l, v) {
    var b = cell(p, l).big;
    if (!b || offIds[l]) return '';
    var over = b > v;
    return '<span class="iq-big' + (over ? ' iq-big--over' : '') + '"' + (over ? ' title="大盛りが持参数より多い"' : '') + '>(大' + b + ')</span>';
  }
  function bigLabel(p, l) { var b = cell(p, l).big; return b ? ' 大盛り' + b : ''; }
  // スマホ幅では「製造 −n」を省いて印だけ（バーの2行目が［±記録］に重ならないように）
  function memoLine(p, lead) {
    var s = memoSum(p);
    return s ? (lead ? ' ・ ' : '') + '<span class="iq-mfull">製造 ' + sgn(s) + ' </span>' + adjBadge(p) : '';
  }
  // その行の未保存の差。起点はサーバーが「保存済みの合計＋この差」で出す（他の端末の保存をこの画面が知らなくてもずれない）
  function rowPending(p) {
    var d = 0;
    Object.keys(dirty).forEach(function (k) { var ids = k.split(':'); if (+ids[0] === p) d += dirty[k] - cell(p, ids[1]).cur; });
    return d;
  }

  /* ── 一覧の表（数の修正もここ） ── */
  function renderGrid() {
    var h = '<thead><tr class="iq-route-row"><th class="c-name"></th><th class="c-tot"></th>';
    segments.forEach(function (sg) {
      h += '<th colspan="' + sg.locs.length + '" class="iq-rs">' + (sg.route ? esc(sg.name) + '<span class="iq-rtime">' + esc(sg.time) + '</span>' : '') + '</th>';
    });
    h += '</tr><tr class="iq-loc-row"><th class="c-name">メニュー</th><th class="c-tot">合計</th>';
    locations.forEach(function (l) {
      var cls = 'iq-loc' + (segStart[l.id] ? ' iq-rs' : '') + (l.off ? ' iq-off' : '') + (sel && sel.l === l.id ? ' iq-colfocus' : '');
      var badge = l.off ? '<span class="badge text-bg-secondary iq-colbadge">中止</span>'
        : (l.submitted ? '<span class="badge text-bg-secondary iq-colbadge iq-submitted">提出済</span>' : '') +
          (l.skip ? '<span class="badge text-bg-light border iq-colbadge iq-skipbadge">✓不要</span>' : '');
      h += '<th class="' + cls + '">' + badge + '<span class="iq-vname">' + esc(l.name) + '</span></th>';
    });
    h += '</tr></thead><tbody>';
    var colNow = {}, colPlan = {}, gNow = 0, gPlan = 0;
    products.forEach(function (p) {
      var t = rowTotals(p.id), dc = p.extra ? 0 : doneCount(p.id);
      var rc = [];
      if (sel && sel.p === p.id) rc.push('iq-focus');
      if (p.extra) rc.push('iq-extra');
      // 一覧のメニュー名は <button> なので、あとの印は入れ子のボタンにせず data-memo で拾う
      var sub = (p.extra ? '' : adjBadge(p.id, ' data-memo="' + p.id + '"')) + (dc ? '<span class="iq-ckcount">✓' + dc + '/' + activeCount + '</span>' : '');
      h += '<tr' + (rc.length ? ' class="' + rc.join(' ') + '"' : '') + '><td class="c-name"><button type="button" class="iq-menu" data-menu="' + p.id + '">' +
        '<span class="iq-mline">' + twoBadge(p.id) + esc(p.name) + (p.extra ? '<span class="badge text-bg-light iq-extra-badge">合計外</span>' : '') + '</span>' +
        (sub ? '<span class="iq-msub">' + sub + '</span>' : '') + '</button></td>' +
        '<td class="c-tot iq-row-total"><div class="iq-tot-now">' + fmt(t.now) + '</div>' +
        (t.now !== t.plan ? '<div class="iq-tot-plan">予定' + fmt(t.plan) + '</div>' : '') + '</td>';
      locations.forEach(function (l) {
        var c = cell(p.id, l.id), v = val(p.id, l.id), k = key(p.id, l.id);
        if (!p.extra) { colNow[l.id] = (colNow[l.id] || 0) + v; colPlan[l.id] = (colPlan[l.id] || 0) + c.plan; }
        var cls = ['iq-cell'];
        if (segStart[l.id]) cls.push('iq-rs');
        if (l.off) cls.push('iq-cell--off');
        if (v === 0) cls.push('iq-cell--zero');
        if (v !== c.plan) cls.push('iq-cell--diff');
        if (k in dirty) cls.push('iq-cell--dirty');
        if (sel && sel.p === p.id && sel.l === l.id) cls.push('iq-cell--selected');
        h += '<td class="' + cls.join(' ') + '"><button type="button" data-product="' + p.id + '" data-location="' + l.id +
          '" data-plan="' + c.plan + '" data-current="' + v + '" aria-label="' + esc(p.name + ' ' + l.name + ' 現在' + v + bigLabel(p.id, l.id) + ' 予定' + c.plan) + '">' +
          (!p.extra && isDone(p.id, l.id) ? '<span class="iq-tick" aria-hidden="true">✓</span>' : '') + '<span class="iq-n">' + v + '</span>' + bigHtml(p.id, l.id, v) +
          (v !== c.plan ? '<span class="iq-plan">予定' + c.plan + '</span>' : '') + '</button></td>';
      });
      h += '</tr>';
    });
    locations.forEach(function (l) { gNow += colNow[l.id] || 0; gPlan += colPlan[l.id] || 0; });
    h += '</tbody><tfoot><tr><td class="c-name">合計</td><td class="c-tot" id="iq-grand-total"><div class="iq-ft">' + fmt(gNow) + '</div>' +
      (gNow !== gPlan ? '<div class="iq-ftp">予定' + fmt(gPlan) + '</div>' : '') + '</td>';
    locations.forEach(function (l) {
      var n = colNow[l.id] || 0, pl = colPlan[l.id] || 0;
      h += '<td class="iq-col-total' + (segStart[l.id] ? ' iq-rs' : '') + '"><div class="iq-ft">' + n + '</div>' + (n !== pl ? '<div class="iq-ftp">予定' + pl + '</div>' : '') + '</td>';
    });
    h += '</tr></tfoot>';
    var box = $('iq-gridbox'), sx = box.scrollLeft, sy = box.scrollTop;
    $('iq-grid').innerHTML = h;
    // 合計の列はメニュー名の列の右に固定する。名前＋2面の実際の幅に合わせないと重なる
    var nameW = 0;
    $('iq-grid').querySelectorAll('tbody .c-name').forEach(function (td) { nameW = Math.max(nameW, Math.ceil(td.getBoundingClientRect().width)); });
    if (nameW) root.style.setProperty('--iq-name-w', nameW + 'px');
    box.scrollLeft = sx; box.scrollTop = sy;
    $('iq-sum-now').textContent = fmt(gNow);
    $('iq-sum-plan').textContent = gNow !== gPlan ? '予定 ' + fmt(gPlan) : '';
  }

  /* ── 消し込み（1メニューに集中） ── */
  function renderCheck() {
    if (!sel || productOf(sel.p).extra) sel = { p: bentos[0].id, l: null };
    var p = sel.p, idx = bentos.indexOf(productOf(p));
    $('iq-chips').innerHTML = bentos.map(function (x) {
      var dc = doneCount(x.id);
      return '<button type="button" class="iq-chip' + (x.id === p ? ' on' : '') + (dc === activeCount ? ' done' : '') + '" data-chip="' + x.id + '">' +
        twoBadge(x.id) + esc(x.name) + '<span class="iq-pg">' + dc + '/' + activeCount + '</span>' + adjBadge(x.id) + '</button>';
    }).join('');
    var dc = doneCount(p), t = rowTotals(p), done = dc === activeCount;
    var kh = $('iq-khead');
    kh.classList.toggle('done', done);
    kh.innerHTML = '<span class="iq-kname">' + twoBadge(p) + '<span class="iq-km">' + esc(productOf(p).name) + '</span></span>' +
      '<span class="iq-kp">' + (done ? '消し込み完了' : '消し込み <b>' + dc + '</b>／' + activeCount + '店') + '</span>' +
      '<span class="iq-kp iq-kp-total">合計 ' + fmt(t.now) + '</span>' + adjBadge(p, ' data-memo="' + p + '" role="button" tabindex="0"') +
      '<span class="iq-spacer"></span>' +
      '<button type="button" class="btn btn-outline-secondary iq-h" id="iq-undo"' + (lastAction ? '' : ' disabled') + '>戻す</button>' +
      (idx < bentos.length - 1 ? '<button type="button" class="btn btn-primary iq-h" id="iq-next">次のメニュー</button>' : '');
    function tile(l) {
      var c = cell(p, l.id), v = val(p, l.id), k = key(p, l.id), cls = ['iq-tile'];
      // タイルの高さを守るため、(大2) と予定は数字の下の1行に横並び
      var sub = l.off ? '' : bigHtml(p, l.id, v) + (v !== c.plan ? '<span class="iq-tp">予定' + c.plan + '</span>' : '');
      if (l.off) cls.push('iq-tile--off');
      else if (l.skip) cls.push('iq-tile--skip');
      if (v === 0) cls.push('iq-tile--zero');
      if (v !== c.plan && !l.off) cls.push('iq-tile--diff');
      if (k in dirty) cls.push('iq-tile--dirty');
      if (isDone(p, l.id)) cls.push('iq-tile--done');
      if (sel.l === l.id) cls.push('iq-tile--selected');
      return '<div class="' + cls.join(' ') + '" data-l="' + l.id + '" role="button" tabindex="' + (l.off || l.skip || isZeroDone(p, l.id) ? -1 : 0) +
        '" aria-pressed="' + isDone(p, l.id) + '" aria-label="' + esc(l.name + ' ' + (l.off ? '中止' : v + bigLabel(p, l.id)) + (l.skip && !l.off ? ' 消し込み不要' : '')) + '">' +
        '<span class="iq-tl">' + esc(l.name) + '</span><span class="iq-tn">' + (l.off ? '中止' : v) + '</span>' +
        (sub ? '<span class="iq-tsub">' + sub + '</span>' : '') +
        (l.skip && !l.off ? '<span class="iq-tskip">✓不要</span>' : '') +
        (unsent[k] ? '<span class="iq-unsent">未送信</span>' : '') + '</div>';
    }
    $('iq-tiles').innerHTML = segments.map(function (sg) {
      var act = sg.locs.filter(function (l) { return !l.off && !l.skip; });
      var dn = act.filter(function (l) { return isDone(p, l.id); }).length, ok = act.length && dn === act.length;
      var name = sg.route ? sg.name : sg.locs[0].name;
      var allOff = sg.locs.every(function (l) { return l.off; });
      var sub = allOff ? '中止' : !act.length ? '<span class="iq-rskip">✓不要</span>'
        : ok ? '<span class="iq-rok">済</span>' : '✓' + dn + '/' + act.length;
      return '<section class="iq-rsec"><div class="iq-rhd' + (ok ? ' ok' : '') + '"><span class="iq-rn">' + esc(name) + '</span>' +
        '<span class="iq-rsub">' + (sg.route ? esc(sg.time) + '発 ・ ' : '') + sub + '</span></div>' +
        '<div class="iq-tcol">' + sg.locs.map(tile).join('') + '</div></section>';
    }).join('');
    fitTiles();
    var on = $('iq-chips').querySelector('.on');
    if (on && on.scrollIntoView) on.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }

  /* ── 編集バー ── */
  function setDisabled(ids, flag) { ids.forEach(function (id) { $(id).disabled = flag; }); }
  function renderBar() {
    var t = $('iq-target'), n = nDirty(), inp = $('iq-input');
    var menuSel = sel && !productOf(sel.p).extra;
    var mb = $('iq-memo-open'), hold = D.editable && nDirty() > 0;
    mb.disabled = !menuSel || (!D.editable && !memosOf(sel.p).length);
    // 未保存の修正があるあいだは記録させない。押せない理由をトーストで出すため disabled にはせず見た目と aria だけ
    mb.classList.toggle('iq-memo-btn--hold', hold);
    if (hold) mb.setAttribute('aria-disabled', 'true'); else mb.removeAttribute('aria-disabled');
    if (!D.editable) {
      t.innerHTML = sel ? '<div><span class="iq-bar-menu">' + esc(productOf(sel.p).name) + '</span><span class="iq-bar-x">×</span><span class="iq-bar-none">閲覧のみ</span></div>' +
          '<div class="iq-line2">' + ((menuSel && memoLine(sel.p, false)) || '&nbsp;') + '</div>'
        : '<div class="iq-bar-none">閲覧のみ</div><div class="iq-line2">&nbsp;</div>';
      setDisabled(['iq-minus', 'iq-plus', 'iq-input', 'iq-reset', 'iq-cancel', 'iq-save'], true);
      return;
    }
    if (!sel) {
      t.innerHTML = '<div class="iq-bar-none">マス未選択</div><div class="iq-line2">&nbsp;</div>';
      setDisabled(['iq-minus', 'iq-plus', 'iq-input', 'iq-reset'], true); inp.value = '';
    } else {
      var p = productOf(sel.p), r = rowTotals(sel.p), d = r.now - r.plan;
      var rowLine = '<span class="iq-l2-plan">行の</span>合計 ' + fmt(r.now) + '／予定 ' + fmt(r.plan) + ' <span id="iq-row-diff" class="' + (d === 0 ? 'ok' : '') + '">' + diffText(d) + '</span>' +
        (p.extra ? '' : memoLine(sel.p, true));
      if (sel.l === null) {
        t.innerHTML = '<div><span class="iq-bar-menu">' + esc(p.name) + '</span><span class="iq-bar-x">×</span><span class="iq-bar-none">店未選択</span></div>' +
          '<div class="iq-line2">' + rowLine + '</div>';
        setDisabled(['iq-minus', 'iq-plus', 'iq-input', 'iq-reset'], true); inp.value = '';
      } else {
        var l = locationOf(sel.l), v = val(sel.p, sel.l), c = cell(sel.p, sel.l);
        var bigPart = !c.big ? '' : c.big > v ? '<span class="text-danger">大' + c.big + ' &gt; 持参数 ' + v + '</span> ・ ' : '大' + c.big + ' ・ ';
        var line2 = l.submitted ? '<span class="text-danger">日計表提出済み・日計表には反映なし</span>'
          : '<span class="iq-l2-plan">予定 ' + c.plan + ' ・ </span>' + bigPart + rowLine;
        t.innerHTML = '<div><span class="iq-bar-menu">' + esc(p.name) + '</span><span class="iq-bar-x">×</span><span class="iq-bar-loc">' + esc(l.name) + '</span></div>' +
          '<div class="iq-line2">' + line2 + '</div>';
        $('iq-minus').disabled = saving || v <= 0;
        $('iq-plus').disabled = saving;
        inp.disabled = saving;
        if (document.activeElement !== inp) { inp.value = v; inp.classList.remove('is-invalid'); }
        $('iq-reset').disabled = saving || v === c.plan;
      }
    }
    var dc = $('iq-dirty-count');
    dc.hidden = !n; dc.textContent = '未保存 ' + n;
    $('iq-cancel').disabled = saving || !n;
    var s = $('iq-save');
    s.disabled = saving || !n;
    s.innerHTML = saving ? '<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>保存中' : '保存';
  }

  function render() {
    if (mode === 'edit') renderGrid(); else renderCheck();
    renderBar();
  }

  function setVal(v) {
    if (!sel || sel.l === null || saving) return;
    var k = key(sel.p, sel.l);
    v = Math.max(0, v);
    if (v === cell(sel.p, sel.l).cur) delete dirty[k]; else dirty[k] = v;
    render();
  }

  /* ── 通知（バーの上に短く出す） ── */
  var toastTimer = null;
  function toast(msg, warn) {
    var old = document.querySelector('.iq-toast');
    if (old) old.remove();
    var t = document.createElement('div');
    t.className = 'iq-toast' + (warn ? ' warn' : '');
    t.setAttribute('role', 'status');
    t.textContent = msg;
    $('iq-bar').appendChild(t);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { t.remove(); }, warn ? 4000 : 2000);
  }
  function showAlert(kind, msg, btnLabel, onBtn) {
    var a = $('iq-alert');
    a.className = 'iq-alert alert alert-' + kind;
    a.innerHTML = '<span>' + esc(msg) + '</span>' + (btnLabel ? '<button type="button" class="btn btn-sm btn-outline-' + kind + '" id="iq-alert-btn">' + esc(btnLabel) + '</button>' : '');
    a.hidden = false;
    if (btnLabel) $('iq-alert-btn').onclick = onBtn;
    fit();
  }
  function hideAlert() { $('iq-alert').hidden = true; fit(); }

  /* ── 保存（数の変更） ── */
  function reload() {
    leaving = true;
    try {
      var box = $('iq-gridbox');
      sessionStorage.setItem(STORE_KEY, JSON.stringify({
        date: D.date, mode: mode, sel: sel, sx: box.scrollLeft, sy: box.scrollTop, ty: $('iq-tiles').scrollTop,
      }));
    } catch (e) { /* 使えなければ左上から */ }
    location.reload();
  }
  function save() {
    if (saving || !nDirty()) return;
    saving = true; hideAlert(); render();
    var sent = Object.keys(dirty).map(function (k) {
      var ids = k.split(':');
      return { product_id: +ids[0], location_id: ids[1], value: dirty[k], base: D.cells[k] ? D.cells[k].cur : 0 };
    });
    fetch(root.dataset.saveUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
      body: JSON.stringify({ upload_id: D.uploadId, changes: sent }),
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) { return { res: res, data: data }; });
    }).then(function (r) {
      var data = r.data;
      if (r.res.ok && data.ok) {
        // ✓の送信待ちを先に出し切ってから読み直す（読み直しで✓が消えないように）
        waitChecks(reload);
        return;
      }
      saving = false;
      if (data.reupload) {
        showAlert('warning', '振分表から再受信あり・未保存 ' + nDirty() + '件は取りやめ', '再読み込み', function () { dirty = {}; reload(); });
      } else if (data.conflicts) {
        data.conflicts.forEach(function (c) {
          var k = key(c.product_id, c.location_id);
          cell(c.product_id, c.location_id).cur = c.current;
          delete dirty[k];
        });
        var first = data.conflicts[0].label, more = data.conflicts.length - 1;
        showAlert('warning', '他の修正あり：' + first + (more ? ' ほか' + more + '件' : ''));
      } else {
        showAlert('danger', '保存失敗・未保存 ' + nDirty() + '件はそのまま', '再送', save);
      }
      render();
    }).catch(function () {
      saving = false;
      showAlert('danger', '通信エラー・未保存 ' + nDirty() + '件はそのまま', '再送', save);
      render();
    });
  }

  /* ── ✓の保存（約1秒ためてまとめて送る・失敗は自動で再送） ── */
  function setCheck(p, l, on) {
    var k = key(p, l);
    cell(p, l).ck = on;
    pend[k] = on;
    if (!timer) timer = setTimeout(flushChecks, 1000);
  }
  function flushChecks() {
    timer = null;
    if (inflight || !Object.keys(pend).length) return;
    var batch = pend; pend = {}; inflight = batch;
    var body = Object.keys(batch).map(function (k) {
      var ids = k.split(':');
      return { product_id: +ids[0], location_id: ids[1], checked: batch[k] };
    });
    fetch(root.dataset.checksUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
      body: JSON.stringify({ checks: body }),
    }).then(function (res) {
      if (!res.ok) throw new Error(res.status);
      inflight = null; retryDelay = 1000;
      var had = Object.keys(unsent).length;
      Object.keys(batch).forEach(function (k) { delete unsent[k]; });
      if (had && mode === 'check') renderCheck();
      if (Object.keys(pend).length && !timer) timer = setTimeout(flushChecks, 1000);
    }).catch(function () {
      inflight = null;
      Object.keys(batch).forEach(function (k) {
        if (!(k in pend)) pend[k] = batch[k];
        unsent[k] = true;
      });
      retryDelay = Math.min(retryDelay * 2, 30000);
      if (!timer) timer = setTimeout(flushChecks, retryDelay);
      if (mode === 'check') renderCheck();
    });
  }
  function waitChecks(done) {
    if (!nPending()) { done(); return; }
    if (timer) { clearTimeout(timer); timer = null; }
    flushChecks();
    var tries = 0;
    (function poll() {
      // 通信が切れていて✓が送れない時は待ち続けない（✓は画面を開き直すと未保存として消える）
      if (!nPending() || ++tries > 30) { done(); return; }
      setTimeout(poll, 100);
    })();
  }
  window.addEventListener('online', function () {
    if (timer) { clearTimeout(timer); timer = null; }
    flushChecks();
  });
  function refreshChecks() {
    // 他の端末で付けた✓をモード切替のたびに取り込む（常時の自動更新はしない）
    return fetch(root.dataset.checksUrl, { credentials: 'same-origin' }).then(function (res) {
      if (!res.ok) throw new Error(res.status);
      return res.json();
    }).then(function (data) {
      var on = {};
      data.checked.forEach(function (k) { on[k] = true; });
      Object.keys(D.cells).forEach(function (k) {
        if (k in pend || (inflight && k in inflight)) return;
        D.cells[k].ck = !!on[k];
      });
      data.checked.forEach(function (k) {
        if (!D.cells[k]) { var ids = k.split(':'); cell(+ids[0], ids[1]).ck = true; }
      });
      render();
    }).catch(function () { /* 取れなければ手元の表示のまま */ });
  }

  /* ── 高さ合わせ：表（消し込みのタイル）の下に編集バーがちょうど来るように ── */
  function fit() {
    var bar = $('iq-bar'), target = mode === 'edit' ? $('iq-gridbox') : $('iq-tiles');
    var top = target.getBoundingClientRect().top + window.scrollY;
    var h = window.innerHeight - top - bar.offsetHeight - 4;
    if (h < 320) {
      // スマホ：見出しの分だけページを送れば、表がナビバーと編集バーの間いっぱいに使える
      var nav = document.querySelector('.navbar');
      h = window.innerHeight - (nav ? nav.offsetHeight : 0) - bar.offsetHeight - 8;
    }
    target.style.height = Math.max(220, h) + 'px';
    if (mode === 'check') fitTiles();
  }
  // 便の列は縦になぞるので縦スクロールさせない。一番長い便の列が高さに収まるようにタイルを縮める
  var longest = Math.max.apply(null, segments.map(function (sg) { return sg.locs.length; }));
  function fitTiles() {
    var box = $('iq-tiles');
    if (!box.clientHeight) return;
    var h = Math.floor((box.clientHeight - 24 - 66 - 8 * (longest - 1)) / longest);
    // 大盛りがあるメニューは数字の下に1行増えるので、タイルを低くしすぎない
    var hasBig = sel && locations.some(function (l) { return cell(sel.p, l.id).big; });
    box.style.setProperty('--iq-tile-h', Math.max(hasBig ? 68 : 56, Math.min(84, h)) + 'px');
  }
  window.addEventListener('resize', fit);

  function setMode(m) {
    if (m === mode) return;
    mode = m;
    $('iq-mode-edit').className = 'btn ' + (m === 'edit' ? 'btn-primary' : 'btn-outline-secondary');
    $('iq-mode-check').className = 'btn ' + (m === 'check' ? 'btn-primary' : 'btn-outline-secondary');
    $('iq-mode-edit').setAttribute('aria-pressed', m === 'edit');
    $('iq-mode-check').setAttribute('aria-pressed', m === 'check');
    $('iq-gridbox').hidden = m !== 'edit';
    $('iq-kview').hidden = m !== 'check';
    render(); fit();
    refreshChecks();
    refreshMemos();
  }

  /* ── 操作 ── */
  $('iq-grid').addEventListener('click', function (e) {
    var mm = e.target.closest('[data-memo]');
    if (mm) { sel = { p: +mm.dataset.memo, l: null }; render(); openMemo(); return; }
    var mb = e.target.closest('button[data-menu]');
    if (mb) { sel = { p: +mb.dataset.menu, l: null }; render(); return; }
    var b = e.target.closest('button[data-product]');
    if (!b) return;
    if (offIds[b.dataset.location]) { toast('中止の店は修正不可', true); return; }
    sel = { p: +b.dataset.product, l: b.dataset.location };
    render();
  });
  $('iq-minus').onclick = function () { setVal(val(sel.p, sel.l) - 1); };
  $('iq-plus').onclick = function () { setVal(val(sel.p, sel.l) + 1); };
  $('iq-reset').onclick = function () { setVal(cell(sel.p, sel.l).plan); };
  $('iq-input').addEventListener('change', function (e) {
    var s = e.target.value.trim();
    if (!/^\d+$/.test(s)) {
      e.target.classList.add('is-invalid');
      $('iq-target').querySelector('.iq-line2').innerHTML = '<span class="text-danger">0以上の整数</span>';
      return;
    }
    e.target.classList.remove('is-invalid');
    setVal(parseInt(s, 10));
  });
  $('iq-input').addEventListener('keydown', function (e) { if (e.key === 'Enter') e.target.blur(); });
  $('iq-save').onclick = save;
  $('iq-cancel').onclick = function () {
    $('iq-confirm-text').textContent = '未保存の修正 ' + nDirty() + '件を取消';
    $('iq-act').hidden = true; $('iq-confirm').hidden = false;
  };
  $('iq-confirm-no').onclick = function () { $('iq-act').hidden = false; $('iq-confirm').hidden = true; };
  $('iq-confirm-yes').onclick = function () {
    dirty = {}; $('iq-act').hidden = false; $('iq-confirm').hidden = true; render();
  };

  if ($('iq-mode-edit')) {
    $('iq-mode-edit').onclick = function () { setMode('edit'); };
    $('iq-mode-check').onclick = function () { setMode('check'); };
  }
  $('iq-chips').addEventListener('click', function (e) {
    var c = e.target.closest('[data-chip]');
    if (c) { sel = { p: +c.dataset.chip, l: null }; render(); $('iq-tiles').scrollTop = 0; }
  });
  $('iq-khead').addEventListener('click', function (e) {
    if (e.target.closest('[data-memo]')) { openMemo(); return; }
    if (!e.target.closest('#iq-next')) return;
    var idx = bentos.indexOf(productOf(sel.p));
    sel = { p: bentos[idx + 1].id, l: null };
    render(); $('iq-tiles').scrollTop = 0;
  });

  // ✓は指を離した時に確定。指が動いたら（スクロール）✓しない。縦になぞって別の店に入ったら、
  // 最初の店の状態に合わせて通過した店をまとめて付ける／外す
  var MOVE = 10;
  var touch = null;
  function tileAt(x, y) {
    var el = document.elementFromPoint(x, y);
    return el && el.closest('#iq-tiles .iq-tile');
  }
  function checkable(l) { return !offIds[l] && !skipIds[l] && !isZeroDone(sel.p, l); }
  function applyTo(l) {
    if (touch.seen[l] || !checkable(l)) return;
    touch.seen[l] = true;
    var prev = cell(sel.p, l).ck;
    if (prev !== touch.to) { touch.changes.push({ p: sel.p, l: l, prev: prev }); setCheck(sel.p, l, touch.to); }
    sel = { p: sel.p, l: l };
  }
  function finish(changes) {
    if (changes.length) lastAction = changes;
    render();
    if (changes.length && doneCount(sel.p) === activeCount) toast(productOf(sel.p).name + ' 消し込み完了');
  }
  $('iq-tiles').addEventListener('pointerdown', function (e) {
    var el = e.target.closest('.iq-tile');
    if (!el || (e.pointerType === 'mouse' && e.button !== 0)) return;
    var l = el.dataset.l;
    if (offIds[l]) { toast('中止の店', true); return; }
    if (skipIds[l] || isZeroDone(sel.p, l)) return;
    // タッチは押した要素に自動で捕まえられ、指の下のタイルが取れなくなるので外す
    if (el.hasPointerCapture && el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
    touch = { x: e.clientX, y: e.clientY, l: l, moved: false, drag: false, to: !cell(sel.p, l).ck, seen: {}, changes: [] };
  });
  // なぞり中は描き直さず印だけ付ける（指を置いた要素を消すと iPad は以後の指の動きを送らなくなる）
  function markTile(l) {
    var t = $('iq-tiles').querySelector('.iq-tile[data-l="' + l + '"]');
    if (t) t.classList.toggle('iq-tile--done', !!cell(sel.p, l).ck);
  }
  window.addEventListener('pointermove', function (e) {
    if (!touch) return;
    var dx = Math.abs(e.clientX - touch.x), dy = Math.abs(e.clientY - touch.y);
    if (!touch.drag && dx > MOVE && dx > dy) { touch = null; return; }  // 横＝スクロール
    if (dx > MOVE || dy > MOVE) touch.moved = true;
    var el = tileAt(e.clientX, e.clientY);
    if (!el) return;
    var l = el.dataset.l;
    if (!touch.drag && l !== touch.l) { touch.drag = true; applyTo(touch.l); markTile(touch.l); }
    if (touch.drag) { applyTo(l); markTile(l); }
    if (touch.drag && e.cancelable) e.preventDefault();
  });
  window.addEventListener('pointerup', function () {
    if (!touch) return;
    var t = touch;
    touch = null;
    if (!t.drag && t.moved) return;
    if (!t.drag) { touch = t; applyTo(t.l); touch = null; }
    finish(t.changes);
  });
  window.addEventListener('pointercancel', function () {
    if (touch && touch.drag) { var t = touch; touch = null; finish(t.changes); return; }
    touch = null;
  });
  $('iq-tiles').addEventListener('keydown', function (e) {
    var el = e.target.closest('.iq-tile');
    if (!el || (e.key !== 'Enter' && e.key !== ' ') || !checkable(el.dataset.l)) return;
    e.preventDefault();
    touch = { to: !cell(sel.p, el.dataset.l).ck, seen: {}, changes: [] };
    applyTo(el.dataset.l);
    var t = touch; touch = null;
    finish(t.changes);
    var again = $('iq-tiles').querySelector('[data-l="' + el.dataset.l + '"]');
    if (again) again.focus();
  });
  $('iq-khead').addEventListener('click', function (e) {
    if (!e.target.closest('#iq-undo') || !lastAction) return;
    lastAction.forEach(function (a) { setCheck(a.p, a.l, a.prev); });
    lastAction = null;
    render();
  });

  $('iq-khead').addEventListener('keydown', function (e) {
    if ((e.key === 'Enter' || e.key === ' ') && e.target.closest('[data-memo]')) { e.preventDefault(); openMemo(); }
  });

  /* ── 製造の±ダイアログ（記録・取消はその場で保存。数の［保存］とは別） ── */
  var mmVal = 0, mmBusy = false, mmAsk = null, mmVoidErr = null;
  function memoPost(body) {
    return fetch(root.dataset.memoUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': CSRF },
      body: JSON.stringify(body),
    }).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (data) {
        if (!res.ok || !data.ok) { var err = new Error(res.status); err.server = true; throw err; }
        takeMemos(data);
      });
    });
  }
  // 再送のあと記録の起点は新しい数になるが、この画面のマスは古いまま。混ぜると「あと」を誤るので取り込まず読み直しを促す
  function takeMemos(data) {
    if (data.uploadId !== D.uploadId) {
      var n = nDirty();
      showAlert('warning', '振分表から再受信あり' + (n ? '・未保存 ' + n + '件は取りやめ' : ''), '再読み込み', function () { dirty = {}; reload(); });
      return false;
    }
    D.memos = data.memos;
    return true;
  }
  // 他の端末の記録は、モード切替とダイアログを開いた時に取り込む（常時の自動更新はしない）
  function refreshMemos() {
    return fetch(root.dataset.memoUrl, { credentials: 'same-origin' }).then(function (res) {
      if (!res.ok) throw new Error(res.status);
      return res.json();
    }).then(function (data) {
      if (!takeMemos(data)) return;
      render();
      if ($('iq-memo').open) renderMemo();
    }).catch(function () { /* 取れなければ手元の表示のまま */ });
  }
  function openMemo() {
    if (!sel || productOf(sel.p).extra) return;
    if (D.editable && nDirty()) { toast('未保存の修正あり・保存か取消', true); return; }
    mmVal = 0; mmAsk = null; mmVoidErr = null;
    if (D.editable) { $('iq-mm-note').value = ''; $('iq-mm-err').hidden = true; }
    renderMemo();
    $('iq-memo').showModal();
    refreshMemos();
  }
  function renderMemo() {
    var p = sel.p, r = rowTotals(p), s = memoSum(p), adj = s ? r.now - memoBase(p) : 0;
    // 見出しはメニュー名だけ（スマホで×と重ならないように）。「製造の過不足」は読み上げで伝える
    $('iq-memo-t').innerHTML = twoBadge(p) + '<span>' + esc(productOf(p).name) + '</span>';
    $('iq-memo-t').setAttribute('aria-label', '製造の過不足 ' + productOf(p).name);
    $('iq-mm-sum').innerHTML = (D.editable ? '' : '<span class="badge text-bg-secondary">閲覧のみ</span>') +
      '<span>製造 <b>' + sgn(s) + '</b></span><span>記録後の修正 <b>' + sgn(adj) + '</b></span>' + adjBadge(p) +
      '<span class="iq-spacer"></span><span class="iq-muted">合計 ' + fmt(r.now) + '／予定 ' + fmt(r.plan) + '</span>';
    if (D.editable) {
      var v = $('iq-mm-val');
      v.textContent = sgn(mmVal);
      v.className = 'iq-mm-val' + (mmVal < 0 ? ' minus' : mmVal > 0 ? ' plus' : '');
      $('iq-mm-minus').disabled = mmBusy || mmVal <= -30;
      $('iq-mm-plus').disabled = mmBusy || mmVal >= 30;
      $('iq-mm-save').disabled = mmBusy || mmVal === 0;
      $('iq-mm-save').innerHTML = mmBusy ? '<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>記録中' : '記録';
    }
    var list = memosOf(p).slice().reverse();
    $('iq-mm-list').innerHTML = list.length ? list.map(function (m) {
      var op = m.voided ? '<span class="iq-mm-voided">取消 ' + esc(m.voided) + '</span>'
        : !D.editable ? ''
        : mmVoidErr === m.id ? '<span class="text-danger">通信エラー</span> <button type="button" class="btn btn-outline-secondary iq-mm-op" data-ask="' + m.id + '">取消</button>'
        : mmAsk === m.id ? '<button type="button" class="btn btn-outline-secondary iq-mm-op" data-back="' + m.id + '">戻す</button> <button type="button" class="btn btn-outline-danger iq-mm-op" data-void="' + m.id + '">取消</button>'
        : '<button type="button" class="btn btn-outline-secondary iq-mm-op" data-ask="' + m.id + '">取消</button>';
      return '<tr' + (m.voided ? ' class="void"' : '') + '><td>' + esc(m.at) + '</td><td class="n">' + sgn(m.n) + '</td>' +
        '<td class="note"><span class="note-t">' + esc(m.note) + '</span></td><td class="by">' + esc(m.by) + '</td><td class="op">' + op + '</td></tr>';
    }).join('') : '<tr><td class="text-muted">記録なし</td></tr>';
  }
  if (D.editable) {
    $('iq-mm-minus').onclick = function () { mmVal = Math.max(-30, mmVal - 1); renderMemo(); };
    $('iq-mm-plus').onclick = function () { mmVal = Math.min(30, mmVal + 1); renderMemo(); };
    $('iq-mm-save').onclick = function () {
      if (!mmVal || mmBusy) return;
      // 二重記録を避けるため、失敗しても自動で送り直さない
      var p = sel.p, n = mmVal;
      mmBusy = true; $('iq-mm-err').hidden = true; renderMemo();
      memoPost({ product_id: p, n: n, note: $('iq-mm-note').value.trim(), pending: rowPending(p) }).then(function () {
        mmBusy = false;
        $('iq-memo').close();
        render();
        toast(productOf(p).name + ' ' + sgn(n) + ' 記録');
      }).catch(function (err) {
        mmBusy = false;
        $('iq-mm-err').textContent = err.server ? '記録失敗・未記録' : '通信エラー・未記録';
        $('iq-mm-err').hidden = false;
        renderMemo();
      });
    };
  }
  $('iq-mm-list').addEventListener('click', function (e) {
    var b = e.target.closest('button');
    if (!b) return;
    if (b.dataset.ask) { mmAsk = +b.dataset.ask; mmVoidErr = null; }
    if (b.dataset.back) mmAsk = null;
    if (b.dataset.void) {
      var id = +b.dataset.void;
      b.disabled = true;
      memoPost({ void: id }).then(function () { mmAsk = null; render(); renderMemo(); })
        .catch(function () { mmAsk = null; mmVoidErr = id; renderMemo(); });
      return;
    }
    renderMemo();
  });
  $('iq-memo').addEventListener('close', function () { mmAsk = null; mmVoidErr = null; $('iq-memo-open').focus(); });
  $('iq-memo-open').onclick = openMemo;

  // 未保存のまま日付を変えない（保存か取消を先に）
  root.querySelectorAll('.iq-dates a').forEach(function (a) {
    a.addEventListener('click', function (e) {
      if (nDirty()) { e.preventDefault(); toast('未保存の修正あり・保存か取消', true); }
    });
  });
  window.addEventListener('beforeunload', function (e) {
    if (leaving || (!nDirty() && !nPending())) return;
    e.preventDefault(); e.returnValue = '';
  });

  // 保存後の「保存 3件」は base.html のお知らせ欄ではなく、バーの上に短く出す（表の高さを奪わないため）
  var msgs = document.querySelector('.alert-messages');
  if (msgs) {
    var a = msgs.querySelector('.alert');
    if (a) toast(a.textContent.trim(), !a.classList.contains('alert-success'));
    msgs.remove();
  }

  // 読み直し前のモード・選択・スクロール位置へ戻す
  var restore = null;
  try {
    restore = JSON.parse(sessionStorage.getItem(STORE_KEY) || 'null');
    sessionStorage.removeItem(STORE_KEY);
  } catch (e) { restore = null; }
  if (restore && restore.date === D.date) {
    if (restore.sel && productOf(restore.sel.p) && (restore.sel.l === null || locationOf(restore.sel.l))) sel = restore.sel;
    if (restore.mode === 'check' && $('iq-mode-check')) {
      mode = 'check';
      $('iq-mode-edit').className = 'btn btn-outline-secondary';
      $('iq-mode-check').className = 'btn btn-primary';
      $('iq-mode-edit').setAttribute('aria-pressed', 'false');
      $('iq-mode-check').setAttribute('aria-pressed', 'true');
      $('iq-gridbox').hidden = true; $('iq-kview').hidden = false;
    }
  }
  render(); fit();
  if (restore && restore.date === D.date) {
    $('iq-gridbox').scrollLeft = restore.sx || 0;
    $('iq-gridbox').scrollTop = restore.sy || 0;
    $('iq-tiles').scrollTop = restore.ty || 0;
  }
})();
