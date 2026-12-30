/* 별별딜리버리 서울용산본부 (팀브로) 콜 중계 허브 — 공통 프론트엔드 유틸 */
(function () {
  'use strict';

  var App = window.App = {
    csrf: null,
    user: null,

    async api(method, path, body) {
      var opts = { method: method, credentials: 'same-origin', headers: { 'Accept': 'application/json' } };
      if (body !== undefined && body !== null) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(body);
      }
      if (this.csrf && method !== 'GET' && method !== 'HEAD') opts.headers['X-CSRF-Token'] = this.csrf;
      var res;
      try { res = await fetch(path, opts); }
      catch (e) { throw new Error('네트워크 연결을 확인해 주세요.'); }
      var data = null;
      try { data = await res.json(); } catch (e) { /* non-JSON */ }
      if (!res.ok || (data && data.ok === false)) {
        var err = new Error((data && data.message) || ('요청을 처리하지 못했습니다 (' + res.status + ')'));
        err.status = res.status;
        err.code = data && data.error;
        throw err;
      }
      return data || {};
    },

    esc(v) {
      if (v === null || v === undefined) return '';
      return String(v)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    },

    won(n) {
      if (n === null || n === undefined || isNaN(Number(n))) return '0원';
      return Number(n).toLocaleString('ko-KR') + '원';
    },

    num(n) {
      if (n === null || n === undefined || isNaN(Number(n))) return '0';
      return Number(n).toLocaleString('ko-KR');
    },

    _dt(iso) {
      if (!iso) return null;
      var d = new Date(iso);
      return isNaN(d.getTime()) ? null : d;
    },

    fmtTime(iso) {
      var d = this._dt(iso);
      if (!d) return '-';
      try {
        return new Intl.DateTimeFormat('ko-KR', {
          timeZone: 'Asia/Seoul', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false
        }).format(d);
      } catch (e) { return d.toLocaleString(); }
    },

    fmtClock(iso) {
      var d = this._dt(iso);
      if (!d) return '-';
      try {
        return new Intl.DateTimeFormat('ko-KR', {
          timeZone: 'Asia/Seoul', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false
        }).format(d);
      } catch (e) { return d.toLocaleTimeString(); }
    },

    fmtDateTime(iso) {
      var d = this._dt(iso);
      if (!d) return '-';
      try {
        return new Intl.DateTimeFormat('ko-KR', {
          timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit',
          hour: '2-digit', minute: '2-digit', hour12: false
        }).format(d);
      } catch (e) { return d.toLocaleString(); }
    },

    fmtRelative(iso) {
      var d = this._dt(iso);
      if (!d) return '-';
      var sec = Math.round((Date.now() - d.getTime()) / 1000);
      if (sec < 0) sec = 0;
      if (sec < 60) return sec + '초 전';
      if (sec < 3600) return Math.floor(sec / 60) + '분 전';
      if (sec < 86400) return Math.floor(sec / 3600) + '시간 전';
      return this.fmtDateTime(iso);
    },

    qs(sel, root) { return (root || document).querySelector(sel); },
    qsa(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); },

    on(root, event, selector, handler) {
      if (!root) return;
      root.addEventListener(event, function (ev) {
        var target = ev.target.closest ? ev.target.closest(selector) : null;
        if (target && root.contains(target)) handler(ev, target);
      });
    },

    toast(msg, type) {
      var root = document.getElementById('toastRoot');
      if (!root) return;
      var el = document.createElement('div');
      el.className = 'toast ' + (type || '');
      el.textContent = msg;
      root.appendChild(el);
      setTimeout(function () { el.remove(); }, 3400);
    },

    openModal(opts) {
      var root = document.getElementById('modalRoot');
      if (!root) return null;
      var wide = opts.wide ? ' wide' : '';
      root.innerHTML =
        '<div class="modal' + wide + '" role="dialog" aria-modal="true">' +
          '<div class="modal-head"><h3>' + this.esc(opts.title || '') + '</h3>' +
          '<button type="button" class="modal-x" data-modal-close aria-label="닫기">✕</button></div>' +
          '<div class="modal-body">' + (opts.body || '') + '</div>' +
          (opts.footer ? '<div class="modal-foot">' + opts.footer + '</div>' : '') +
        '</div>';
      root.hidden = false;
      document.body.style.overflow = 'hidden';
      if (opts.onMount) opts.onMount(root.querySelector('.modal'), root);
      return root.querySelector('.modal');
    },

    closeModal() {
      var root = document.getElementById('modalRoot');
      if (!root) return;
      root.hidden = true;
      root.innerHTML = '';
      document.body.style.overflow = '';
    },

    confirm(message, opts) {
      opts = opts || {};
      var self = this;
      return new Promise(function (resolve) {
        var m = self.openModal({
          title: opts.title || '확인',
          body: '<p style="font-size:14px;color:var(--text-2);white-space:pre-line">' + self.esc(message) + '</p>',
          footer: '<button type="button" class="btn" data-cancel>취소</button>' +
                  '<button type="button" class="btn ' + (opts.danger ? 'btn-danger' : 'btn-primary') + '" data-ok>' +
                  self.esc(opts.okLabel || '확인') + '</button>',
          onMount: function (modal) {
            modal.querySelector('[data-cancel]').addEventListener('click', function () { self.closeModal(); resolve(false); });
            modal.querySelector('[data-ok]').addEventListener('click', function () { self.closeModal(); resolve(true); });
          }
        });
        if (!m) resolve(window.confirm(message));
      });
    },

    copy(text) {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(function () { App.toast('복사되었습니다.', 'success'); })
          .catch(function () { App._copyFallback(text); });
      } else { this._copyFallback(text); }
    },

    _copyFallback(text) {
      var ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); App.toast('복사되었습니다.', 'success'); }
      catch (e) { App.toast('복사에 실패했습니다.', 'error'); }
      ta.remove();
    },

    statusBadge(status, label) {
      return '<span class="badge b-' + this.esc(status) + '">' + this.esc(label || status) + '</span>';
    },

    channelBadge(o) {
      return '<span class="badge ch-' + this.esc(o.channel) + '">' + this.esc(o.channelLabel || o.channel) + '</span>';
    },

    /* 탭 전환: root 컨테이너 안의 [data-tab] 버튼 + [data-panel] 패널 */
    initTabs(root, onChange) {
      if (!root) return;
      this.qsa('[data-tab]', root).forEach(function (btn) {
        btn.addEventListener('click', function () {
          var name = btn.getAttribute('data-tab');
          App.qsa('[data-tab]', root).forEach(function (b) { b.classList.toggle('on', b === btn); });
          App.qsa('[data-panel]', root).forEach(function (p) { p.hidden = p.getAttribute('data-panel') !== name; });
          if (onChange) onChange(name);
        });
      });
    },

    activateTab(root, name) {
      if (!root) return;
      App.qsa('[data-tab]', root).forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-tab') === name); });
      App.qsa('[data-panel]', root).forEach(function (p) { p.hidden = p.getAttribute('data-panel') !== name; });
    },

    /* 로그인 폼 공통 처리 */
    bindLogin(formId, role, onSuccess) {
      var form = document.getElementById(formId);
      if (!form) return;
      form.addEventListener('submit', async function (ev) {
        ev.preventDefault();
        var btn = form.querySelector('button[type="submit"]');
        var errEl = form.querySelector('.form-error');
        if (errEl) errEl.textContent = '';
        var fd = new FormData(form);
        if (btn) btn.disabled = true;
        try {
          var data = await App.api('POST', '/api/auth/login', {
            role: role,
            username: (fd.get('username') || '').trim(),
            password: fd.get('password') || ''
          });
          App.csrf = data.csrf;
          App.user = data.user;
          if (onSuccess) onSuccess(data.user);
        } catch (e) {
          if (errEl) errEl.textContent = e.message;
        } finally {
          if (btn) btn.disabled = false;
        }
      });
    },

    async logout() {
      try { await App.api('POST', '/api/auth/logout', {}); } catch (e) { /* ignore */ }
      App.csrf = null; App.user = null;
      location.reload();
    }
  };

  document.addEventListener('DOMContentLoaded', function () {
    /* PWA Service Worker 등록 */
    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function (e) {
        console.warn('Service Worker 등록 실패', e);
      });
    }
    var tt = document.getElementById('themeToggle');
    if (tt) {
      tt.textContent = document.documentElement.getAttribute('data-theme') === 'dark' ? '☀️' : '🌙';
      tt.addEventListener('click', function () { window.toggleTheme(); });
    }
    var nt = document.getElementById('navToggle');
    var nav = document.getElementById('globalNav');
    if (nt && nav) {
      nt.addEventListener('click', function () { nav.classList.toggle('open'); });
    }
    var modalRoot = document.getElementById('modalRoot');
    if (modalRoot) {
      modalRoot.addEventListener('click', function (ev) {
        if (ev.target === modalRoot || (ev.target.closest && ev.target.closest('[data-modal-close]'))) {
          App.closeModal();
        }
      });
    }
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') App.closeModal();
    });
    /* 코드블록 복사 버튼 (정적 문서) */
    document.addEventListener('click', function (ev) {
      var btn = ev.target.closest ? ev.target.closest('[data-copy-text]') : null;
      if (btn) {
        var txt = btn.getAttribute('data-copy-text');
        if (!txt) {
          var blk = btn.closest('.code-block');
          txt = blk ? blk.textContent.replace(/복사$/, '').trim() : '';
        }
        App.copy(txt);
      }
    });
  });
})();
