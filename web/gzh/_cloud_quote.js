/* 公众号个股跟踪 · 云端运行时补丁
   - 由 news.chenghaha.club 服务端在返回 index.html 时注入
   - 行情（当前价 / 涨跌幅 / T+N）不在 HTML 里，由服务器通过 tushare 自拉后回填
*/
(function () {
  'use strict';

  var API = '/api/gzh/quotes';

  function fmtPct(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return (v > 0 ? '+' : '') + v.toFixed(2) + '%';
  }
  function pctCls(v) {
    if (v === null || v === undefined || isNaN(v)) return 'flat';
    return v > 0 ? 'up' : (v < 0 ? 'down' : 'flat');
  }

  function apply(rows) {
    var n = 0;
    document.querySelectorAll('tr.srow[data-code][data-base]').forEach(function (tr) {
      var code = tr.getAttribute('data-code');
      var base = tr.getAttribute('data-base');
      var d = rows[code + '|' + base];
      if (!d) return;
      var px = tr.querySelector('td.px');
      if (px && d.price !== undefined && d.price !== null) {
        px.textContent = Number(d.price).toFixed(2);
      }
      var pc = tr.querySelector('td.pct');
      if (pc && d.pct !== null && d.pct !== undefined) {
        pc.textContent = fmtPct(d.pct);
        pc.className = 'pct ' + pctCls(d.pct);
      }
      tr.querySelectorAll('td.tn[data-n]').forEach(function (td) {
        var k = td.getAttribute('data-n');
        if (!d.t || d.t[k] === undefined) return;
        var v = d.t[k];
        td.textContent = fmtPct(v);
        td.className = 'tn ' + pctCls(v);
      });
      n++;
    });
    return n;
  }

  function mkBadge() {
    var box = document.createElement('div');
    box.id = 'gzhCloudBar';
    box.innerHTML =
      '<span class="gzh-dot"></span>' +
      '<b>云端行情 · tushare</b>' +
      '<span id="gzhCloudTime">加载中…</span>' +
      '<button id="gzhCloudRefresh">↻ 刷新</button>' +
      '<a href="/" title="返回新闻联播看板">🏠 看板</a>';
    var st = document.createElement('style');
    st.textContent =
      '#gzhCloudBar{display:flex;align-items:center;gap:10px;flex-wrap:wrap;' +
      'background:rgba(255,255,255,.96);color:#3e434b;border:1px solid #e4e8ef;border-radius:12px;' +
      'padding:8px 12px;font-size:12px;box-shadow:0 4px 14px rgba(20,30,60,.08);backdrop-filter:blur(6px);' +
      'margin:0 0 14px}' +
      '#gzhCloudBar b{font-weight:600;color:#2f3238}' +
      '#gzhCloudBar a{color:#2f6bd8;text-decoration:none;border-left:1px solid #e4e8ef;padding-left:10px}' +
      '#gzhCloudBar button{background:#f7f9fc;border:1px solid #dce1e8;color:#5c626c;' +
      'border-radius:8px;padding:3px 9px;font-size:12px;cursor:pointer}' +
      '#gzhCloudBar button:hover{background:#e8f0fd;border-color:#b9cff0;color:#2f6bd8}' +
      '.gzh-dot{width:8px;height:8px;border-radius:50%;background:#4caf50;box-shadow:0 0 8px #4caf50;flex:0 0 auto}' +
      '@media(max-width:700px){#gzhCloudBar{justify-content:center;flex-wrap:wrap}}';
    document.head.appendChild(st);
    // 置于页面顶部（hero 之前），不再固定在右下角
    var page = document.querySelector('.page') || document.body;
    page.insertBefore(box, page.firstChild);
  }

  function load() {
    var t = document.getElementById('gzhCloudTime');
    fetch(API, { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var rows = d.rows || {};
        var n = apply(rows);
        var day = '';
        for (var k in rows) { if (rows[k].trade_day) { day = rows[k].trade_day; break; } }
        if (t) {
          t.textContent = (d.updated ? '更新 ' + d.updated : '未刷新') +
            (day ? ' · 数据日 ' + day : '') + ' · ' + n + ' 行';
        }
        if (d.error) console.warn('[gzh] server error:', d.error);
        // 通知页面：行情已回填（供表头排序重新按最新价/涨跌幅/T+N 排一次）
        try {
          document.dispatchEvent(new CustomEvent('gzh:quotes', { detail: d }));
        } catch (e) {}
      })
      .catch(function (e) {
        if (t) t.textContent = '行情接口异常：' + e.message;
      });
  }

  function boot() {
    mkBadge();
    load();
    document.getElementById('gzhCloudRefresh').addEventListener('click', load);
    setInterval(load, 5 * 60 * 1000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
