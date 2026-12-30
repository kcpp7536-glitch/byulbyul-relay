(function () {
  'use strict';
  function set(id, text) { var el = document.getElementById(id); if (el) el.textContent = text; }

  async function load() {
    try {
      var d = await App.api('GET', '/api/public/stats');
      set('stStores', App.num(d.stores));
      set('stAgencies', App.num(d.agencies));
      set('stAgenciesHint', '활성 ' + d.agencies + '곳 · 연동 ' + d.connectedAgencies + '곳');
      set('stToday', d.todayOrders + ' / ' + d.todayCompleted);
      set('stRate', d.completionRate + '%');
      set('prBase', App.won(d.baseFee) + ' (' + d.baseDistanceKm + 'km)');
      set('prExtra', App.won(d.per100mFee) + ' / 100m');
      set('prRelay', d.relayFeeRate + '%');
      set('prTimeout', d.fallbackTimeoutSeconds + '초');
    } catch (e) {
      console.error(e);
    }
  }
  document.addEventListener('DOMContentLoaded', load);
})();
