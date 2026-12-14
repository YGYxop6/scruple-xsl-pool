(() => {
  // Every dynamic string inserted via innerHTML below passes through esc() first,
  // and badge CSS classes are fixed literals, so the markup is not attacker-controlled.
  const EN = (document.documentElement.lang || 'zh').toLowerCase().startsWith('en');
  const LOCALE = EN ? 'en-US' : 'zh-CN';
  const DISPLAY_TZ = 'UTC';
  const TZ_LABEL = 'UTC';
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
    shares: 'Shares (1h / 24h)',
    hashrate: 'Hashrate',
    workerName: 'Worker',
    workers: 'Devices online / 24h',
    noOnline: 'No device is online right now.',
    offlineHint: '24h history includes {n} offline device(s); the table lists only currently online devices.',
    reported: 'Hashrate',
    accepted: 'Accepted 1h / 24h',
    rejected: 'Rejected 24h',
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
    note: 'Hashrate comes from the official client’s own report; legacy RPC miners fall back to accepted work over the recent hour. Device names come from the client --worker name, not from IPs.'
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
    shares: '份额（1h / 24h）',
    hashrate: '算力',
    workerName: '设备名',
    workers: '在线设备 / 24h',
    noOnline: '当前没有在线设备。',
    offlineHint: '24h 内另有 {n} 台已离线设备；表格只列当前在线设备。',
    reported: '算力',
    accepted: '接受 1h / 24h',
    rejected: '拒绝 24h',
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
    note: '算力优先取矿工客户端上报；旧 RPC 矿工按最近 1 小时有效份额折算。设备名来自客户端 --worker 名称，不再按 IP 反推。'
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
  const fmtEffort = (v) => {
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return '–';
    return n >= 1000 ? '>999%' : Math.round(n) + '%';
  };
  const short = (a) => {
    a = String(a || '');
    return a.length > 18 ? a.slice(0, 10) + '…' + a.slice(-6) : a || '–';
  };
  const when = (t) => {
    if (!t) return '–';
    const d = new Date(Number(t) * 1000);
    return d.toLocaleString(LOCALE, { timeZone: DISPLAY_TZ, month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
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
            '<td class="mono" title="' + (EN ? 'Round work / network difficulty' : '本轮工作量 / 网络难度') + '">' +
            esc(fmtEffort(b.effort_pct)) + '</td>' +
            '<td><span class="badge ' + cls + '">' + esc(label) + '</span></td><td>' +
            esc(x2(b.credited) + ' XSL') + '</td></tr>';
        }).join('')
      : '<tr><td colspan="6">' + esc(T.noBlocks) + '</td></tr>';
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
      const rep = Number(m.reported_hps) || 0;
      const hs10 = Number(m.hashrate_est != null ? m.hashrate_est :
        (m.hashrate_10m != null ? m.hashrate_10m : 0)) || 0;
      const hs = rep > 0 ? rep : hs10;
      return '<tr' + (m.online === false ? ' class="off"' : '') + '>' +
        '<td class="mono">' + esc(short(m.address)) + '</td>' +
        '<td>' + esc(m.shares_1h == null ? '0' : m.shares_1h) + '</td>' +
        '<td>' + esc(m.shares_24h == null ? '0' : m.shares_24h) + '</td>' +
        '<td>' + esc(fmtHs(hs)) + '</td>' +
        '<td>' + esc(when(m.last_seen)) + '</td></tr>';
    }).join('')
    : '<tr><td colspan="5">' + esc(T.noMiners) + '</td></tr>';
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

      const online = d.miners_online_30m != null ? d.miners_online_30m :
        (d.miners_online_5m != null ? d.miners_online_5m : d.workers_online_5m);
      const poolHash = d.hashrate_5m != null ? d.hashrate_5m :
        (d.hashrate_60s != null ? d.hashrate_60s : d.hashrate_hs);
      set('x-hash', fmtHs(poolHash));
      set('x-miners', online == null ? '–' : online);
      const workersOnline = d.workers_online_30m != null ? d.workers_online_30m :
        (d.workers_online_5m != null ? d.workers_online_5m : null);
      set('x-workers', workersOnline == null ? '–' : workersOnline);
      set('x-blocks', d.blocks_total == null ? '–' : d.blocks_total);
      set('x-pending', fmtXsl(d.pending_grains));
      set('x-paid', fmtXsl(d.paid_grains));
      set('x-orphans', d.blocks_orphans == null ? '–' : d.blocks_orphans);
      payoutTs = Number(d.next_payout_ts || d.payout_eta_ts || 0) || 0;
      tickPayout();

      set('x-hash2', fmtHs(poolHash));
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
      const minerHs = (m) => Number(m.hashrate_display != null ? m.hashrate_display :
        (m.hashrate_est != null ? m.hashrate_est :
          (Number(m.reported_hps) > 0 ? m.reported_hps : m.hashrate_10m))) || 0;
      miners.sort((a, b) => minerHs(b) - minerHs(a));
      minerState.rows = miners.filter((m) => minerHs(m) > 0);
      renderMiners();

      const st = $('x-stamp');
      if (st) st.textContent = new Date().toLocaleTimeString(LOCALE, { timeZone: DISPLAY_TZ, hourCycle: 'h23' }) + ' ' + TZ_LABEL;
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
      const workers = Array.isArray(d.workers) ? d.workers : [];
      const hasWorkerData = workers.length > 0 ||
        Number(d.workers_online || 0) > 0 || Number(d.devices_24h || 0) > 0;
      const rows = [
        [T.address, '<span class="hash" style="word-break:break-all">' + esc(d.address) + '</span>'],
        [T.shares, esc(d.shares_1h == null ? '0' : d.shares_1h) + ' / ' + esc(d.shares_24h == null ? '0' : d.shares_24h)],
        ...(hasWorkerData ? [[T.workers, esc((d.workers_online || 0) + ' / ' + (d.devices_24h || 0))]] : []),
        [T.hashrate, esc(fmtHs(Number(d.reported_hps) > 0 ? d.reported_hps : d.hashrate_10m))],
        [T.pending, esc(fmtXsl(d.pending_grains))],
        [T.paid, esc(fmtXsl(d.paid_grains))],
        [T.blocks, esc(d.blocks_found)],
        [T.last, esc(when(d.last_seen))]
      ];
      let workerTable = '';
      const onlineCount = Math.min(workers.length, Math.max(0, Number(d.workers_online || 0)));
      const onlineWorkers = workers.slice(0, onlineCount);
      const offlineCount = Math.max(0, workers.length - onlineWorkers.length);
      if (onlineWorkers.length) {
        workerTable = '<div class="tbl" style="margin-top:12px"><table><thead><tr>' +
          '<th>' + esc(T.workerName) + '</th><th>' + esc(T.reported) + '</th><th>' + esc(T.accepted) + '</th>' +
          '<th>' + esc(T.rejected) + '</th><th>' + esc(T.last) + '</th></tr></thead><tbody>' +
          onlineWorkers.map((w) => '<tr>' +
            '<td class="mono">' + esc(w.worker || 'worker') + '</td>' +
            '<td>' + esc(fmtHs(w.reported_hps)) + '</td>' +
            '<td>' + esc((w.accepted_1h == null ? (w.accepted == null ? '0' : w.accepted) : w.accepted_1h) + ' / ' + (w.accepted_24h == null ? '0' : w.accepted_24h)) + '</td>' +
            '<td>' + esc(w.rejected_24h == null ? (w.rejected == null ? '0' : w.rejected) : w.rejected_24h) + '</td>' +
            '<td>' + esc(when(w.last_seen)) + '</td></tr>').join('') +
          '</tbody></table></div>';
      } else if (workers.length) {
        workerTable = '<p style="font-size:11px;color:var(--faint);margin:10px 0 0">' + esc(T.noOnline) + '</p>';
      }
      out.innerHTML = '<div class="tbl"><table><tbody>' +
        rows.map((r) => '<tr><td>' + r[0] + '</td><td class="mono" style="text-align:right">' + r[1] + '</td></tr>').join('') +
        '</tbody></table></div>' + workerTable +
        '<p style="font-size:11px;color:var(--faint);margin:8px 0 0">' + esc(T.note) +
        (offlineCount ? ' ' + esc(T.offlineHint.replace('{n}', offlineCount)) : '') + '</p>';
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
  setInterval(loadStats, 10000);
  setInterval(tickPayout, 1000);
  tickPayout();
  initLookup();
  initTopSearch();
})();
