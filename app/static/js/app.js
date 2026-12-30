/* Shared frontend helpers: CSRF-aware fetch, toast notifications, status badges, modals */
(function () {
  window.BSMS = window.BSMS || {};

  BSMS.getCsrfToken = function () {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute('content') || '' : '';
  };

  BSMS.apiFetch = async function (url, options) {
    const opts = Object.assign({ headers: {} }, options || {});
    const method = (opts.method || 'GET').toUpperCase();
    opts.headers = Object.assign({}, opts.headers);
    if (method !== 'GET' && method !== 'HEAD') {
      opts.headers['X-CSRF-Token'] = BSMS.getCsrfToken();
    }
    if (opts.json !== undefined) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(opts.json);
      delete opts.json;
    }

    const res = await fetch(url, opts);
    if (res.status === 401) {
      window.location.href = '/login';
      throw new Error('Session expired. Redirecting to login.');
    }
    let data = null;
    const ct = res.headers.get('content-type') || '';
    if (ct.includes('application/json')) {
      data = await res.json();
    } else {
      data = await res.text();
    }
    if (!res.ok) {
      const msg = (data && data.detail) || (typeof data === 'string' && data) || `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return data;
  };

  BSMS.toast = function (message, type) {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const el = document.createElement('div');
    el.className = 'toast ' + (type || 'info');
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transition = 'opacity 0.2s ease';
      setTimeout(() => el.remove(), 220);
    }, 3800);
  };

  BSMS.esc = function (str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  BSMS.statusBadge = function (status) {
    const s = (status || '').toUpperCase();
    let cls = 'pill-neutral';
    if (['DELIVERED', 'COMPLETED'].includes(s)) cls = 'pill-success';
    else if (['SENT', 'SUBMITTED', 'SCHEDULED'].includes(s)) cls = 'pill-info';
    else if (['PROCESSING', 'PENDING', 'PARTIALLY_COMPLETED'].includes(s)) cls = 'pill-warning';
    else if (['FAILED', 'CANCELLED'].includes(s)) cls = 'pill-danger';
    else if (['UNKNOWN'].includes(s)) cls = 'pill-warning';
    return `<span class="pill ${cls}">${BSMS.esc(s || '—')}</span>`;
  };

  BSMS.openModal = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.add('open');
  };

  BSMS.closeModal = function (id) {
    const el = document.getElementById(id);
    if (el) el.classList.remove('open');
  };

  BSMS.formatNumber = function (num) {
    const n = Number(num || 0);
    return isNaN(n) ? '0' : n.toLocaleString('en-US');
  };

  // Mobile sidebar drawer
  document.addEventListener('DOMContentLoaded', function () {
    const toggle = document.getElementById('menu-toggle');
    const sidebar = document.getElementById('sidebar');
    const backdrop = document.getElementById('sidebar-backdrop');
    if (toggle && sidebar && backdrop) {
      const close = () => {
        sidebar.classList.remove('open');
        backdrop.classList.remove('open');
      };
      toggle.addEventListener('click', function () {
        sidebar.classList.toggle('open');
        backdrop.classList.toggle('open');
      });
      backdrop.addEventListener('click', close);
    }

    // Close modals when clicking backdrop directly
    document.querySelectorAll('.modal-backdrop').forEach(function (mb) {
      mb.addEventListener('click', function (e) {
        if (e.target === mb) mb.classList.remove('open');
      });
    });
  });
})();
