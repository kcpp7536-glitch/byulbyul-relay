/* 관리자 센터 */
(function () {
  'use strict';
  var S = {
    user: null, stores: [], agencies: [], orders: [], summary: null,
    platforms: [], routes: [], settings: null,
    timer: null, loading: false, lastUpdated: null
  };
  var CHANNELS = [
    ['baemin', '배민'], ['coupangeats', '쿠팡이츠'], ['yogiyo', '요기요'],
    ['ddangyo', '땡겨요'], ['phone', '전화'], ['direct', '자체']
  ];
  var DISTRICTS = ['서대문구', '마포구', '용산구', '중구'];
  var POLICIES = [['priority', '매핑 우선순위'], ['min_fee', '최소 배달료 우선'], ['district_first', '권역 일치 우선']];
  var ADAPTERS = [['internal', '자체 라이더(내부)'], ['gorela', '고릴라(Gorela) 규격'], ['webhook', '표준 Webhook']];

  function $(id) { return document.getElementById(id); }
  function esc(v) { return App.esc(v); }
  function options(list, selected) {
    return list.map(function (x) {
      var val = Array.isArray(x) ? x[0] : x;
      var lbl = Array.isArray(x) ? x[1] : x;
      return '<option value="' + esc(val) + '"' + (String(val) === String(selected) ? ' selected' : '') + '>' + esc(lbl) + '</option>';
    }).join('');
  }
  function selVal(id) { var el = $(id); return el ? el.value : ''; }

  async function init() {
    try {
      var me = await App.api('GET', '/api/auth/me');
      if (me.csrf) App.csrf = me.csrf;  // 다른 역할 세션이 남아 있어도 로그인 CSRF 통과
      if (me.user && me.user.role === 'admin') {
        App.csrf = me.csrf; App.user = me.user;
        enterApp(me.user);
      } else {
        $('adminLogin').hidden = false;
      }
    } catch (e) {
      $('adminLogin').hidden = false;
    }
  }

  function enterApp(user) {
    $('adminLogin').hidden = true;
    $('adminApp').hidden = false;
    $('adminUserChip').textContent = user.displayName || user.username;
    loadStores();
    loadAgencies();
    loadOrders();
    loadSummary();
    if (S.timer) clearInterval(S.timer);
    S.timer = setInterval(function () {
      if (document.visibilityState === 'visible' && !$('adminApp').hidden) {
        loadOrders(true);
        loadSummary(null, null, true);
      }
    }, 4000);
  }

  function stamp() {
    S.lastUpdated = new Date();
    $('adminLastUpdated').textContent = '마지막 갱신 ' + App.fmtClock(S.lastUpdated.toISOString());
  }

  /* ====================== 데이터 로더 ====================== */

  async function loadSummary(from, to, silent) {
    var qs = [];
    if (from) qs.push('from=' + encodeURIComponent(from));
    if (to) qs.push('to=' + encodeURIComponent(to));
    try {
      var d = await App.api('GET', '/api/admin/summary' + (qs.length ? '?' + qs.join('&') : ''));
      S.summary = d;
      $('akTodayOrders').textContent = App.num(d.today.orders);
      $('akInProgress').textContent = App.num(d.allTime.inProgress);
      $('akTodayDone').textContent = App.num(d.today.counts.COMPLETED || 0);
      $('akTodayRelayFee').textContent = App.won(d.today.totalRelayFee);
      $('akRelayRate').textContent = d.relayFeeRate + '%';
      renderSettlement(d);
    } catch (e) {
      if (!silent) App.toast(e.message, 'error');
    }
  }

  function renderSettlement(d) {
    var t = d.totals;
    $('sumKpis').innerHTML =
      kpi('완료 건수', App.num(t.counts.COMPLETED || 0), '취소 ' + (t.counts.CANCELED || 0) + ' · 실패 ' + (t.counts.FAILED || 0)) +
      kpi('총 배달료 (완료)', App.won(t.totalDeliveryFee), '완료 ' + (t.counts.COMPLETED || 0) + '건 기준') +
      kpi('중계 수수료 합계', App.won(t.totalRelayFee), '수수료율 ' + d.relayFeeRate + '%') +
      kpi('평균 배차 소요', (t.avgAcceptSeconds || 0) + '초', '접수 → 배차완료 · 완료율 ' + (t.completionRate || 0) + '%');
    $('sumRateHint').textContent = '기간: ' + ((d.range.from || '전체') + ' ~ ' + (d.range.to || '오늘'));

    $('sumAgencyTable').innerHTML =
      '<thead><tr><th>협력사</th><th>어댑터</th><th>연동</th><th>제안</th><th>수락</th><th>완료</th><th>거절·초과</th><th>총 배달료</th><th>중계 수수료</th><th>수락률</th></tr></thead><tbody>' +
      d.byAgency.map(function (a) {
        return '<tr><td><strong>' + esc(a.name) + '</strong> <span class="mono tiny muted">' + esc(a.code) + '</span></td>' +
          '<td class="small">' + esc(a.adapterLabel) + '</td>' +
          '<td>' + (a.connected ? '<span class="badge b-ok">연동됨</span>' : '<span class="badge b-off">테스트/미연동</span>') + '</td>' +
          '<td>' + App.num(a.offeredCount) + '</td><td>' + App.num(a.acceptedCount) + '</td><td><strong>' + App.num(a.completedCount) + '</strong></td>' +
          '<td>' + App.num(a.rejectedCount + a.timeoutCount) + '</td><td>' + App.won(a.totalDeliveryFee) + '</td>' +
          '<td>' + App.won(a.relayFee) + '</td><td>' + a.acceptRate + '%</td></tr>';
      }).join('') +
      '</tbody>';

    $('sumChannelTable').innerHTML =
      '<thead><tr><th>채널</th><th>구분</th><th>주문</th><th>완료</th><th>취소</th><th>실패</th><th>진행 중</th><th>총 배달료</th><th>중계 수수료</th></tr></thead><tbody>' +
      d.byChannel.map(function (c) {
        return '<tr><td><span class="badge ch-' + esc(c.channel) + '">' + esc(c.label) + '</span></td>' +
          '<td>' + (c.isPlatform ? '<span class="badge b-ok">플랫폼 연동</span>' : '<span class="badge b-off">직접/기타</span>') + '</td>' +
          '<td>' + App.num(c.orders) + '</td><td>' + App.num(c.completedCount) + '</td><td>' + App.num(c.canceledCount) + '</td>' +
          '<td>' + App.num(c.failedCount) + '</td><td>' + App.num(c.inProgress) + '</td>' +
          '<td>' + App.won(c.totalDeliveryFee) + '</td><td>' + App.won(c.relayFee) + '</td></tr>';
      }).join('') +
      '</tbody>';

    $('sumStoreTable').innerHTML =
      '<thead><tr><th>상점</th><th>권역</th><th>주문</th><th>완료</th><th>취소</th><th>실패</th><th>진행 중</th><th>총 배달료</th><th>중계 수수료</th></tr></thead><tbody>' +
      d.byStore.map(function (s) {
        return '<tr><td><strong>' + esc(s.name) + '</strong> <span class="mono tiny muted">' + esc(s.code) + '</span></td>' +
          '<td>' + esc(s.district) + '</td><td>' + App.num(s.orders) + '</td><td>' + App.num(s.completedCount) + '</td>' +
          '<td>' + App.num(s.canceledCount) + '</td><td>' + App.num(s.failedCount) + '</td><td>' + App.num(s.inProgress) + '</td>' +
          '<td>' + App.won(s.totalDeliveryFee) + '</td><td>' + App.won(s.relayFee) + '</td></tr>';
      }).join('') +
      '</tbody>';
  }

  function kpi(k, v, s) {
    return '<div class="kpi"><div class="k">' + esc(k) + '</div><div class="v">' + esc(v) + '</div><div class="s">' + esc(s) + '</div></div>';
  }

  async function loadOrders(silent) {
    if (S.loading) return;
    S.loading = true;
    try {
      var qs = [];
      if (selVal('advStatus')) qs.push('status=' + selVal('advStatus'));
      if (selVal('advChannel')) qs.push('channel=' + selVal('advChannel'));
      if (selVal('advStore')) qs.push('storeId=' + selVal('advStore'));
      if (selVal('advAgency')) qs.push('agencyId=' + selVal('advAgency'));
      if (selVal('advQ').trim()) qs.push('q=' + encodeURIComponent(selVal('advQ').trim()));
      var d = await App.api('GET', '/api/admin/orders' + (qs.length ? '?' + qs.join('&') : ''));
      S.orders = d.orders || [];
      $('advCount').textContent = S.orders.length + '건';
      renderBoard();
      stamp();
    } catch (e) {
      if (!silent) App.toast(e.message, 'error');
    } finally { S.loading = false; }
  }

  function renderBoard() {
    var box = $('adminOrderBoard');
    if (!S.orders.length) {
      box.innerHTML = '<div class="card table-empty">표시할 중계 주문이 없습니다. 상점 포털에서 주문을 접수하거나 배달플랫폼 연동 탭에서 <strong>테스트 주문 수신</strong>을 실행해 보세요.</div>';
      return;
    }
    box.innerHTML = '<div class="table-wrap"><table class="table table-keep">' +
      '<thead><tr><th>주문번호</th><th>채널</th><th>상점</th><th>경로 (픽업 → 도착)</th><th>배달료</th><th>상태</th><th>협력사</th><th>시도</th><th>접수</th><th>관리</th></tr></thead><tbody>' +
      S.orders.map(function (o) {
        var ag = o.agency ? o.agency.name : (o.offeredAgency ? o.offeredAgency.name + ' (요청중)' : '—');
        return '<tr data-id="' + o.id + '">' +
          '<td><span class="mono small" style="font-weight:750">' + esc(o.orderId) + '</span>' +
            (o.orderAgencyOrderId ? '<div class="tiny muted mono">' + esc(o.orderAgencyOrderId) + '</div>' : '') + '</td>' +
          '<td>' + App.channelBadge(o) + '</td>' +
          '<td class="small">' + esc(o.store ? o.store.name : '') + '</td>' +
          '<td class="route"><div><span>픽업</span> ' + esc(o.pickup.address) + '</div><div><span>도착</span> ' + esc(o.drop.address) + '</div></td>' +
          '<td><strong>' + App.won(o.deliveryFee) + '</strong></td>' +
          '<td>' + App.statusBadge(o.status, o.statusLabel) + '</td>' +
          '<td class="small">' + esc(ag) + '</td>' +
          '<td>' + o.attemptCount + '</td>' +
          '<td class="small">' + App.fmtTime(o.createdAt) + '</td>' +
          '<td><button class="btn btn-sm" type="button" data-act="detail">상세</button></td>' +
        '</tr>';
      }).join('') + '</tbody></table></div>';
  }

  async function loadStores() {
    try {
      var d = await App.api('GET', '/api/admin/stores');
      S.stores = d.stores || [];
      renderStores();
      var adv = $('advStore');
      var cur = adv.value;
      adv.innerHTML = '<option value="">전체 상점</option>' + S.stores.map(function (s) {
        return '<option value="' + s.id + '">' + esc(s.name) + ' (' + esc(s.code) + ')</option>';
      }).join('');
      adv.value = cur;
      var rs = $('routeStoreSelect');
      var cur2 = rs.value;
      rs.innerHTML = S.stores.map(function (s) {
        return '<option value="' + s.id + '">' + esc(s.name) + ' (' + esc(s.code) + ')</option>';
      }).join('');
      if (cur2) rs.value = cur2;
    } catch (e) { App.toast(e.message, 'error'); }
  }

  function renderStores() {
    var box = $('adminStoreList');
    if (!S.stores.length) { box.innerHTML = '<div class="card table-empty">등록된 상점이 없습니다.</div>'; return; }
    box.innerHTML = '<div class="table-wrap"><table class="table table-keep">' +
      '<thead><tr><th>코드</th><th>상점명</th><th>사업자번호</th><th>권역</th><th>기본 채널</th><th>라우팅 정책</th><th>상태</th><th>API 키</th><th>주문</th><th>관리</th></tr></thead><tbody>' +
      S.stores.map(function (s) {
        var activeKey = (s.apiKeys || []).filter(function (k) { return k.active; })[0];
        return '<tr data-sid="' + s.id + '">' +
          '<td class="mono small">' + esc(s.code) + '</td>' +
          '<td><strong>' + esc(s.name) + '</strong>' + (s.isDemo ? ' <span class="badge b-off">데모</span>' : '') +
            '<div class="tiny muted">' + esc(s.ownerName || '') + ' ' + esc(s.phone || '') + '</div></td>' +
          '<td class="small mono">' + esc(s.businessNumber || '—') + '</td>' +
          '<td>' + esc(s.district || '—') + '</td>' +
          '<td>' + esc(s.channelLabel) + '</td>' +
          '<td class="small">' + esc(s.routePolicyLabel) + ' <span class="muted">(' + s.routeRuleCount + '규칙)</span></td>' +
          '<td>' + (s.active ? '<span class="badge b-ok">활성</span>' : '<span class="badge b-off">일시정지</span>') + '</td>' +
          '<td>' + (activeKey ? '<span class="badge b-ok">발급됨</span> <span class="mono tiny muted">' + esc(activeKey.keyPrefix) + '</span>' : '<span class="badge b-off">미발급</span>') + '</td>' +
          '<td>' + App.num(s.orderCount) + '</td>' +
          '<td class="actions">' +
            '<button class="btn btn-sm" type="button" data-act="edit-store">수정</button>' +
            '<button class="btn btn-sm" type="button" data-act="rotate-key">API 키 ' + (activeKey ? '재발급' : '발급') + '</button>' +
            '<button class="btn btn-sm" type="button" data-act="toggle-store">' + (s.active ? '일시정지' : '재개') + '</button>' +
          '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  async function loadAgencies() {
    try {
      var d = await App.api('GET', '/api/admin/agencies');
      S.agencies = d.agencies || [];
      renderAgencies();
      var adv = $('advAgency');
      var cur = adv.value;
      adv.innerHTML = '<option value="">전체 협력사</option>' + S.agencies.map(function (a) {
        return '<option value="' + a.id + '">' + esc(a.name) + ' (' + esc(a.code) + ')</option>';
      }).join('');
      adv.value = cur;
    } catch (e) { App.toast(e.message, 'error'); }
  }

  function renderAgencies() {
    var box = $('adminAgencyList');
    if (!S.agencies.length) { box.innerHTML = '<div class="card table-empty">등록된 협력사가 없습니다.</div>'; return; }
    box.innerHTML = '<div class="table-wrap"><table class="table table-keep">' +
      '<thead><tr><th>코드</th><th>협력사명</th><th>어댑터</th><th>권역</th><th>최소 배달료</th><th>연동 상태</th><th>웹훅 URL</th><th>활성</th><th>API 키</th><th>관리</th></tr></thead><tbody>' +
      S.agencies.map(function (a) {
        var activeKey = (a.apiKeys || []).filter(function (k) { return k.active; })[0];
        return '<tr data-aid="' + a.id + '">' +
          '<td class="mono small">' + esc(a.code) + '</td>' +
          '<td><strong>' + esc(a.name) + '</strong><div class="tiny muted">' + esc(a.note || '') + '</div></td>' +
          '<td class="small">' + esc(a.adapterLabel) + '</td>' +
          '<td class="small">' + esc(a.district) + '</td>' +
          '<td>' + App.won(a.minFee) + '</td>' +
          '<td>' + (a.connected ? '<span class="badge b-ok">연동됨</span>' : '<span class="badge b-off">테스트/미연동</span>') + '</td>' +
          '<td class="small">' + (a.webhookUrl ? '<span class="badge b-ok">등록됨</span>' : '<span class="badge b-off">미설정</span>') + '</td>' +
          '<td>' + (a.active ? '<span class="badge b-ok">활성</span>' : '<span class="badge b-off">중지</span>') + '</td>' +
          '<td>' + (activeKey ? '<span class="mono tiny muted">' + esc(activeKey.keyPrefix) + '</span>' : '—') + '</td>' +
          '<td class="actions">' +
            '<button class="btn btn-sm" type="button" data-act="edit-agency">수정</button>' +
            '<button class="btn btn-sm" type="button" data-act="rotate-agency-key">API 키 발급</button>' +
          '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  async function loadRoutes() {
    var sid = selVal('routeStoreSelect');
    if (!sid && S.stores.length) { sid = String(S.stores[0].id); $('routeStoreSelect').value = sid; }
    var store = S.stores.filter(function (s) { return String(s.id) === String(sid); })[0];
    $('routePolicyHint').textContent = store ? ('기본 정책: ' + store.routePolicyLabel + ' · 규칙 미일치 시 자동 후보로 라우팅') : '';
    try {
      var d = await App.api('GET', '/api/admin/routes?storeId=' + encodeURIComponent(sid));
      S.routes = d.routes || [];
      renderRoutes();
    } catch (e) { App.toast(e.message, 'error'); }
  }

  function renderRoutes() {
    var box = $('adminRouteList');
    if (!S.routes.length) {
      box.innerHTML = '<div class="card table-empty">이 상점에 등록된 라우팅 규칙이 없습니다. <strong>＋ 라우팅 규칙 추가</strong>로 주·예비 협력사를 매핑하세요.</div>';
      return;
    }
    box.innerHTML = '<div class="table-wrap"><table class="table table-keep">' +
      '<thead><tr><th>우선순위</th><th>협력사</th><th>어댑터</th><th>연동</th><th>권역 필터</th><th>최소 배달료</th><th>활성</th><th>관리</th></tr></thead><tbody>' +
      S.routes.map(function (r) {
        return '<tr data-rid="' + r.id + '">' +
          '<td><strong>' + r.priority + '순위</strong></td>' +
          '<td><strong>' + esc(r.agencyName) + '</strong> <span class="mono tiny muted">' + esc(r.agencyCode) + '</span></td>' +
          '<td class="small">' + esc(r.adapterType) + '</td>' +
          '<td>' + (r.connected ? '<span class="badge b-ok">연동됨</span>' : '<span class="badge b-off">테스트/미연동</span>') + '</td>' +
          '<td>' + (r.district ? esc(r.district) : '<span class="muted">전 권역</span>') + '</td>' +
          '<td>' + (r.minFee ? App.won(r.minFee) + ' 이상' : '<span class="muted">제한 없음</span>') + '</td>' +
          '<td>' + (r.active ? '<span class="badge b-ok">사용</span>' : '<span class="badge b-off">미사용</span>') + '</td>' +
          '<td class="actions">' +
            '<button class="btn btn-sm" type="button" data-act="route-edit">수정</button>' +
            '<button class="btn btn-sm btn-danger" type="button" data-act="route-del">삭제</button>' +
          '</td></tr>';
      }).join('') + '</tbody></table></div>';
  }

  async function loadPlatforms() {
    try {
      var d = await App.api('GET', '/api/admin/platforms');
      S.platforms = d.platforms || [];
      renderPlatforms(d.stores || []);
    } catch (e) { App.toast(e.message, 'error'); }
  }

  function renderPlatforms(stores) {
    var box = $('adminPlatformCards');
    if (!S.platforms.length) { box.innerHTML = '<div class="card table-empty">플랫폼 정보를 불러올 수 없습니다.</div>'; return; }
    box.innerHTML = S.platforms.map(function (p) {
      var rows = (p.integrations || []).map(function (it) {
        return '<tr data-iid="' + it.id + '">' +
          '<td><strong>' + esc(it.storeName) + '</strong> <span class="mono tiny muted">' + esc(it.storeCode) + '</span></td>' +
          '<td class="mono small">' + esc(it.merchantExtId) + '</td>' +
          '<td>' + (it.connected ? '<span class="badge b-ok">연동됨</span> <span class="tiny muted">' + esc(it.officialKeyMask) + '</span>' : '<span class="badge b-off">테스트/미연동 (공식 제휴 API 키 필요)</span>') + '</td>' +
          '<td class="small">' + (it.secretConfigured ? '<span class="mono tiny">' + esc(it.secretMask) + '</span>' : '<span class="muted">미발급</span>') + '</td>' +
          '<td>' + (it.enabled ? '<span class="badge b-ok">사용</span>' : '<span class="badge b-off">중지</span>') + '</td>' +
          '<td class="small">' + (it.lastOrderAt ? App.fmtTime(it.lastOrderAt) : '—') + '</td>' +
          '<td class="actions">' +
            '<button class="btn btn-sm btn-primary" type="button" data-pa="test" data-id="' + it.id + '" data-platform="' + esc(p.code) + '">테스트 주문 수신</button>' +
            '<button class="btn btn-sm" type="button" data-pa="rotate" data-id="' + it.id + '" data-platform="' + esc(p.code) + '">시크릿 재발급</button>' +
            '<button class="btn btn-sm" type="button" data-pa="official" data-id="' + it.id + '" data-platform="' + esc(p.code) + '">' + (it.hasOfficialKey ? '공식 키 변경' : '공식 API 키 등록') + '</button>' +
            '<button class="btn btn-sm" type="button" data-pa="toggle" data-id="' + it.id + '" data-platform="' + esc(p.code) + '">' + (it.enabled ? '중지' : '사용') + '</button>' +
            '<button class="btn btn-sm btn-danger" type="button" data-pa="delete" data-id="' + it.id + '" data-platform="' + esc(p.code) + '">삭제</button>' +
          '</td></tr>';
      }).join('');
      var cfgNote = p.partner;
      return '<div class="card" data-platform-card="' + esc(p.code) + '">' +
        '<div class="card-head">' +
          '<div class="row"><h3>' + esc(p.short) + ' <span class="small muted" style="font-weight:600">' + esc(p.label) + '</span></h3>' +
            '<span class="badge ch-' + esc(p.code) + '">' + esc(p.short) + '</span>' +
            '<span class="badge ' + (p.connectedCount ? 'b-ok' : 'b-off') + '">' + esc(p.statusLabel) + '</span></div>' +
          '<div class="row">' +
            '<code class="inline small">POST ' + esc(p.webhookPath) + '</code>' +
            '<button class="btn btn-sm" type="button" data-pa="copy-url" data-path="' + esc(p.webhookPath) + '">웹훅 URL 복사</button>' +
            '<button class="btn btn-sm btn-primary" type="button" data-pa="add-mapping" data-platform="' + esc(p.code) + '">＋ 상점 매핑 추가</button>' +
          '</div>' +
        '</div>' +
        '<div class="card-body">' +
          '<p class="small muted" style="margin-bottom:10px">공식 연동 대상: <strong>' + esc(cfgNote) + '</strong> · 인증: <code class="inline">X-Platform-Signature: sha256=HMAC-SHA256(본문, 시크릿)</code> 또는 <code class="inline">X-API-Key: &lt;시크릿&gt;</code></p>' +
          (p.integrations && p.integrations.length
            ? '<div class="table-wrap"><table class="table">' +
              '<thead><tr><th>상점 (주문채널 매핑)</th><th>플랫폼 매장 ID</th><th>연동 상태</th><th>웹훅 시크릿</th><th>사용</th><th>마지막 주문</th><th>관리</th></tr></thead><tbody>' + rows + '</tbody></table></div>'
            : '<div class="table-empty">매핑된 상점이 없습니다. <strong>＋ 상점 매핑 추가</strong>를 눌러 상점과 플랫폼 매장 ID를 연결하세요.</div>') +
        '</div>' +
      '</div>';
    }).join('');
    S.platformStores = stores;
  }

  async function loadWebhooks() {
    try {
      var d = await App.api('GET', '/api/admin/webhooks?limit=100');
      var box = $('adminWebhookList');
      if (!d.deliveries || !d.deliveries.length) {
        box.innerHTML = '<div class="card table-empty">아직 웹훅 전달 기록이 없습니다.</div>';
        return;
      }
      box.innerHTML = '<div class="table-wrap"><table class="table table-keep">' +
        '<thead><tr><th>시각</th><th>이벤트</th><th>주문</th><th>협력사</th><th>대상 URL</th><th>상태</th><th>HTTP</th><th>시도</th><th>메시지</th><th>관리</th></tr></thead><tbody>' +
        d.deliveries.map(function (w) {
          return '<tr data-wid="' + w.id + '">' +
            '<td class="small">' + App.fmtTime(w.createdAt) + '</td>' +
            '<td><span class="chip">' + esc(w.event) + '</span></td>' +
            '<td class="mono small">' + esc(w.orderNo || '—') + '</td>' +
            '<td class="small">' + esc(w.agencyName || '—') + '</td>' +
            '<td class="small">' + (w.targetUrl ? esc(w.targetUrl) : '<span class="muted">미설정</span>') + '</td>' +
            '<td><span class="badge b-' + esc(w.status) + '">' + ({ delivered: '전달됨', failed: '실패', skipped: '미연동(건너뜀)', pending: '대기' }[w.status] || w.status) + '</span>' +
              (w.hasSignature ? ' <span class="badge b-ok">서명</span>' : '') + '</td>' +
            '<td>' + (w.httpStatus || '—') + '</td>' +
            '<td>' + w.attempt + '</td>' +
            '<td class="small">' + esc(w.error || '') + '</td>' +
            '<td><button class="btn btn-sm" type="button" data-act="webhook-retry">재시도</button></td>' +
          '</tr>';
        }).join('') + '</tbody></table></div>';
    } catch (e) { App.toast(e.message, 'error'); }
  }

  async function loadSettings() {
    try {
      var d = await App.api('GET', '/api/admin/settings');
      S.settings = d.settings;
      var s = d.settings;
      $('stRelayRate').value = s.relayFeeRate;
      $('stTimeout').value = s.fallbackTimeoutSeconds;
      $('stBaseFee').value = s.baseFee;
      $('stBaseKm').value = s.baseDistanceKm;
      $('stPer100m').value = s.per100mFee;
      $('stPickupMin').value = s.expectedPickupMinutes;
      $('stCoverage').value = (s.coverageDistricts || []).join(',');
    } catch (e) { App.toast(e.message, 'error'); }
  }

  /* ====================== 모달 / 액션 ====================== */

  async function afterChange(pk) {
    await Promise.all([loadOrders(true), loadSummary(null, null, true)]);
    if (pk) await openOrderDetail(pk);
  }

  async function openOrderDetail(pk) {
    try {
      var d = await App.api('GET', '/api/admin/orders/' + pk);
      var o = d.order;
      var agencyList = S.agencies.map(function (a) {
        return '<option value="' + a.id + '">' + esc(a.name) + ' (' + esc(a.code) + ' · ' + (a.connected ? '연동됨' : '테스트/미연동') + ')</option>';
      }).join('');
      var simAgency = o.offeredAgency || o.agency;
      var simCode = simAgency ? simAgency.code : '';
      var simEvents = ['DISPATCHED', 'PICKED_UP', 'COMPLETED', 'REJECTED', 'CANCELED'];
      var body =
        '<div class="row" style="margin-bottom:10px">' + App.channelBadge(o) + App.statusBadge(o.status, o.statusLabel) +
          '<span class="mono small muted">' + esc(o.orderId) + '</span>' +
          (o.orderAgencyOrderId ? '<span class="chip">외부ID ' + esc(o.orderAgencyOrderId) + '</span>' : '') + '</div>' +
        '<div class="grid grid-2">' +
          '<dl class="kv">' +
            '<dt>상점</dt><dd>' + esc(o.store ? o.store.name : '') + ' (' + esc(o.store ? o.store.code : '') + ')</dd>' +
            '<dt>픽업</dt><dd>' + esc(o.pickup.address) + (o.pickup.detail ? ' · ' + esc(o.pickup.detail) : '') + (o.pickup.contact ? ' / ' + esc(o.pickup.contact) : '') + '</dd>' +
            '<dt>도착지</dt><dd>' + esc(o.drop.address) + (o.drop.detail ? ' · ' + esc(o.drop.detail) : '') + (o.drop.contact ? ' / ' + esc(o.drop.contact) : '') + '</dd>' +
            '<dt>배달료</dt><dd><strong>' + App.won(o.deliveryFee) + '</strong> · 중계 수수료 ' + App.won(o.relayFee) + '</dd>' +
            '<dt>상품 금액</dt><dd>' + App.won(o.itemsAmount) + (o.itemsSummary ? ' <span class="muted small">(' + esc(o.itemsSummary) + ')</span>' : '') + '</dd>' +
            '<dt>결제 방식</dt><dd>' + esc(o.paymentLabel) + '</dd>' +
            '<dt>거리 · 권역</dt><dd>' + (o.distanceKm || 0) + ' km · ' + esc(o.district) + '</dd>' +
            (o.memo ? '<dt>메모</dt><dd>' + esc(o.memo) + '</dd>' : '') +
            (o.cancelReason ? '<dt>취소 사유</dt><dd>' + esc(o.cancelReason) + '</dd>' : '') +
          '</dl>' +
          '<dl class="kv">' +
            '<dt>접수</dt><dd>' + App.fmtDateTime(o.createdAt) + '</dd>' +
            '<dt>배차요청</dt><dd>' + (o.offeredAt ? App.fmtDateTime(o.offeredAt) + ' → ' + esc(o.offeredAgency ? o.offeredAgency.name : '') : '—') + '</dd>' +
            '<dt>배차완료</dt><dd>' + (o.acceptedAt ? App.fmtDateTime(o.acceptedAt) + ' → ' + esc(o.agency ? o.agency.name : '') : '—') + '</dd>' +
            '<dt>픽업</dt><dd>' + (o.pickedUpAt ? App.fmtDateTime(o.pickedUpAt) : '—') + '</dd>' +
            '<dt>완료</dt><dd>' + (o.completedAt ? App.fmtDateTime(o.completedAt) : '—') + '</dd>' +
            '<dt>시도 횟수</dt><dd>' + o.attemptCount + '회</dd>' +
            '<dt>출처</dt><dd>' + esc(o.source) + '</dd>' +
          '</dl>' +
        '</div>' +
        '<hr class="divider">' +
        '<div class="grid grid-2">' +
          '<div>' +
            '<h4 style="font-size:13.5px;font-weight:750;margin-bottom:8px">배차 시도 이력</h4>' +
            (o.attempts.length
              ? '<div class="table-wrap"><table class="table"><thead><tr><th>#</th><th>협력사</th><th>상태</th><th>요청</th></tr></thead><tbody>' +
                o.attempts.map(function (a) {
                  return '<tr><td>' + a.attemptNo + '</td><td>' + esc(a.agencyName) + '</td>' +
                    '<td><span class="badge ' + (a.status === 'ACCEPTED' ? 'b-ok' : (a.status === 'OFFERED' ? 'b-OFFERED' : 'b-off')) + '">' + esc(a.status) + '</span></td>' +
                    '<td class="small">' + App.fmtTime(a.offeredAt) + '</td></tr>';
                }).join('') + '</tbody></table></div>'
              : '<div class="small muted">시도 이력 없음</div>') +
            '<h4 style="font-size:13.5px;font-weight:750;margin:14px 0 8px">진행 타임라인</h4>' +
            '<ul class="timeline">' + (o.timeline || []).map(function (t) {
              return '<li class="ev-' + esc(t.status) + '"><div class="tl-head"><span>' + esc(t.statusLabel) + '</span>' +
                '<span class="tl-time">' + App.fmtTime(t.createdAt) + ' · ' + esc(t.source) + '</span></div>' +
                '<div class="tl-msg">' + esc(t.message) + '</div></li>';
            }).join('') + '</ul>' +
          '</div>' +
          '<div>' +
            '<h4 style="font-size:13.5px;font-weight:750;margin-bottom:8px">수동 재라우팅</h4>' +
            '<div class="field"><select class="input" id="mdRerouteAgency">' + agencyList + '</select></div>' +
            '<div class="row" style="margin-bottom:8px">' +
              (o.status !== 'COMPLETED' && o.status !== 'CANCELED' && o.status !== 'FAILED'
                ? '<button class="btn btn-primary btn-sm" type="button" id="mdRerouteBtn">선택 협력사로 재라우팅</button>' +
                  '<button class="btn btn-sm" type="button" id="mdNextBtn">다음 협력사로</button>' +
                  '<button class="btn btn-danger btn-sm" type="button" id="mdCancelBtn">주문 취소</button>'
                : '<span class="small muted">종료된 주문은 재라우팅할 수 없습니다.</span>') +
            '</div>' +
            (simCode
              ? '<h4 style="font-size:13.5px;font-weight:750;margin:14px 0 6px">샌드박스 시뮬레이터 <span class="small muted">(' + esc(simAgency.name) + ' · ' + esc(simCode) + ')</span></h4>' +
                '<div class="row">' + simEvents.map(function (ev) {
                  return '<button class="btn btn-sm" type="button" data-sim="' + ev + '" data-code="' + esc(simCode) + '">' + ev + '</button>';
                }).join('') + '</div>' +
                '<p class="small muted" style="margin-top:6px">버튼은 해당 협력사의 상태 콜백을 시뮬레이션합니다. 실제 외부 API 없이 전체 흐름을 검증할 때 사용하세요.</p>'
              : '<div class="notice" style="margin-top:12px">현재 배차요청/배정된 협력사가 없어 시뮬레이터를 사용할 수 없습니다.' + (o.status === 'FAILED' ? ' 다음 협력사로 재라우팅하거나 상점에서 재접수할 수 있습니다.' : '') + '</div>') +
            '<h4 style="font-size:13.5px;font-weight:750;margin:14px 0 6px">웹훅 전달 기록</h4>' +
            (o.webhooks && o.webhooks.length
              ? '<div class="small">' + o.webhooks.slice(0, 6).map(function (w) {
                  return '<div style="padding:5px 0;border-bottom:1px solid var(--border)"><span class="badge b-' + esc(w.status) + '">' + esc(w.status) + '</span> ' +
                    '<span class="chip">' + esc(w.event) + '</span> <span class="muted">' + App.fmtTime(w.createdAt) + '</span>' +
                    (w.error ? '<div class="tiny muted">' + esc(w.error) + '</div>' : '') + '</div>';
                }).join('') + '</div>'
              : '<div class="small muted">웹훅 기록 없음</div>') +
          '</div>' +
        '</div>';

      var modal = App.openModal({ title: '주문 상세 · ' + o.orderId, body: body, wide: true });
      if (!modal) return;
      var rerouteBtn = modal.querySelector('#mdRerouteBtn');
      if (rerouteBtn) {
        rerouteBtn.addEventListener('click', async function () {
          var aid = Number(modal.querySelector('#mdRerouteAgency').value);
          try {
            await App.api('POST', '/api/admin/orders/' + pk + '/reroute', { agencyId: aid, reason: '관리자 수동 재라우팅' });
            App.toast('선택한 협력사로 재라우팅했습니다.', 'success');
            afterChange(pk);
          } catch (e) { App.toast(e.message, 'error'); }
        });
        modal.querySelector('#mdNextBtn').addEventListener('click', async function () {
          try {
            await App.api('POST', '/api/admin/orders/' + pk + '/reroute', {});
            App.toast('다음 협력사로 재라우팅했습니다.', 'success');
            afterChange(pk);
          } catch (e) { App.toast(e.message, 'error'); }
        });
        modal.querySelector('#mdCancelBtn').addEventListener('click', async function () {
          var ok = await App.confirm('주문 ' + o.orderId + ' 을(를) 취소할까요?', { title: '주문 취소', okLabel: '취소하기', danger: true });
          if (!ok) return;
          try {
            await App.api('POST', '/api/admin/orders/' + pk + '/cancel', { reason: '관리자 취소' });
            App.toast('주문이 취소되었습니다.', 'success');
            afterChange(pk);
          } catch (e) { App.toast(e.message, 'error'); }
        });
      }
      App.qsa('[data-sim]', modal).forEach(function (btn) {
        btn.addEventListener('click', async function () {
          var evName = btn.getAttribute('data-sim');
          var code = btn.getAttribute('data-code');
          try {
            var res = await App.api('POST', '/api/v1/adapters/' + code + '/simulate', { orderId: o.orderId, event: evName });
            App.toast('시뮬레이션 ' + evName + ' → ' + res.order.statusLabel, 'success');
            afterChange(pk);
          } catch (e) { App.toast(e.message, 'error'); }
        });
      });
    } catch (e) { App.toast(e.message, 'error'); }
  }

  function revealSecret(title, secret, message) {
    var body = '<div class="notice warn">' + esc(message || '이 값은 지금 한 번만 표시됩니다. 안전한 곳에 보관하세요.') + '</div>' +
      '<code class="key" id="revealValue">' + esc(secret) + '</code>' +
      '<div class="row" style="margin-top:10px"><button class="btn btn-primary btn-sm" type="button" id="revealCopy">복사</button></div>';
    var modal = App.openModal({ title: title, body: body, footer: '<button type="button" class="btn" data-modal-close>닫기</button>' });
    if (modal) modal.querySelector('#revealCopy').addEventListener('click', function () { App.copy(secret); });
  }

  function openStoreModal(store) {
    var isEdit = !!store;
    var s = store || { name: '', code: '', businessNumber: '', district: '서대문구', ownerName: '', phone: '', address: '', channel: 'direct', routePolicy: 'priority', active: true };
    var body = '<form id="storeForm" autocomplete="off"><div class="form-grid">' +
      '<div class="field"><label>상점명 *</label><input class="input" name="name" value="' + esc(s.name) + '" required></div>' +
      '<div class="field"><label>상점 코드</label><input class="input" name="code" value="' + esc(s.code) + '" placeholder="영문 소문자/숫자 (예: store4)"></div>' +
      '<div class="field"><label>사업자등록번호</label><input class="input" name="businessNumber" value="' + esc(s.businessNumber) + '" placeholder="000-00-00000"></div>' +
      '<div class="field"><label>권역</label><select class="input" name="district">' + options(DISTRICTS, s.district) + '</select></div>' +
      '<div class="field"><label>대표자</label><input class="input" name="ownerName" value="' + esc(s.ownerName) + '"></div>' +
      '<div class="field"><label>연락처</label><input class="input" name="phone" value="' + esc(s.phone) + '"></div>' +
      '<div class="field full"><label>주소</label><input class="input" name="address" value="' + esc(s.address) + '"></div>' +
      '<div class="field"><label>기본 채널</label><select class="input" name="channel">' + options(CHANNELS, s.channel) + '</select></div>' +
      '<div class="field"><label>라우팅 정책</label><select class="input" name="routePolicy">' + options(POLICIES, s.routePolicy) + '</select></div>' +
      '<div class="field full"><label class="checkbox"><input type="checkbox" name="active"' + (s.active ? ' checked' : '') + '> 활성 (해제 시 일시정지)</label></div>' +
      '</div><div class="form-error" id="storeFormError"></div></form>';
    var modal = App.openModal({
      title: isEdit ? '상점 수정 · ' + s.name : '상점 등록', body: body,
      footer: '<button type="button" class="btn" data-modal-close>취소</button><button type="button" class="btn btn-primary" id="storeSaveBtn">' + (isEdit ? '저장' : '등록') + '</button>'
    });
    if (!modal) return;
    modal.querySelector('#storeSaveBtn').addEventListener('click', async function () {
      var f = modal.querySelector('#storeForm');
      var fd = new FormData(f);
      var payload = {
        name: (fd.get('name') || '').trim(), code: (fd.get('code') || '').trim(),
        businessNumber: (fd.get('businessNumber') || '').trim(), district: fd.get('district'),
        ownerName: (fd.get('ownerName') || '').trim(), phone: (fd.get('phone') || '').trim(),
        address: (fd.get('address') || '').trim(), channel: fd.get('channel'),
        routePolicy: fd.get('routePolicy'), active: !!fd.get('active')
      };
      try {
        if (isEdit) await App.api('PATCH', '/api/admin/stores/' + store.id, payload);
        else await App.api('POST', '/api/admin/stores', payload);
        App.closeModal();
        App.toast(isEdit ? '상점 정보가 저장되었습니다.' : '상점이 등록되었습니다.', 'success');
        loadStores();
      } catch (e) { modal.querySelector('#storeFormError').textContent = e.message; }
    });
  }

  function openAgencyModal(agency) {
    var isEdit = !!agency;
    var a = agency || { name: '', code: '', adapterType: 'webhook', district: '서울 전역', minFee: 0, phone: '', apiBaseUrl: '', webhookUrl: '', note: '', active: true, hasApiKey: false };
    var body = '<form id="agencyForm" autocomplete="off"><div class="form-grid">' +
      '<div class="field"><label>협력사명 *</label><input class="input" name="name" value="' + esc(a.name) + '" required></div>' +
      '<div class="field"><label>코드</label><input class="input" name="code" value="' + esc(a.code) + '" placeholder="영문 소문자/숫자"></div>' +
      '<div class="field"><label>어댑터 유형</label><select class="input" name="adapterType">' + options(ADAPTERS, a.adapterType) + '</select></div>' +
      '<div class="field"><label>권역</label><input class="input" name="district" value="' + esc(a.district) + '" placeholder="예: 서대문구,마포구 또는 서울 전역"></div>' +
      '<div class="field"><label>최소 배달료 (원)</label><input class="input" name="minFee" type="number" min="0" value="' + esc(a.minFee) + '"></div>' +
      '<div class="field"><label>연락처</label><input class="input" name="phone" value="' + esc(a.phone) + '"></div>' +
      '<div class="field full"><label>외부 API Base URL</label><input class="input" name="apiBaseUrl" value="' + esc(a.apiBaseUrl) + '" placeholder="https://partner-api.example.com"></div>' +
      '<div class="field full"><label>외부 API Key ' + (isEdit && a.hasApiKey ? '<span class="hint">(설정됨 · 변경할 때만 입력)</span>' : '') + '</label>' +
        '<input class="input" name="apiKey" type="password" placeholder="제휴 API 키 입력 시 연동됨으로 전환">' +
        (isEdit && a.hasApiKey ? '<label class="checkbox" style="margin-top:6px"><input type="checkbox" name="clearApiKey"> 저장된 외부 API 키 삭제(연동 해제)</label>' : '') + '</div>' +
      '<div class="field full"><label>웹훅 URL (선택)</label><input class="input" name="webhookUrl" value="' + esc(a.webhookUrl) + '" placeholder="https://partner.example.com/webhook"></div>' +
      '<div class="field full"><label>메모</label><input class="input" name="note" value="' + esc(a.note) + '"></div>' +
      '<div class="field full"><label class="checkbox"><input type="checkbox" name="active"' + (a.active ? ' checked' : '') + '> 활성</label></div>' +
      '</div><div class="notice info" style="margin-top:8px">외부 API Base URL과 API 키를 모두 입력해야 <strong>연동됨</strong>으로 전환됩니다. 그 전에는 <strong>테스트/미연동</strong> 상태로 표시됩니다.</div>' +
      '<div class="form-error" id="agencyFormError"></div></form>';
    var modal = App.openModal({
      title: isEdit ? '협력사 수정 · ' + a.name : '협력사 등록', body: body, wide: true,
      footer: '<button type="button" class="btn" data-modal-close>취소</button><button type="button" class="btn btn-primary" id="agencySaveBtn">' + (isEdit ? '저장' : '등록') + '</button>'
    });
    if (!modal) return;
    modal.querySelector('#agencySaveBtn').addEventListener('click', async function () {
      var f = modal.querySelector('#agencyForm');
      var fd = new FormData(f);
      var payload = {
        name: (fd.get('name') || '').trim(), code: (fd.get('code') || '').trim(),
        adapterType: fd.get('adapterType'), district: (fd.get('district') || '').trim(),
        minFee: Number(fd.get('minFee') || 0), phone: (fd.get('phone') || '').trim(),
        apiBaseUrl: (fd.get('apiBaseUrl') || '').trim(), webhookUrl: (fd.get('webhookUrl') || '').trim(),
        note: (fd.get('note') || '').trim(), active: !!fd.get('active')
      };
      var keyVal = (fd.get('apiKey') || '').trim();
      if (keyVal) payload.apiKey = keyVal;
      else if (isEdit && fd.get('clearApiKey')) payload.apiKey = '';
      try {
        if (isEdit) await App.api('PATCH', '/api/admin/agencies/' + agency.id, payload);
        else await App.api('POST', '/api/admin/agencies', payload);
        App.closeModal();
        App.toast(isEdit ? '협력사 정보가 저장되었습니다.' : '협력사가 등록되었습니다.', 'success');
        loadAgencies();
      } catch (e) { modal.querySelector('#agencyFormError').textContent = e.message; }
    });
  }

  function openRouteModal(route) {
    var rid = selVal('routeStoreSelect');
    if (!rid) { App.toast('상점을 먼저 선택해 주세요.', 'warn'); return; }
    var isEdit = !!route;
    var r = route || { agencyId: '', priority: (S.routes.length + 1), district: '', minFee: 0, active: true };
    var agencyOptions = S.agencies.map(function (a) {
      return '<option value="' + a.id + '"' + (String(a.id) === String(r.agencyId) ? ' selected' : '') + '>' + esc(a.name) + ' (' + esc(a.code) + ' · ' + (a.connected ? '연동됨' : '테스트/미연동') + ')</option>';
    }).join('');
    var body = '<form id="routeForm"><div class="form-grid">' +
      (isEdit ? '' : '<div class="field full"><label>협력사 *</label><select class="input" name="agencyId">' + agencyOptions + '</select></div>') +
      '<div class="field"><label>우선순위 (1이 최우선)</label><input class="input" name="priority" type="number" min="1" max="99" value="' + esc(r.priority) + '"></div>' +
      '<div class="field"><label>최소 배달료 조건 (원)</label><input class="input" name="minFee" type="number" min="0" value="' + esc(r.minFee) + '"></div>' +
      '<div class="field full"><label>권역 필터 (선택)</label><input class="input" name="district" value="' + esc(r.district) + '" placeholder="예: 서대문구 · 비우면 전 권역"></div>' +
      '<div class="field full"><label class="checkbox"><input type="checkbox" name="active"' + (r.active ? ' checked' : '') + '> 사용</label></div>' +
      '</div><div class="form-error" id="routeFormError"></div></form>';
    var modal = App.openModal({
      title: isEdit ? '라우팅 규칙 수정' : '라우팅 규칙 추가', body: body,
      footer: '<button type="button" class="btn" data-modal-close>취소</button><button type="button" class="btn btn-primary" id="routeSaveBtn">' + (isEdit ? '저장' : '추가') + '</button>'
    });
    if (!modal) return;
    modal.querySelector('#routeSaveBtn').addEventListener('click', async function () {
      var fd = new FormData(modal.querySelector('#routeForm'));
      var payload = { priority: Number(fd.get('priority') || 1), district: (fd.get('district') || '').trim(), minFee: Number(fd.get('minFee') || 0), active: !!fd.get('active') };
      try {
        if (isEdit) {
          await App.api('PATCH', '/api/admin/routes/' + route.id, payload);
        } else {
          payload.storeId = Number(rid);
          payload.agencyId = Number(fd.get('agencyId'));
          await App.api('POST', '/api/admin/routes', payload);
        }
        App.closeModal();
        App.toast('라우팅 규칙이 저장되었습니다.', 'success');
        loadRoutes();
      } catch (e) { modal.querySelector('#routeFormError').textContent = e.message; }
    });
  }

  async function refreshPlatform() { await loadPlatforms(); }

  function openPlatformMappingModal(platformCode, platformLabel) {
    var stores = S.platformStores || S.stores || [];
    var body = '<form id="platMapForm"><div class="field"><label>상점 선택 *</label><select class="input" name="storeId">' +
      stores.map(function (s) { return '<option value="' + s.id + '">' + esc(s.name) + ' (' + esc(s.code) + ' · ' + esc(s.district) + ')</option>'; }).join('') +
      '</select></div>' +
      '<div class="field"><label>' + esc(platformLabel) + ' 플랫폼 매장 ID *</label><input class="input" name="merchantExtId" placeholder="예: BM-S102" required>' +
      '<span class="hint">플랫폼이 웹훅 본문에 보내는 매장 식별자(merchantId)와 매핑됩니다.</span></div>' +
      '<div class="form-error" id="platMapError"></div></form>';
    var modal = App.openModal({
      title: platformLabel + ' 상점 매핑 추가', body: body,
      footer: '<button type="button" class="btn" data-modal-close>취소</button><button type="button" class="btn btn-primary" id="platMapSaveBtn">매핑 추가</button>'
    });
    if (!modal) return;
    modal.querySelector('#platMapSaveBtn').addEventListener('click', async function () {
      var fd = new FormData(modal.querySelector('#platMapForm'));
      try {
        var res = await App.api('POST', '/api/admin/platforms/' + platformCode + '/integrations', {
          storeId: Number(fd.get('storeId')), merchantExtId: (fd.get('merchantExtId') || '').trim()
        });
        App.closeModal();
        App.toast('상점 매핑이 추가되었습니다.', 'success');
        refreshPlatform();
        revealSecret(platformLabel + ' 웹훅 시크릿', res.webhookSecret, res.message);
      } catch (e) { modal.querySelector('#platMapError').textContent = e.message; }
    });
  }

  function openOfficialKeyModal(integ) {
    var body = '<form id="offForm">' +
      (integ.hasOfficialKey ? '<div class="notice info" style="margin-bottom:10px">현재 공식 API 키가 등록되어 있습니다: <strong>' + esc(integ.officialKeyMask) + '</strong></div>' : '') +
      '<div class="field"><label>공식 제휴 API 키</label><input class="input" name="officialApiKey" type="password" placeholder="플랫폼 파트너 센터에서 발급받은 API 키">' +
      '<span class="hint">저장하면 이 매핑이 <strong>연동됨</strong>으로 전환됩니다. 실제 키는 공식 제휴 계약 후 발급됩니다.</span></div>' +
      '<div class="form-error" id="offFormError"></div></form>';
    var modal = App.openModal({
      title: integ.platformLabel + ' 공식 API 키 · ' + integ.storeName, body: body,
      footer: (integ.hasOfficialKey ? '<button type="button" class="btn btn-danger" id="offClearBtn">키 삭제(연동 해제)</button>' : '') +
        '<button type="button" class="btn" data-modal-close>취소</button><button type="button" class="btn btn-primary" id="offSaveBtn">저장</button>'
    });
    if (!modal) return;
    modal.querySelector('#offSaveBtn').addEventListener('click', async function () {
      var val = (new FormData(modal.querySelector('#offForm')).get('officialApiKey') || '').trim();
      if (!val) { modal.querySelector('#offFormError').textContent = 'API 키를 입력해 주세요.'; return; }
      try {
        await App.api('PATCH', '/api/admin/platforms/integrations/' + integ.id, { officialApiKey: val });
        App.closeModal();
        App.toast('공식 API 키가 저장되었습니다. 연동됨으로 전환됩니다.', 'success');
        refreshPlatform();
      } catch (e) { modal.querySelector('#offFormError').textContent = e.message; }
    });
    var clearBtn = modal.querySelector('#offClearBtn');
    if (clearBtn) clearBtn.addEventListener('click', async function () {
      try {
        await App.api('PATCH', '/api/admin/platforms/integrations/' + integ.id, { officialApiKey: '' });
        App.closeModal();
        App.toast('공식 API 키가 삭제되어 테스트/미연동으로 전환되었습니다.', 'success');
        refreshPlatform();
      } catch (e) { App.toast(e.message, 'error'); }
    });
  }

  function bindPlatformActions() {
    App.on($('adminPlatformCards'), 'click', '[data-pa]', async function (ev, el) {
      var act = el.getAttribute('data-pa');
      var id = Number(el.getAttribute('data-id'));
      var code = el.getAttribute('data-platform');
      var platform = (S.platforms || []).filter(function (p) { return p.code === code; })[0];
      var integ = null;
      (S.platforms || []).forEach(function (p) { (p.integrations || []).forEach(function (it) { if (it.id === id) integ = it; }); });

      if (act === 'copy-url') {
        var path = el.getAttribute('data-path');
        App.copy(location.origin + path);
        return;
      }
      if (act === 'add-mapping') {
        openPlatformMappingModal(code, platform ? platform.label : code);
        return;
      }
      if (!integ) return;
      if (act === 'test') {
        el.disabled = true;
        try {
          var res = await App.api('POST', '/api/admin/platforms/' + code + '/test-order', { integrationId: id });
          App.toast(res.platformLabel + ' 테스트 주문 수신 → ' + res.order.orderId + ' (' + res.order.statusLabel + ')', 'success');
          refreshPlatform();
          loadOrders(true);
          loadSummary(null, null, true);
          openOrderDetail(res.order.id);
        } catch (e) { App.toast(e.message, 'error'); }
        finally { el.disabled = false; }
        return;
      }
      if (act === 'rotate') {
        var ok = await App.confirm('웹훅 시크릿을 재발급할까요?\n기존 시크릿은 즉시 무효화되며 새 시크릿은 한 번만 표시됩니다.', { title: '웹훅 시크릿 재발급', okLabel: '재발급' });
        if (!ok) return;
        try {
          var r = await App.api('POST', '/api/admin/platforms/integrations/' + id + '/rotate-secret', {});
          refreshPlatform();
          revealSecret(integ.platformLabel + ' 웹훅 시크릿', r.webhookSecret, r.message);
        } catch (e) { App.toast(e.message, 'error'); }
        return;
      }
      if (act === 'official') { openOfficialKeyModal(integ); return; }
      if (act === 'toggle') {
        try {
          await App.api('PATCH', '/api/admin/platforms/integrations/' + id, { enabled: !integ.enabled });
          App.toast(integ.enabled ? '연동을 중지했습니다.' : '연동을 사용으로 전환했습니다.', 'success');
          refreshPlatform();
        } catch (e) { App.toast(e.message, 'error'); }
        return;
      }
      if (act === 'delete') {
        var ok2 = await App.confirm('상점 매핑을 삭제할까요? 이 매핑의 시크릿과 공식 키 설정도 삭제됩니다.', { title: '매핑 삭제', okLabel: '삭제', danger: true });
        if (!ok2) return;
        try {
          await App.api('DELETE', '/api/admin/platforms/integrations/' + id);
          App.toast('매핑이 삭제되었습니다.', 'success');
          refreshPlatform();
        } catch (e) { App.toast(e.message, 'error'); }
        return;
      }
    });
  }

  /* ====================== 이벤트 바인딩 ====================== */

  function bind() {
    App.bindLogin('adminLoginForm', 'admin', enterApp);
    $('adminLogout').addEventListener('click', App.logout);
    $('adminRefreshBtn').addEventListener('click', function () {
      loadStores(); loadAgencies(); loadOrders(); loadSummary();
      var active = document.querySelector('#adminTabs .tab.on');
      var name = active ? active.getAttribute('data-tab') : 'board';
      if (name === 'routes') loadRoutes();
      if (name === 'platforms') loadPlatforms();
      if (name === 'webhooks') loadWebhooks();
      if (name === 'settings') loadSettings();
      if (name === 'settlement') loadSummary();
    });

    App.initTabs($('adminTabs'), function (name) {
      if (name === 'board') loadOrders();
      if (name === 'stores') loadStores();
      if (name === 'agencies') loadAgencies();
      if (name === 'routes') { loadStores().then(loadRoutes); }
      if (name === 'platforms') loadPlatforms();
      if (name === 'settlement') loadSummary();
      if (name === 'webhooks') loadWebhooks();
      if (name === 'settings') loadSettings();
    });

    /* 관제 보드 필터/액션 */
    ['advStatus', 'advChannel', 'advStore', 'advAgency'].forEach(function (id) {
      $(id).addEventListener('change', function () { loadOrders(); });
    });
    $('advQ').addEventListener('keydown', function (ev) { if (ev.key === 'Enter') loadOrders(); });
    $('advApply').addEventListener('click', function () { loadOrders(); });
    App.on($('adminOrderBoard'), 'click', '[data-act="detail"]', function (ev, el) {
      var tr = el.closest('tr');
      openOrderDetail(Number(tr.getAttribute('data-id')));
    });

    /* 상점 관리 */
    $('addStoreBtn').addEventListener('click', function () { openStoreModal(null); });
    App.on($('adminStoreList'), 'click', '[data-act]', async function (ev, el) {
      var tr = el.closest('tr');
      var sid = Number(tr.getAttribute('data-sid'));
      var store = S.stores.filter(function (s) { return s.id === sid; })[0];
      if (!store) return;
      var act = el.getAttribute('data-act');
      if (act === 'edit-store') openStoreModal(store);
      if (act === 'rotate-key') {
        var ok = await App.confirm('상점 ' + store.name + ' 의 API 키를 재발급할까요?\n기존 활성 키는 즉시 폐기되며 새 키는 1회만 표시됩니다.', { title: '상점 API 키 재발급', okLabel: '재발급' });
        if (!ok) return;
        try {
          var r = await App.api('POST', '/api/admin/stores/' + sid + '/api-keys', {});
          loadStores();
          revealSecret(store.name + ' API 키', r.apiKey, r.message);
        } catch (e) { App.toast(e.message, 'error'); }
      }
      if (act === 'toggle-store') {
        try {
          await App.api('PATCH', '/api/admin/stores/' + sid, { active: !store.active });
          App.toast(store.active ? '상점을 일시정지했습니다.' : '상점을 재개했습니다.', 'success');
          loadStores();
        } catch (e) { App.toast(e.message, 'error'); }
      }
    });

    /* 협력사 관리 */
    $('addAgencyBtn').addEventListener('click', function () { openAgencyModal(null); });
    App.on($('adminAgencyList'), 'click', '[data-act]', async function (ev, el) {
      var tr = el.closest('tr');
      var aid = Number(tr.getAttribute('data-aid'));
      var agency = S.agencies.filter(function (a) { return a.id === aid; })[0];
      if (!agency) return;
      var act = el.getAttribute('data-act');
      if (act === 'edit-agency') openAgencyModal(agency);
      if (act === 'rotate-agency-key') {
        var ok = await App.confirm('협력사 ' + agency.name + ' 의 API 키를 발급/재발급할까요?\n기존 활성 키는 폐기되며 새 키는 1회만 표시됩니다.', { title: '협력사 API 키 발급', okLabel: '발급' });
        if (!ok) return;
        try {
          var r = await App.api('POST', '/api/admin/agencies/' + aid + '/api-keys', {});
          loadAgencies();
          revealSecret(agency.name + ' API 키', r.apiKey, r.message);
        } catch (e) { App.toast(e.message, 'error'); }
      }
    });

    /* 라우팅 규칙 */
    $('routeStoreSelect').addEventListener('change', loadRoutes);
    $('addRouteBtn').addEventListener('click', function () { openRouteModal(null); });
    App.on($('adminRouteList'), 'click', '[data-act]', async function (ev, el) {
      var tr = el.closest('tr');
      var rid = Number(tr.getAttribute('data-rid'));
      var route = S.routes.filter(function (r) { return r.id === rid; })[0];
      if (!route) return;
      var act = el.getAttribute('data-act');
      if (act === 'route-edit') openRouteModal(route);
      if (act === 'route-del') {
        var ok = await App.confirm(route.agencyName + ' (' + route.priority + '순위) 규칙을 삭제할까요?', { title: '규칙 삭제', okLabel: '삭제', danger: true });
        if (!ok) return;
        try {
          await App.api('DELETE', '/api/admin/routes/' + rid);
          App.toast('규칙이 삭제되었습니다.', 'success');
          loadRoutes();
        } catch (e) { App.toast(e.message, 'error'); }
      }
    });

    /* 플랫폼 연동 */
    bindPlatformActions();

    /* 정산 */
    $('sumLoadBtn').addEventListener('click', function () { loadSummary(selVal('sumFrom'), selVal('sumTo')); });
    $('sumResetBtn').addEventListener('click', function () { $('sumFrom').value = ''; $('sumTo').value = ''; loadSummary(); });

    /* 웹훅 로그 */
    $('webhookRefreshBtn').addEventListener('click', loadWebhooks);
    App.on($('adminWebhookList'), 'click', '[data-act="webhook-retry"]', async function (ev, el) {
      var tr = el.closest('tr');
      var wid = Number(tr.getAttribute('data-wid'));
      try {
        var r = await App.api('POST', '/api/admin/webhooks/' + wid + '/retry', {});
        App.toast('재시도 결과: ' + r.delivery.status + (r.delivery.error ? ' (' + r.delivery.error + ')' : ''), r.delivery.status === 'delivered' ? 'success' : 'warn');
        loadWebhooks();
      } catch (e) { App.toast(e.message, 'error'); }
    });

    /* 설정 */
    $('settingsForm').addEventListener('submit', async function (ev) {
      ev.preventDefault();
      var payload = {
        relayFeeRate: Number(selVal('stRelayRate')),
        fallbackTimeoutSeconds: Number(selVal('stTimeout')),
        baseFee: Number(selVal('stBaseFee')),
        baseDistanceKm: Number(selVal('stBaseKm')),
        per100mFee: Number(selVal('stPer100m')),
        expectedPickupMinutes: Number(selVal('stPickupMin')),
        coverageDistricts: selVal('stCoverage')
      };
      try {
        await App.api('PATCH', '/api/admin/settings', payload);
        App.toast('설정이 저장되었습니다.', 'success');
        loadSettings();
        loadSummary(null, null, true);
      } catch (e) { App.toast(e.message, 'error'); }
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    bind();
    init();
  });
})();
