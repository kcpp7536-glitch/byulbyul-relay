/* 상점 포털 */
(function () {
  'use strict';
  var S = { user: null, me: null, orders: [], filter: '', timer: null, loading: false };

  function $(id) { return document.getElementById(id); }

  async function init() {
    try {
      var me = await App.api('GET', '/api/auth/me');
      if (me.csrf) App.csrf = me.csrf;  // 다른 역할 세션이 남아 있어도 로그인 CSRF 통과
      if (me.user && me.user.role === 'store') {
        App.csrf = me.csrf; App.user = me.user;
        enterApp(me.user);
      } else {
        $('storeLogin').hidden = false;
      }
    } catch (e) {
      $('storeLogin').hidden = false;
    }
  }

  function enterApp(user) {
    $('storeLogin').hidden = true;
    $('storeApp').hidden = false;
    $('storeNameChip').textContent = (user.store && user.store.name) || user.displayName;
    $('storeCodeChip').textContent = '코드 ' + ((user.store && user.store.code) || '-');
    $('storeDistrictChip').textContent = ((user.store && user.store.district) || '-') + ' 권역';
    loadMe();
    loadOrders();
    loadKeys();
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      if (document.visibilityState === 'visible' && !$('storeApp').hidden) loadOrders(true);
    }, 5000);
  }

  async function loadMe() {
    try {
      var d = await App.api('GET', '/api/store/me');
      S.me = d;
      var p = d.pricing || {};
      $('storeCoverage').textContent = (p.coverageDistricts || []).join(' · ');
      $('storeBaseFee').textContent = App.won(p.baseFee) + ' (' + p.baseDistanceKm + 'km)';
      $('storeExtraFee').textContent = App.won(p.per100mFee) + ' / 100m';
      $('storeRelayRate').textContent = p.relayFeeRate + '%';
      $('storeTimeout').textContent = p.fallbackTimeoutSeconds + '초';
    } catch (e) { /* ignore */ }
  }

  async function loadOrders(silent) {
    if (S.loading) return;
    S.loading = true;
    try {
      var d = await App.api('GET', '/api/store/orders');
      S.orders = d.orders || [];
      renderKpis();
      renderOrders();
    } catch (e) {
      if (!silent) App.toast(e.message, 'error');
    } finally { S.loading = false; }
  }

  function renderKpis() {
    var active = 0, completed = 0, ended = 0, fee = 0;
    S.orders.forEach(function (o) {
      if (['RECEIVED', 'OFFERED', 'ACCEPTED', 'PICKED_UP'].indexOf(o.status) >= 0) active++;
      if (o.status === 'COMPLETED') { completed++; fee += o.deliveryFee || 0; }
      if (o.status === 'CANCELED' || o.status === 'FAILED') ended++;
    });
    $('kpiActive').textContent = App.num(active);
    $('kpiCompleted').textContent = App.num(completed);
    $('kpiCanceled').textContent = App.num(ended);
    $('kpiFee').textContent = App.won(fee);
    var tabOrders = document.querySelector('[data-tab="orders"]');
    if (tabOrders) tabOrders.textContent = '주문 현황' + (active ? ' (' + active + ')' : '');
  }

  function matchFilter(o) {
    if (!S.filter) return true;
    if (S.filter === 'ACTIVE') return ['RECEIVED', 'OFFERED', 'ACCEPTED', 'PICKED_UP'].indexOf(o.status) >= 0;
    if (S.filter === 'COMPLETED') return o.status === 'COMPLETED';
    if (S.filter === 'ENDED') return o.status === 'CANCELED' || o.status === 'FAILED';
    return true;
  }

  function agencyLine(o) {
    if (o.agency) return '<strong>' + App.esc(o.agency.name) + '</strong>';
    if (o.offeredAgency) return '<strong>' + App.esc(o.offeredAgency.name) + '</strong> <span class="muted">(배차요청 중)</span>';
    return '<span class="muted">배정 대기</span>';
  }

  function renderOrders() {
    var box = $('storeOrderList');
    var list = S.orders.filter(matchFilter);
    if (!list.length) {
      box.innerHTML = '<div class="card table-empty">' + (S.orders.length ? '조건에 맞는 주문이 없습니다.' : '아직 접수한 배달 주문이 없습니다. <strong>＋ 새 배달 접수</strong>에서 첫 주문을 접수해 보세요.') + '</div>';
      return;
    }
    box.innerHTML = list.map(function (o) {
      var isActive = ['RECEIVED', 'OFFERED', 'ACCEPTED'].indexOf(o.status) >= 0;
      var canRetry = o.status === 'CANCELED' || o.status === 'FAILED';
      var eta = o.expectedPickupAt ? App.fmtClock(o.expectedPickupAt) : '—';
      return '<div class="order-card fade-in" data-id="' + o.id + '">' +
        '<div class="oc-top">' +
          '<div class="row">' + App.channelBadge(o) + '<span class="oc-id mono">' + App.esc(o.orderId) + '</span></div>' +
          '<div class="row">' + App.statusBadge(o.status, o.statusLabel) + '</div>' +
        '</div>' +
        '<div class="row-between">' +
          '<div class="oc-route">' +
            '<div>📦 <span>' + App.esc(o.pickup.address) + (o.pickup.detail ? ' · ' + App.esc(o.pickup.detail) : '') + '</span></div>' +
            '<div>🏁 <b>' + App.esc(o.drop.address) + (o.drop.detail ? ' · ' + App.esc(o.drop.detail) : '') + '</b></div>' +
          '</div>' +
          '<div class="oc-fee">' + App.won(o.deliveryFee) + '</div>' +
        '</div>' +
        '<div class="oc-meta">' +
          '<span>담당 협력사 ' + agencyLine(o) + '</span>' +
          '<span>결제 <strong>' + App.esc(o.paymentLabel) + '</strong></span>' +
          '<span>예상 픽업 <strong>' + eta + '</strong></span>' +
          '<span>시도 <strong>' + o.attemptCount + '회</strong></span>' +
          '<span>접수 <strong>' + App.fmtTime(o.createdAt) + '</strong></span>' +
          (o.memo ? '<span>메모 <strong>' + App.esc(o.memo) + '</strong></span>' : '') +
        '</div>' +
        '<div class="oc-actions">' +
          '<button class="btn btn-sm" type="button" data-act="detail">상세 · 타임라인</button>' +
          (isActive ? '<button class="btn btn-sm btn-danger" type="button" data-act="cancel">취소</button>' : '') +
          (canRetry ? '<button class="btn btn-sm btn-primary" type="button" data-act="retry">다시 접수</button>' : '') +
        '</div>' +
      '</div>';
    }).join('');
  }

  async function openDetail(pk) {
    try {
      var d = await App.api('GET', '/api/store/orders/' + pk);
      var o = d.order;
      var body =
        '<div class="row" style="margin-bottom:10px">' + App.channelBadge(o) + App.statusBadge(o.status, o.statusLabel) +
          '<span class="mono small muted">' + App.esc(o.orderId) + '</span></div>' +
        '<dl class="kv">' +
          '<dt>픽업</dt><dd>' + App.esc(o.pickup.address) + (o.pickup.detail ? ' · ' + App.esc(o.pickup.detail) : '') + '</dd>' +
          '<dt>도착지</dt><dd>' + App.esc(o.drop.address) + (o.drop.detail ? ' · ' + App.esc(o.drop.detail) : '') + '</dd>' +
          '<dt>배달료</dt><dd><strong>' + App.won(o.deliveryFee) + '</strong> · 중계 수수료 ' + App.won(o.relayFee) + '</dd>' +
          '<dt>결제 방식</dt><dd>' + App.esc(o.paymentLabel) + '</dd>' +
          '<dt>담당 협력사</dt><dd>' + (o.agency ? App.esc(o.agency.name) : (o.offeredAgency ? App.esc(o.offeredAgency.name) + ' (배차요청 중)' : '배정 대기')) + '</dd>' +
          '<dt>예상 픽업</dt><dd>' + (o.expectedPickupAt ? App.fmtDateTime(o.expectedPickupAt) : '-') + '</dd>' +
          '<dt>거리</dt><dd>' + (o.distanceKm || 0) + ' km · ' + App.esc(o.district) + '</dd>' +
          (o.memo ? '<dt>메모</dt><dd>' + App.esc(o.memo) + '</dd>' : '') +
          (o.cancelReason ? '<dt>취소 사유</dt><dd>' + App.esc(o.cancelReason) + '</dd>' : '') +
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

  async function cancelOrder(pk, orderId) {
    var ok = await App.confirm('주문 ' + orderId + ' 을(를) 취소할까요?\n배차요청·배차완료 단계까지 취소할 수 있습니다.', { title: '주문 취소', okLabel: '취소하기', danger: true });
    if (!ok) return;
    try {
      await App.api('POST', '/api/store/orders/' + pk + '/cancel', { reason: '상점 요청 취소' });
      App.toast('주문이 취소되었습니다.', 'success');
      loadOrders();
    } catch (e) { App.toast(e.message, 'error'); }
  }

  async function retryOrder(pk, orderId) {
    try {
      var d = await App.api('POST', '/api/store/orders/' + pk + '/retry', {});
      App.toast('주문 ' + orderId + ' 을(를) 다시 접수했습니다 → ' + d.order.orderId, 'success');
      App.activateTab($('storeTabs'), 'orders');
      loadOrders();
    } catch (e) { App.toast(e.message, 'error'); }
  }

  function bind() {
    App.bindLogin('storeLoginForm', 'store', enterApp);
    $('storeLogout').addEventListener('click', App.logout);

    App.initTabs($('storeTabs'), function (name) {
      if (name === 'orders') loadOrders();
      if (name === 'api') loadKeys();
    });

    App.on($('storeOrderList'), 'click', '[data-act]', function (ev, el) {
      var card = el.closest('.order-card');
      var id = Number(card.getAttribute('data-id'));
      var o = S.orders.filter(function (x) { return x.id === id; })[0];
      if (!o) return;
      var act = el.getAttribute('data-act');
      if (act === 'detail') openDetail(id);
      if (act === 'cancel') cancelOrder(id, o.orderId);
      if (act === 'retry') retryOrder(id, o.orderId);
    });

    App.on($('storeStatusFilter'), 'click', '[data-filter]', function (ev, el) {
      S.filter = el.getAttribute('data-filter');
      App.qsa('[data-filter]', $('storeStatusFilter')).forEach(function (b) { b.classList.toggle('on', b === el); });
      renderOrders();
    });

    $('storeRefreshBtn').addEventListener('click', function () { loadOrders(); });

    /* 거리 입력 → 예상 배달료 자동 계산 */
    var distEl = $('ofDistance');
    var feeEl = $('ofFee');
    var timer = null;
    distEl.addEventListener('input', function () {
      clearTimeout(timer);
      var v = distEl.value;
      if (v === '' || isNaN(Number(v))) { $('ofFeeHint').textContent = '거리를 입력하면 예상 배달료가 자동 계산됩니다.'; return; }
      timer = setTimeout(async function () {
        try {
          var d = await App.api('GET', '/api/public/fee-estimate?distanceKm=' + encodeURIComponent(v));
          feeEl.value = d.estimatedFee;
          $('ofFeeHint').textContent = d.distanceKm + ' km 예상 배달료 ' + App.won(d.estimatedFee) + ' (수정 가능)';
        } catch (e) { /* ignore */ }
      }, 250);
    });

    $('orderForm').addEventListener('submit', async function (ev) {
      ev.preventDefault();
      var btn = $('orderSubmitBtn');
      var errEl = $('orderFormError');
      errEl.textContent = '';
      var fd = new FormData(ev.target);
      var payload = {
        channel: fd.get('channel'),
        paymentMethod: fd.get('paymentMethod'),
        pickupAddress: (fd.get('pickupAddress') || '').trim(),
        pickupDetail: (fd.get('pickupDetail') || '').trim(),
        pickupContact: (fd.get('pickupContact') || '').trim(),
        dropAddress: (fd.get('dropAddress') || '').trim(),
        dropDetail: (fd.get('dropDetail') || '').trim(),
        dropContact: (fd.get('dropContact') || '').trim(),
        memo: (fd.get('memo') || '').trim()
      };
      if (fd.get('distanceKm')) payload.distanceKm = Number(fd.get('distanceKm'));
      if (fd.get('fee')) payload.fee = Number(fd.get('fee'));
      btn.disabled = true;
      try {
        var d = await App.api('POST', '/api/store/orders', payload);
        var o = d.order;
        var agencyName = o.offeredAgency ? o.offeredAgency.name : (o.agency ? o.agency.name : '협력사');
        App.toast('접수 완료 · ' + o.orderId + ' → ' + agencyName + '에 배차 요청', 'success');
        ev.target.reset();
        $('ofFeeHint').textContent = '거리를 입력하면 예상 배달료가 자동 계산됩니다.';
        App.activateTab($('storeTabs'), 'orders');
        loadOrders();
        openDetail(o.id);
      } catch (e) {
        errEl.textContent = e.message;
      } finally { btn.disabled = false; }
    });
  }

  async function loadKeys() {
    try {
      var d = await App.api('GET', '/api/store/api-keys');
      var tbody = $('storeKeyTable').querySelector('tbody');
      if (!d.apiKeys || !d.apiKeys.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="table-empty">아직 발급된 API 키가 없습니다. 관리자 센터 → 상점 관리에서 발급하세요.</td></tr>';
        return;
      }
      tbody.innerHTML = d.apiKeys.map(function (k) {
        return '<tr><td>' + App.esc(k.label) + '</td><td class="mono small">' + App.esc(k.keyPrefix) + '</td>' +
          '<td>' + (k.active ? '<span class="badge b-ok">활성</span>' : '<span class="badge b-off">폐기됨</span>') + '</td>' +
          '<td class="small">' + App.fmtDateTime(k.createdAt) + '</td>' +
          '<td class="small">' + (k.lastUsedAt ? App.fmtDateTime(k.lastUsedAt) : '—') + '</td></tr>';
      }).join('');
    } catch (e) { /* ignore */ }
  }

  document.addEventListener('DOMContentLoaded', function () {
    bind();
    init();
  });
})();
