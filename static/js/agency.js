/* 협력사(배달대행사) 포털 */
(function () {
  'use strict';
  var S = { me: null, offered: [], active: [], history: [], counts: {}, timeout: 90, timer: null, tick: null, loading: false };

  function $(id) { return document.getElementById(id); }

  async function init() {
    try {
      var me = await App.api('GET', '/api/auth/me');
      if (me.csrf) App.csrf = me.csrf;  // 다른 역할 세션이 남아 있어도 로그인 CSRF 통과
      if (me.user && me.user.role === 'agency') {
        App.csrf = me.csrf; App.user = me.user;
        enterApp(me.user);
      } else {
        $('agencyLogin').hidden = false;
      }
    } catch (e) {
      $('agencyLogin').hidden = false;
    }
  }

  function enterApp(user) {
    $('agencyLogin').hidden = true;
    $('agencyApp').hidden = false;
    var a = user.agency || {};
    $('agNameChip').textContent = a.name || user.displayName;
    $('agCodeChip').textContent = '코드 ' + (a.code || '-');
    $('agAdapterChip').textContent = a.adapterLabel || '-';
    $('agConnChip').textContent = a.connected ? '연동됨' : '테스트/미연동';
    $('agConnChip').className = 'chip ' + (a.connected ? 'live' : '');
    loadMe();
    loadOrders();
    loadKeys();
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      if (document.visibilityState === 'visible' && !$('agencyApp').hidden) loadOrders(true);
    }, 5000);
    if (S.tick) clearInterval(S.tick);
    S.tick = setInterval(updateCountdowns, 1000);
  }

  async function loadMe() {
    try {
      var d = await App.api('GET', '/api/agency/me');
      S.me = d;
      S.timeout = d.fallbackTimeoutSeconds || 90;
      $('agWebhookUrl').value = d.webhookUrl || '';
      $('agWebhookStatus').textContent = d.webhookUrl ? 'URL 등록됨' : 'URL 미설정';
      $('agSecretState').textContent = d.hasWebhookSecret ? '발급됨 (값은 비공개)' : '미발급 — 시크릿을 발급해 서명 검증에 사용하세요';
    } catch (e) { /* ignore */ }
  }

  async function loadOrders(silent) {
    if (S.loading) return;
    S.loading = true;
    try {
      var d = await App.api('GET', '/api/agency/orders');
      S.offered = d.offered || [];
      S.active = d.active || [];
      S.history = d.history || [];
      S.counts = d.counts || {};
      renderAll();
    } catch (e) {
      if (!silent) App.toast(e.message, 'error');
    } finally { S.loading = false; }
  }

  function myAgencyId() { return (S.me && S.me.agency && S.me.agency.id) || (App.user && App.user.agencyId) || null; }

  function renderAll() {
    renderKpis();
    renderOffered();
    renderActive();
    renderHistory();
  }

  function renderKpis() {
    var meId = myAgencyId();
    var done = S.history.filter(function (o) { return o.status === 'COMPLETED' && o.agency && o.agency.id === meId; }).length;
    var rej = 0;
    // 내가 거절/시간초과 후 다른 협력사로 넘어간 이력 추정: history 중 내가 담당하지 않은 건
    S.history.forEach(function (o) { if (!o.agency || o.agency.id !== meId) rej++; });
    $('agKpiOffered').textContent = App.num(S.offered.length);
    $('agKpiActive').textContent = App.num(S.active.length);
    $('agKpiDone').textContent = App.num(done);
    $('agKpiRej').textContent = App.num(rej);
    var cnt = $('agCntOffered');
    cnt.hidden = S.offered.length === 0;
    cnt.textContent = S.offered.length;
  }

  function routeBlock(o) {
    return '<div class="oc-route">' +
      '<div>📦 <span>' + App.esc(o.pickup.address) + (o.pickup.detail ? ' · ' + App.esc(o.pickup.detail) : '') + '</span>' +
        (o.pickup.contact ? ' <span class="muted tiny">(' + App.esc(o.pickup.contact) + ')</span>' : '') + '</div>' +
      '<div>🏁 <b>' + App.esc(o.drop.address) + (o.drop.detail ? ' · ' + App.esc(o.drop.detail) : '') + '</b>' +
        (o.drop.contact ? ' <span class="muted tiny">(' + App.esc(o.drop.contact) + ')</span>' : '') + '</div>' +
    '</div>';
  }

  function renderOffered() {
    var box = $('agencyOffered');
    if (!S.offered.length) {
      box.innerHTML = '<div class="card table-empty">지금은 배차 요청이 없습니다. 상점에서 새 주문이 접수되면 자동으로 표시됩니다.</div>';
      return;
    }
    box.innerHTML = S.offered.map(function (o) {
      var deadline = new Date(o.offeredAt).getTime() + (S.timeout * 1000);
      return '<div class="order-card fade-in" data-id="' + o.id + '">' +
        '<div class="oc-top">' +
          '<div class="row">' + App.channelBadge(o) + '<span class="oc-id mono">' + App.esc(o.orderId) + '</span>' +
            '<span class="chip">' + App.esc(o.store ? o.store.name : '') + '</span></div>' +
          '<div class="row">' + App.statusBadge(o.status, o.statusLabel) +
            '<span class="small muted">응답까지 <span class="countdown" data-deadline="' + deadline + '">--:--</span></span></div>' +
        '</div>' +
        '<div class="row-between">' + routeBlock(o) + '<div class="oc-fee">' + App.won(o.deliveryFee) + '</div></div>' +
        '<div class="oc-meta">' +
          '<span>결제 <strong>' + App.esc(o.paymentLabel) + '</strong></span>' +
          '<span>거리 <strong>' + (o.distanceKm || 0) + ' km</strong></span>' +
          '<span>권역 <strong>' + App.esc(o.district) + '</strong></span>' +
          '<span>배차 시도 <strong>' + o.attemptCount + '차</strong></span>' +
          '<span>요청 시각 <strong>' + App.fmtTime(o.offeredAt) + '</strong></span>' +
          (o.memo ? '<span>메모 <strong>' + App.esc(o.memo) + '</strong></span>' : '') +
        '</div>' +
        '<div class="oc-actions">' +
          '<button class="btn btn-success" type="button" data-aa="accept">수락 (배차완료)</button>' +
          '<button class="btn btn-danger" type="button" data-aa="reject">거절 → 다음 협력사</button>' +
          '<button class="btn btn-sm" type="button" data-aa="detail">상세</button>' +
        '</div>' +
      '</div>';
    }).join('');
    updateCountdowns();
  }

  function renderActive() {
    var box = $('agencyActive');
    if (!S.active.length) {
      box.innerHTML = '<div class="card table-empty">진행 중인 배달이 없습니다.</div>';
      return;
    }
    box.innerHTML = S.active.map(function (o) {
      var nextBtn = o.status === 'ACCEPTED'
        ? '<button class="btn btn-primary" type="button" data-aa="pickup">픽업 완료</button>'
        : '<button class="btn btn-success" type="button" data-aa="complete">배달 완료</button>';
      return '<div class="order-card fade-in" data-id="' + o.id + '">' +
        '<div class="oc-top">' +
          '<div class="row">' + App.channelBadge(o) + '<span class="oc-id mono">' + App.esc(o.orderId) + '</span>' +
            '<span class="chip">' + App.esc(o.store ? o.store.name : '') + '</span></div>' +
          '<div class="row">' + App.statusBadge(o.status, o.statusLabel) + '</div>' +
        '</div>' +
        '<div class="row-between">' + routeBlock(o) + '<div class="oc-fee">' + App.won(o.deliveryFee) + '</div></div>' +
        '<div class="oc-meta">' +
          '<span>결제 <strong>' + App.esc(o.paymentLabel) + '</strong></span>' +
          '<span>배차완료 <strong>' + App.fmtTime(o.acceptedAt) + '</strong></span>' +
          (o.pickedUpAt ? '<span>픽업완료 <strong>' + App.fmtTime(o.pickedUpAt) + '</strong></span>' : '') +
          (o.memo ? '<span>메모 <strong>' + App.esc(o.memo) + '</strong></span>' : '') +
        '</div>' +
        '<div class="oc-actions">' +
          nextBtn +
          '<button class="btn btn-sm" type="button" data-aa="detail">상세</button>' +
          '<button class="btn btn-sm btn-danger" type="button" data-aa="cancel">배달 취소</button>' +
        '</div>' +
      '</div>';
    }).join('');
  }

  function renderHistory() {
    var box = $('agencyHistory');
    if (!S.history.length) {
      box.innerHTML = '<div class="card table-empty">완료·이력이 없습니다.</div>';
      return;
    }
    var meId = myAgencyId();
    box.innerHTML = S.history.map(function (o) {
      var mine = o.agency && o.agency.id === meId;
      var note = o.status === 'COMPLETED' && mine ? '내 배달완료' :
                 o.status === 'CANCELED' ? '취소' : o.status === 'FAILED' ? '배정 실패' :
                 (o.status === 'COMPLETED' ? '다른 협력사 완료' : '다른 협력사 진행/완료');
      return '<div class="order-card" data-id="' + o.id + '">' +
        '<div class="oc-top">' +
          '<div class="row">' + App.channelBadge(o) + '<span class="oc-id mono">' + App.esc(o.orderId) + '</span></div>' +
          '<div class="row">' + App.statusBadge(o.status, o.statusLabel) + '<span class="chip">' + App.esc(note) + '</span></div>' +
        '</div>' +
        '<div class="row-between">' + routeBlock(o) + '<div class="oc-fee">' + App.won(o.deliveryFee) + '</div></div>' +
        '<div class="oc-meta">' +
          '<span>상점 <strong>' + App.esc(o.store ? o.store.name : '') + '</strong></span>' +
          '<span>접수 <strong>' + App.fmtTime(o.createdAt) + '</strong></span>' +
          (o.completedAt ? '<span>완료 <strong>' + App.fmtTime(o.completedAt) + '</strong></span>' : '') +
          (o.cancelReason ? '<span>사유 <strong>' + App.esc(o.cancelReason) + '</strong></span>' : '') +
        '</div>' +
        '<div class="oc-actions"><button class="btn btn-sm" type="button" data-aa="detail">상세</button></div>' +
      '</div>';
    }).join('');
  }

  function updateCountdowns() {
    var now = Date.now();
    App.qsa('.countdown').forEach(function (el) {
      var dl = Number(el.getAttribute('data-deadline'));
      var left = Math.max(0, Math.round((dl - now) / 1000));
      var m = Math.floor(left / 60), s = left % 60;
      el.textContent = (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
      if (left <= 0) { el.textContent = '전환 대기'; }
    });
  }

  async function openDetail(pk) {
    try {
      var d = await App.api('GET', '/api/agency/orders/' + pk);
      var o = d.order;
      var body =
        '<div class="row" style="margin-bottom:10px">' + App.channelBadge(o) + App.statusBadge(o.status, o.statusLabel) +
          '<span class="mono small muted">' + App.esc(o.orderId) + '</span></div>' +
        '<dl class="kv">' +
          '<dt>상점</dt><dd>' + App.esc(o.store ? o.store.name : '') + ' (' + App.esc(o.store ? o.store.code : '') + ')</dd>' +
          '<dt>픽업</dt><dd>' + App.esc(o.pickup.address) + (o.pickup.detail ? ' · ' + App.esc(o.pickup.detail) : '') + (o.pickup.contact ? ' / ' + App.esc(o.pickup.contact) : '') + '</dd>' +
          '<dt>도착지</dt><dd>' + App.esc(o.drop.address) + (o.drop.detail ? ' · ' + App.esc(o.drop.detail) : '') + (o.drop.contact ? ' / ' + App.esc(o.drop.contact) : '') + '</dd>' +
          '<dt>배달료</dt><dd><strong>' + App.won(o.deliveryFee) + '</strong> (중계 수수료 ' + App.won(o.relayFee) + ')</dd>' +
          '<dt>결제 방식</dt><dd>' + App.esc(o.paymentLabel) + '</dd>' +
          '<dt>거리 · 권역</dt><dd>' + (o.distanceKm || 0) + ' km · ' + App.esc(o.district) + '</dd>' +
          '<dt>배차 시도</dt><dd>' + o.attemptCount + '회</dd>' +
          (o.memo ? '<dt>메모</dt><dd>' + App.esc(o.memo) + '</dd>' : '') +
        '</dl>' +
        '<hr class="divider">' +
        '<h4 style="font-size:13.5px;font-weight:750;margin-bottom:10px">진행 타임라인</h4>' +
        '<ul class="timeline">' + (o.timeline || []).map(function (t) {
          return '<li class="ev-' + App.esc(t.status) + '"><div class="tl-head"><span>' + App.esc(t.statusLabel) + '</span>' +
            '<span class="tl-time">' + App.fmtTime(t.createdAt) + '</span></div>' +
            '<div class="tl-msg">' + App.esc(t.message) + '</div></li>';
        }).join('') + '</ul>';
      App.openModal({ title: '주문 상세', body: body, wide: true });
    } catch (e) { App.toast(e.message, 'error'); }
  }

  async function action(pk, act) {
    var o = S.offered.concat(S.active).filter(function (x) { return x.id === pk; })[0];
    var label = { accept: '수락', reject: '거절', pickup: '픽업 완료', complete: '배달 완료', cancel: '배달 취소' }[act];
    if (act === 'reject') {
      var ok = await App.confirm('주문 ' + (o ? o.orderId : '') + ' 을(를) 거절할까요?\n다음 협력사로 자동 전환됩니다.', { title: '배차 거절', okLabel: '거절', danger: true });
      if (!ok) return;
    }
    if (act === 'cancel') {
      var ok2 = await App.confirm('배달을 취소할까요? 주문은 취소 상태가 되고 상점·관리자에게 반영됩니다.', { title: '배달 취소', okLabel: '취소하기', danger: true });
      if (!ok2) return;
    }
    try {
      var d = await App.api('POST', '/api/agency/orders/' + pk + '/' + act, {});
      var st = d.order.statusLabel;
      App.toast((o ? o.orderId : '') + ' → ' + label + ' 처리 (' + st + ')', 'success');
      loadOrders();
    } catch (e) { App.toast(e.message, 'error'); }
  }

  async function loadKeys() {
    try {
      var d = await App.api('GET', '/api/agency/api-keys');
      var tbody = $('agKeyTable').querySelector('tbody');
      if (!d.apiKeys || !d.apiKeys.length) {
        tbody.innerHTML = '<tr><td colspan="6" class="table-empty">발급된 API 키가 없습니다. 위의 <strong>API 키 발급</strong> 버튼으로 생성하세요.</td></tr>';
        return;
      }
      var meId = (App.user && App.user.agencyId) || null;
      tbody.innerHTML = d.apiKeys.map(function (k) {
        return '<tr><td>' + App.esc(k.label) + '</td><td class="mono small">' + App.esc(k.keyPrefix) + '</td>' +
          '<td>' + (k.active ? '<span class="badge b-ok">활성</span>' : '<span class="badge b-off">폐기됨</span>') + '</td>' +
          '<td class="small">' + App.fmtDateTime(k.createdAt) + '</td>' +
          '<td class="small">' + (k.lastUsedAt ? App.fmtDateTime(k.lastUsedAt) : '—') + '</td>' +
          '<td>' + (k.active ? '<button class="btn btn-sm btn-danger" type="button" data-revoke="' + k.id + '">폐기</button>' : '') + '</td></tr>';
      }).join('');
    } catch (e) { /* ignore */ }
  }

  function bind() {
    App.bindLogin('agencyLoginForm', 'agency', enterApp);
    $('agLogout').addEventListener('click', App.logout);
    App.initTabs($('agencyTabs'), function (name) {
      if (name === 'settings') { loadMe(); loadKeys(); }
      if (name === 'offered' || name === 'active' || name === 'history') loadOrders();
    });
    $('agRefreshBtn').addEventListener('click', function () { loadOrders(); });

    document.addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('[data-aa]') : null;
      if (!btn) return;
      var card = btn.closest('.order-card');
      if (!card) return;
      var pk = Number(card.getAttribute('data-id'));
      var act = btn.getAttribute('data-aa');
      if (act === 'detail') openDetail(pk);
      else action(pk, act);
    });

    $('agWebhookSave').addEventListener('click', async function () {
      var url = $('agWebhookUrl').value.trim();
      try {
        var d = await App.api('PATCH', '/api/agency/settings', { webhookUrl: url });
        $('agWebhookStatus').textContent = d.webhookUrl ? 'URL 등록됨' : 'URL 미설정';
        App.toast('웹훅 URL이 저장되었습니다.', 'success');
      } catch (e) { App.toast(e.message, 'error'); }
    });

    $('agSecretBtn').addEventListener('click', async function () {
      var ok = await App.confirm('웹훅 시크릿을 발급/재발급할까요?\n기존 시크릿은 즉시 무효화되며 새 값은 한 번만 표시됩니다.', { title: '웹훅 시크릿 발급', okLabel: '발급' });
      if (!ok) return;
      try {
        var d = await App.api('POST', '/api/agency/webhook-secret', {});
        $('agSecretReveal').hidden = false;
        $('agSecretValue').textContent = d.webhookSecret;
        $('agSecretState').textContent = '발급됨 (값은 비공개)';
        App.toast('새 웹훅 시크릿이 발급되었습니다.', 'success');
      } catch (e) { App.toast(e.message, 'error'); }
    });
    $('agSecretCopy').addEventListener('click', function () { App.copy($('agSecretValue').textContent); });

    $('agKeyIssueBtn').addEventListener('click', async function () {
      var ok = await App.confirm('협력사 API 키를 발급/재발급할까요?\n기존 활성 키는 즉시 폐기되며 새 키는 한 번만 표시됩니다.', { title: '협력사 API 키 발급', okLabel: '발급' });
      if (!ok) return;
      try {
        var d = await App.api('POST', '/api/agency/api-keys', {});
        $('agKeyReveal').hidden = false;
        $('agKeyValue').textContent = d.apiKey;
        App.toast('새 API 키가 발급되었습니다.', 'success');
        loadKeys();
      } catch (e) { App.toast(e.message, 'error'); }
    });
    $('agKeyCopy').addEventListener('click', function () { App.copy($('agKeyValue').textContent); });

    App.on($('agKeyTable'), 'click', '[data-revoke]', async function (ev, el) {
      var ok = await App.confirm('이 API 키를 폐기할까요? 이 키를 쓰는 연동은 즉시 인증에 실패합니다.', { title: 'API 키 폐기', okLabel: '폐기', danger: true });
      if (!ok) return;
      try {
        await App.api('DELETE', '/api/agency/api-keys/' + el.getAttribute('data-revoke'));
        App.toast('API 키가 폐기되었습니다.', 'success');
        loadKeys();
      } catch (e) { App.toast(e.message, 'error'); }
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    bind();
    init();
  });
})();
