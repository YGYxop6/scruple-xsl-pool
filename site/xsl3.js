(() => {
  // Every dynamic string inserted via innerHTML below passes through esc() first,
  // and badge CSS classes are fixed literals, so the markup is not attacker-controlled.
  const EN = (document.documentElement.lang || 'zh').toLowerCase().startsWith('en');
  const LOCALE = EN ? 'en-US' : 'zh-CN';
  const T = EN ? {
    noBlocks: 'No blocks yet',
    noMiners: 'No miners yet',
    newBlock: 'New',
    mature: 'Mature',
    maturity: 'Maturity',
    unverified: 'Unverified',
    matureUnverified: 'Mature · unverified',
    orphan: 'Orphan',
    address: 'Address',
    shares: 'Shares (total / 24h)',
    hashrate: 'Hashrate (10m / 24h)',
    devices: 'Devices (24h, by IP)',
    pending: 'Pending',
    paid: 'Paid',
    blocks: 'Blocks found',
    last: 'Last submit',
    prev: 'Prev',
    next: 'Next',
    noRecord: 'No share records for this address.',
    enter: 'Enter an XSL address.',
    querying: 'Looking up…',
    failed: 'Lookup failed: ',
    note: 'Device count is estimated by distinct IPs in the last 24h; the miner protocol has no worker name.'
  } : {
    noBlocks: '还没有出块',
    noMiners: '还没有矿工',
    newBlock: '新的',
    mature: '成熟',
    maturity: '成熟进度',
    unverified: '未验证',
    matureUnverified: '成熟·未验证',
    orphan: '孤块',
    address: '地址',
    shares: '份额（总 / 24h）',
    hashrate: '算力（10m / 24h）',
    devices: '设备（24h，按 IP 估算）',
    pending: '待付款',
    paid: '已付款',
    blocks: '出块',
    last: '最后提交',
    prev: '上一页',
    next: '下一页',
    noRecord: '没有找到这个地址的份额记录。',
    enter: '请输入 XSL 地址。',
    querying: '查询中…',
    failed: '查询失败：',
    note: '设备数按 24 小时内不同 IP 估算；矿工协议没有 worker 名。'
  };

  const PAGE_SIZE = 10;
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
    { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
  ));
  const fmtHs = (v) => {
    v = Number(v) || 0;
    if (v >= 1e6) return (v / 1e6).toFixed(2) + ' MH/s';
    if (v >= 1e3) return (v / 1e3).toFixed(2) + ' kH/s';
    if (v >= 10) return Math.round(v) + ' H/s';
    if (v > 0) return v.toFixed(1) + ' H/s';
    return '0 H/s';
  };
  const xnum = (g) => {
    const v = (Number(g) || 0) / 1e8;
    let s = v.toFixed(8).replace(/0+$/, '').replace(/\.$/, '');
    if (s.indexOf('.') < 0) s += '.00';
    else if (s.split('.')[1].length < 2) s = v.toFixed(2);
    return s;
  };
  const fmtXsl = (g) => xnum(g) + ' XSL';
  const x2 = (g) => ((Number(g) || 0) / 1e8).toFixed(2);
  const short = (a) => {
    a = String(a || '');
    return a.length > 18 ? a.slice(0, 10) + '…' + a.slice(-6) : a || '–';
  };
  const when = (t) => {
    if (!t) return '–';
    const d = new Date(Number(t) * 1000);
    return d.toLocaleString(LOCALE, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
  };
  const set = (id, text) => { const el = $(id); if (el) el.textContent = text; };

  const blockState = { rows: [], page: 1, maturity: 24, height: 0 };
  const minerState = { rows: [], page: 1 };

  function pager(host, state, rerender) {
    if (!host) return;
    const pages = Math.max(1, Math.ceil(state.rows.length / PAGE_SIZE));
    if (state.page > pages) state.page = pages;
    let el = host.querySelector('.pager');
    if (pages <= 1) { if (el) el.remove(); return; }
    if (!el) { el = document.createElement('div'); el.className = 'pager'; host.appendChild(el); }
    el.innerHTML =
      '<button type="button" data-pg="-1"' + (state.page <= 1 ? ' disabled' : '') + '>‹ ' + T.prev + '</button>' +
      '<span>' + state.page + ' / ' + pages + '</span>' +
      '<button type="button" data-pg="1"' + (state.page >= pages ? ' disabled' : '') + '>' + T.next + ' ›</button>';
    el.onclick = (e) => {
      const b = e.target.closest('button[data-pg]');
      if (!b || b.disabled) return;
      const next = state.page + Number(b.dataset.pg);
      if (next < 1 || next > pages) return;
      state.page = next;
      rerender();
    };
  }

  function renderBlocks() {
    const br = $('x-block-rows');
    if (!br) return;
    const rows = blockState.rows;
    const maturity = Math.max(1, Number(blockState.maturity) || 24);
    const networkHeight = Number(blockState.height);
    const start = (blockState.page - 1) * PAGE_SIZE;
    const page = rows.slice(start, start + PAGE_SIZE);
    br.innerHTML = rows.length
      ? page.map((b) => {
          const confirmations = Number.isFinite(networkHeight)
            ? Math.max(0, networkHeight - Number(b.height || 0))
            : 0;
          let label, cls;
          if (b.orphan || b.status === 'orphan') {
            label = T.orphan; cls = 'orphan';
          } else if (b.status === 'unknown') {
            if (confirmations >= maturity) {
              label = T.matureUnverified; cls = 'unknown';
            } else {
              label = confirmations + '/' + maturity + ' · ' + T.unverified; cls = 'unknown';
            }
          } else if (confirmations <= 0) {
            label = T.newBlock; cls = 'new';
          } else if (confirmations >= maturity) {
            label = T.mature; cls = 'mature';
          } else {
            label = confirmations + '/' + maturity; cls = 'progress';
          }
          return '<tr><td class="mono">' + esc(b.height) + '</td><td>' + esc(when(b.ts)) +
            '</td><td class="mono">' + esc(String(b.hash || '').slice(0, 16)) + '…</td>' +
            '<td><span class="badge ' + cls + '">' + esc(label) + '</span></td><td>' +
            esc(x2(b.credited) + ' XSL') + '</td></tr>';
        }).join('')
      : '<tr><td colspan="5">' + esc(T.noBlocks) + '</td></tr>';
    pager(br.closest('.tbl'), blockState, renderBlocks);
  }

  function renderMiners() {
    const mr = $('x-miner-rows');
    if (!mr) return;
    const rows = minerState.rows;
    const start = (minerState.page - 1) * PAGE_SIZE;
    const page = rows.slice(start, start + PAGE_SIZE);
    mr.innerHTML = rows.length
      ? page.map((m) => {
          const hs = m.hashrate_est != null ? Number(m.hashrate_est) : ((Number(m.recent_work) || 0) / 600);
          return '<tr' + (m.online === false ? ' class="off"' : '') + '>' +
            '<td class="mono">' + esc(short(m.address)) + '</td>' +
            '<td>' + esc(m.shares == null ? '–' : m.shares) + '</td>' +
            '<td>' + esc(fmtHs(hs)) + '</td>' +
            '<td>' + esc(when(m.last_seen)) + '</td></tr>';
        }).join('')
      : '<tr><td colspan="4">' + esc(T.noMiners) + '</td></tr>';
    pager(mr.closest('.tbl'), minerState, renderMiners);
  }

  let payoutTs = 0;
  function fmtCountdown(ts) {
    if (!ts) return '–';
    let s = Math.max(0, Math.round(ts - Date.now() / 1000));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0') + ':' + String(sec).padStart(2, '0');
  }
  function tickPayout() {
    const p = $('x-payout'); if (p) p.textContent = fmtCountdown(payoutTs);
  }

  async function loadStats() {
    try {
      const res = await fetch('/api/xsl/stats', { cache: 'no-store' });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      const d = await res.json();

      set('n-hash', fmtHs(d.network_hashrate_hs));
      set('n-height', d.network_height == null ? '–' : d.network_height);
      set('n-gap', '5 min');

      const online = d.miners_online_30m != null ? d.miners_online_30m : d.miners_online_5m;
      set('x-hash', fmtHs(d.hashrate_hs));
      set('x-miners', online == null ? '–' : online);
      set('x-blocks', d.blocks_total == null ? '–' : d.blocks_total);
      set('x-pending', fmtXsl(d.pending_grains));
      set('x-paid', fmtXsl(d.paid_grains));
      payoutTs = Number(d.next_payout_ts || d.payout_eta_ts || 0) || 0;
      tickPayout();

      set('x-hash2', fmtHs(d.hashrate_hs));
      set('x-miners2', online == null ? '–' : online);
      set('x-blocks2', d.blocks_total == null ? '–' : d.blocks_total);

      const blocks = Array.isArray(d.recent_blocks) ? d.recent_blocks : [];
      const prevTop = blockState.rows.length ? blockState.rows[0].height : null;
      blockState.rows = blocks;
      blockState.maturity = d.block_maturity;
      blockState.height = d.network_height;
      if (prevTop != null && blocks.length && blocks[0].height !== prevTop) blockState.page = 1;
      renderBlocks();

      const miners = Array.isArray(d.top_miners) ? d.top_miners.slice() : [];
      miners.sort((a, b) => {
        const av = Number(a.hashrate_est != null ? a.hashrate_est : (a.recent_work || 0) / 600) || 0;
        const bv = Number(b.hashrate_est != null ? b.hashrate_est : (b.recent_work || 0) / 600) || 0;
        return bv - av;
      });
      minerState.rows = miners;
      renderMiners();

      const st = $('x-stamp');
      if (st) st.textContent = new Date().toLocaleTimeString(LOCALE, { hour12: false });
      try { window.dispatchEvent(new CustomEvent('xsl:stats', { detail: d })); } catch (e) {}
    } catch (e) {
      console.warn('xsl stats:', e);
    }
  }

  async function lookupAddress() {
    const input = $('x-addr');
    const out = $('x-addr-out');
    if (!input || !out) return;
    const addr = input.value.trim();
    if (!addr) { out.textContent = T.enter; return; }
    out.textContent = T.querying;
    try {
      const res = await fetch('/api/xsl/miner?address=' + encodeURIComponent(addr), { cache: 'no-store' });
      const d = await res.json();
      if (!d.ok) { out.textContent = d.error || T.failed; return; }
      if (!d.found) { out.textContent = T.noRecord; return; }
      const rows = [
        [T.address, '<span class="hash" style="word-break:break-all">' + esc(d.address) + '</span>'],
        [T.shares, esc(d.shares_total) + ' / ' + esc(d.shares_24h)],
        [T.hashrate, esc(fmtHs(d.hashrate_10m)) + ' / ' + esc(fmtHs(d.hashrate_24h))],
        [T.devices, esc(d.devices_24h)],
        [T.pending, esc(fmtXsl(d.pending_grains))],
        [T.paid, esc(fmtXsl(d.paid_grains))],
        [T.blocks, esc(d.blocks_found)],
        [T.last, esc(when(d.last_seen))]
      ];
      out.innerHTML = '<div class="tbl"><table><tbody>' +
        rows.map((r) => '<tr><td>' + r[0] + '</td><td class="mono" style="text-align:right">' + r[1] + '</td></tr>').join('') +
        '</tbody></table></div>' +
        '<p style="font-size:11px;color:var(--faint);margin:8px 0 0">' + esc(T.note) + '</p>';
    } catch (e) {
      out.textContent = T.failed + e.message;
    }
  }

  function initLookup() {
    const input = $('x-addr');
    const btn = $('x-addr-btn');
    if (!input || !btn) return;
    btn.addEventListener('click', lookupAddress);
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); lookupAddress(); }
    });
    const q = new URLSearchParams(location.search).get('address');
    if (q) { input.value = q; lookupAddress(); }
  }

  function initTopSearch() {
    const q = $('x-q');
    const b = $('x-qbtn');
    if (!q || !b) return;
    function go() {
      const a = q.value.trim();
      if (!a) return;
      if ($('x-addr')) {
        $('x-addr').value = a;
        lookupAddress();
      } else {
        const target = EN ? '/xsl/en/pool.html' : '/xsl/pool.html';
        location.href = target + '?address=' + encodeURIComponent(a);
      }
    }
    b.addEventListener('click', go);
    q.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); go(); }
    });
  }

  loadStats();
  setInterval(loadStats, 15000);
  setInterval(tickPayout, 1000);
  tickPayout();
  initLookup();
  initTopSearch();
})();
