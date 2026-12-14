(() => {
  const EN = (document.documentElement.lang || 'zh').toLowerCase().startsWith('en');
  const LOCALE = EN ? 'en-US' : 'zh-CN';
  const DISPLAY_TZ = 'UTC';
  const $ = (id) => document.getElementById(id);
  const host = $('x-chart');
  if (!host) return;

  const showPool = host.dataset.series === 'both';
  const NS = 'http://www.w3.org/2000/svg';
  const MAX_POINTS = 320;
  let points = [];
  let poolLive = 0;

  const fmtHs = (v) => {
    v = Number(v) || 0;
    if (v >= 1e6) return (v / 1e6).toFixed(2) + ' MH/s';
    if (v >= 1e3) return (v / 1e3).toFixed(2) + ' kH/s';
    return Math.round(v) + ' H/s';
  };
  const fmtAxis = (v) => {
    v = Number(v) || 0;
    if (v >= 1e6) return (v / 1e6).toFixed(1) + 'M';
    if (v >= 1e4) return (v / 1e3).toFixed(1) + 'k';
    if (v >= 1e3) return (v / 1e3).toFixed(2) + 'k';
    return String(Math.round(v));
  };
  const hm = (t) => new Date(t * 1000).toLocaleTimeString(LOCALE, {
    timeZone: DISPLAY_TZ, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'
  });
  const clamp = (v, a, b) => Math.max(a, Math.min(b, v));

  function mergeRows(rows) {
    const map = new Map(points.map((p) => [p.t, p]));
    rows.forEach((p) => {
      const t = Number(p.t || p.ts);
      if (!t) return;
      map.set(t, {
        t: t,
        net: Number(p.network_hashrate) || 0,
        pool: Number(p.pool_hashrate) || 0
      });
    });
    points = [...map.values()].sort((a, b) => a.t - b.t);
    while (points.length > 1200) points.shift();
    draw();
  }

  async function loadHistory() {
    try {
      const res = await fetch('/api/xsl/history?hours=24', { cache: 'no-store' });
      if (!res.ok) return;
      const d = await res.json();
      mergeRows(Array.isArray(d.points) ? d.points : []);
    } catch (e) {
      console.warn('xsl history:', e);
    }
  }

  window.addEventListener('xsl:stats', (e) => {
    const d = e.detail || {};
    poolLive = Number(d.hashrate_5m) || 0;

    const now = Math.floor(Date.now() / 1000);
    const p = {
      t: now,
      net: Number(d.network_hashrate_hs) || 0,
      pool: Number(d.hashrate_hs) || 0
    };
    if (!p.net && points.length) p.net = points[points.length - 1].net;
    if (points.length && now - points[points.length - 1].t < 10) {
      points[points.length - 1] = p;
    } else {
      points.push(p);
    }
    while (points.length && points[0].t < now - 86400) points.shift();
    draw();
  });

  function draw() {
    // 手机：图表固定 1000px 宽、容器横向滑动看历史；桌面端不变
    const pxW = Math.round(host.clientWidth || 1000);
    const scrollMode = pxW < 560;
    let scroller = host.querySelector('.chart-scroll');
    const prevLeft = scroller ? scroller.scrollLeft : 0;
    const prevAtEnd = !scroller || (scroller.scrollLeft + scroller.clientWidth >= scroller.scrollWidth - 24);

    host.querySelectorAll('svg').forEach((n) => n.remove());
    const oldEmpty = host.querySelector('.chart-empty');
    if (oldEmpty) oldEmpty.remove();

    const data = points.filter((p) => p.net > 0 || (showPool && p.pool > 0));
    if (data.length < 2) {
      const empty = document.createElement('div');
      empty.className = 'chart-empty';
      empty.textContent = EN ? 'Collecting hashrate data…' : '正在采集算力数据…';
      host.appendChild(empty);
      return;
    }

    let series = data;
    if (series.length > MAX_POINTS) {
      const step = Math.ceil(series.length / MAX_POINTS);
      const out = [series[0]];
      for (let i = step; i < series.length; i += step) out.push(series[i]);
      if (out[out.length - 1] !== series[series.length - 1]) out.push(series[series.length - 1]);
      series = out;
    }

    series = series.map((p, i) => {
      const a = series[Math.max(0, i - 1)], c = series[Math.min(series.length - 1, i + 1)];
      return {
        t: p.t,
        net: (a.net + p.net + c.net) / 3,
        pool: (a.pool + p.pool + c.pool) / 3
      };
    });

    const netVals = series.map((p) => p.net).filter((v) => v > 0);
    const poolVals = showPool ? series.map((p) => p.pool).filter((v) => v > 0) : [];
    if (!netVals.length) return;

    const lo = Math.min(...netVals), hi = Math.max(...netVals);
    const pad = (hi - lo) * 0.28 || hi * 0.1 || 1;
    const yMin = Math.max(0, lo - pad);
    const yMax = hi + pad * 0.25;

    let pyMin = 0, pyMax = 1;
    if (showPool && poolVals.length) {
      const plo = Math.min(...poolVals), phi = Math.max(...poolVals);
      const ppad = (phi - plo) * 0.28 || phi * 0.1 || 1;
      pyMin = Math.max(0, plo - ppad);
      pyMax = phi + ppad * 0.25;
    }

    const W = 1000, H = 250, padL = 64, padR = showPool ? 64 : 12, padT = 20, padB = 24;
    const t1 = series[series.length - 1].t;
    let t0 = series[0].t;
    if (t1 - t0 < 600) t0 = t1 - 600;

    const x = (t) => padL + (W - padL - padR) * (t - t0) / ((t1 - t0) || 1);
    const yn = (v) => padT + (H - padT - padB) * (1 - (clamp(v, yMin, yMax) - yMin) / ((yMax - yMin) || 1));
    const yp = (v) => padT + (H - padT - padB) * (1 - (clamp(v, pyMin, pyMax) - pyMin) / ((pyMax - pyMin) || 1));
    const yFrac = (f) => padT + (H - padT - padB) * (1 - f);

    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + W + ' ' + H);
    svg.setAttribute('preserveAspectRatio', 'none');
    if (scrollMode) { svg.style.width = W + 'px'; svg.style.maxWidth = 'none'; svg.style.height = '100%'; }

    const defs = document.createElementNS(NS, 'defs');
    const grad = document.createElementNS(NS, 'linearGradient');
    grad.setAttribute('id', 'xag');
    grad.setAttribute('x1', '0'); grad.setAttribute('y1', '0');
    grad.setAttribute('x2', '0'); grad.setAttribute('y2', '1');
    const s1 = document.createElementNS(NS, 'stop');
    s1.setAttribute('offset', '0%'); s1.setAttribute('stop-color', '#101114'); s1.setAttribute('stop-opacity', '.26');
    const s2 = document.createElementNS(NS, 'stop');
    s2.setAttribute('offset', '100%'); s2.setAttribute('stop-color', '#101114'); s2.setAttribute('stop-opacity', '0');
    grad.append(s1, s2); defs.appendChild(grad); svg.appendChild(defs);

    if (!scrollMode) {
      const unit = document.createElementNS(NS, 'text');
      unit.setAttribute('x', 4); unit.setAttribute('y', 11); unit.setAttribute('class', 'axis');
      unit.textContent = 'H/s';
      svg.appendChild(unit);

      if (showPool) {
        const unit2 = document.createElementNS(NS, 'text');
        unit2.setAttribute('x', W - 4); unit2.setAttribute('y', 11);
        unit2.setAttribute('text-anchor', 'end');
        unit2.setAttribute('class', 'axis pool');
        unit2.textContent = 'H/s';
        svg.appendChild(unit2);
      }
    }

    for (let i = 0; i <= 3; i++) {
      const f = i / 3;
      const y = yFrac(f);
      const ln = document.createElementNS(NS, 'line');
      ln.setAttribute('x1', padL); ln.setAttribute('x2', W - padR);
      ln.setAttribute('y1', y); ln.setAttribute('y2', y); ln.setAttribute('class', 'grid');
      svg.appendChild(ln);

      if (!scrollMode) {
        const tx = document.createElementNS(NS, 'text');
        tx.setAttribute('x', 4); tx.setAttribute('y', y + 3); tx.setAttribute('class', 'axis');
        tx.textContent = fmtAxis(yMin + (yMax - yMin) * f);
        svg.appendChild(tx);

        if (showPool) {
          const tx2 = document.createElementNS(NS, 'text');
          tx2.setAttribute('x', W - 4); tx2.setAttribute('y', y + 3);
          tx2.setAttribute('text-anchor', 'end'); tx2.setAttribute('class', 'axis pool');
          tx2.textContent = fmtAxis(pyMin + (pyMax - pyMin) * f);
          svg.appendChild(tx2);
        }
      }
    }

    const netPts = series.map((p) => [x(p.t), yn(p.net)]);
    const d = netPts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ');

    const area = document.createElementNS(NS, 'path');
    area.setAttribute('d', d + ' L' + netPts[netPts.length - 1][0].toFixed(1) + ',' + (H - padB) +
      ' L' + netPts[0][0].toFixed(1) + ',' + (H - padB) + ' Z');
    area.setAttribute('class', 'area');
    area.setAttribute('fill', 'url(#xag)');
    svg.appendChild(area);

    const netLine = document.createElementNS(NS, 'path');
    netLine.setAttribute('d', d); netLine.setAttribute('class', 'line net');
    svg.appendChild(netLine);

    let poolPts = [];
    if (showPool && poolVals.length) {
      poolPts = series.map((p) => [x(p.t), yp(p.pool)]);
      const pd = poolPts.map((p, i) => (i ? 'L' : 'M') + p[0].toFixed(1) + ',' + p[1].toFixed(1)).join(' ');
      const poolLine = document.createElementNS(NS, 'path');
      poolLine.setAttribute('d', pd); poolLine.setAttribute('class', 'line pool');
      svg.appendChild(poolLine);
    }

    const last = netPts[netPts.length - 1];
    const halo = document.createElementNS(NS, 'circle');
    halo.setAttribute('cx', last[0]); halo.setAttribute('cy', last[1]); halo.setAttribute('r', 9);
    halo.setAttribute('class', 'halo');
    const dot = document.createElementNS(NS, 'circle');
    dot.setAttribute('cx', last[0]); dot.setAttribute('cy', last[1]); dot.setAttribute('r', 3.2);
    dot.setAttribute('class', 'live');
    svg.append(halo, dot);
    const anim = document.createElementNS(NS, 'animate');
    anim.setAttribute('attributeName', 'r'); anim.setAttribute('values', '4;10;4');
    anim.setAttribute('dur', '2.4s'); anim.setAttribute('repeatCount', 'indefinite');
    halo.appendChild(anim);

    if (showPool && poolPts.length) {
      const lp = poolPts[poolPts.length - 1];
      const phalo = document.createElementNS(NS, 'circle');
      phalo.setAttribute('cx', lp[0]); phalo.setAttribute('cy', lp[1]); phalo.setAttribute('r', 9);
      phalo.setAttribute('class', 'halo pool');
      const panim = document.createElementNS(NS, 'animate');
      panim.setAttribute('attributeName', 'r'); panim.setAttribute('values', '4;10;4');
      panim.setAttribute('dur', '2.4s'); panim.setAttribute('repeatCount', 'indefinite');
      phalo.appendChild(panim);
      const pdot = document.createElementNS(NS, 'circle');
      pdot.setAttribute('cx', lp[0]); pdot.setAttribute('cy', lp[1]); pdot.setAttribute('r', 3.2);
      pdot.setAttribute('class', 'dot pool');
      svg.append(phalo, pdot);
    }

    const cross = document.createElementNS(NS, 'line');
    cross.setAttribute('y1', padT); cross.setAttribute('y2', H - padB); cross.setAttribute('class', 'cross');
    const hdot = document.createElementNS(NS, 'circle');
    hdot.setAttribute('r', 3); hdot.setAttribute('class', 'dot');
    svg.append(cross, hdot);

    const XT = scrollMode ? 8 : 4;
    for (let i = 0; i <= XT; i++) {
      const t = t0 + (t1 - t0) * i / XT;
      const tx = document.createElementNS(NS, 'text');
      tx.setAttribute('x', Math.min(W - 70, Math.max(padL, x(t))));
      tx.setAttribute('y', H - 6); tx.setAttribute('class', 'axis');
      tx.textContent = hm(t);
      svg.appendChild(tx);
    }

    const tip = $('x-tip');
    const tipV = $('x-tip-v');
    const tipT = $('x-tip-t');
    svg.addEventListener('mousemove', (e) => {
      const r = svg.getBoundingClientRect();
      const px = (e.clientX - r.left) / r.width * W;
      let idx = 0, bd = 1e9;
      for (let i = 0; i < netPts.length; i++) {
        const dd = Math.abs(netPts[i][0] - px);
        if (dd < bd) { bd = dd; idx = i; }
      }
      const p = series[idx];
      const np = netPts[idx];
      cross.setAttribute('x1', np[0]); cross.setAttribute('x2', np[0]); cross.style.opacity = 1;
      hdot.setAttribute('cx', np[0]); hdot.setAttribute('cy', np[1]); hdot.style.opacity = 1;
      if (tip && tipV && tipT) {
        tip.style.opacity = 1;
        tipV.innerHTML = '<span class="tk">' + (EN ? 'Network ' : '全网 ') + '</span>' + fmtHs(p.net) +
          (showPool ? ' <span class="tk">' + (EN ? 'Pool ' : '池子 ') + '</span><span class="pv">' + fmtHs(p.pool) + '</span>' : '');
        tipT.textContent = hm(p.t);
        // Pin the tooltip inside the plot area: keep the left/right axis labels visible
        // and keep it on the opposite side from the hovered point so the latest line is not covered.
        const hostW = host.clientWidth || 1;
        const scOff = scroller ? scroller.scrollLeft : 0;
        const tipW = tip.offsetWidth || 170, tipH = tip.offsetHeight || 40;
        const padLpx = padL / W * hostW;
        const padRpx = padR / W * hostW;
        const minCenter = padLpx + 12 + tipW / 2;
        const maxCenter = hostW - padRpx - 12 - tipW / 2;
        const rightHalf = np[0] > W / 2;
        let lx = rightHalf ? minCenter : maxCenter;
        if (scrollMode) lx = Math.max(8, Math.min(hostW - tipW - 8, np[0] - scOff));
        lx = Math.max(minCenter, Math.min(maxCenter, lx));
        tip.style.left = lx + 'px';
        tip.style.top = (tipH + 24) + 'px';
      }
    });
    svg.addEventListener('mouseleave', () => {
      if (tip) tip.style.opacity = 0;
      cross.style.opacity = 0; hdot.style.opacity = 0;
    });

    if (!scrollMode) {
      host.appendChild(svg);
      host.querySelectorAll('.chart-scroll,.chart-y').forEach((n) => n.remove());
    } else {
      if (!scroller) {
        scroller = document.createElement('div');
        scroller.className = 'chart-scroll';
        host.appendChild(scroller);
      }
      scroller.querySelectorAll('svg').forEach((n) => n.remove());
      scroller.appendChild(svg);

      // 两侧刻度做成固定浮层，滑动时始终可见
      const ticks = [0, 1, 2, 3].map((i) => {
        const f = i / 3;
        return { y: Math.max(yFrac(f), 32), net: fmtAxis(yMin + (yMax - yMin) * f), pool: fmtAxis(pyMin + (pyMax - pyMin) * f) };
      });
      const side = (cls, unitTxt, key) => {
        let el = host.querySelector('.chart-y.' + cls);
        if (!el) { el = document.createElement('div'); el.className = 'chart-y ' + cls; host.appendChild(el); }
        el.innerHTML = '<b>' + unitTxt + '</b>' + ticks.map((t) => '<i style="top:' + t.y.toFixed(1) + 'px">' + t[key] + '</i>').join('');
      };
      side('left', 'H/s', 'net');
      if (showPool) side('right', 'H/s', 'pool');
      else { const r = host.querySelector('.chart-y.right'); if (r) r.remove(); }

      let tries = 0;
      const applyPos = () => {
        const max = Math.max(0, scroller.scrollWidth - scroller.clientWidth);
        const target = prevAtEnd ? max : Math.min(prevLeft, max);
        scroller.scrollLeft = target;
        // CSS 还没生效时赋值会被忽略，重试到真正生效
        if (Math.abs(scroller.scrollLeft - target) > 1 && tries++ < 24) setTimeout(applyPos, 60);
      };
      applyPos(); setTimeout(applyPos, 120); setTimeout(applyPos, 600);
    }

    const nowEl = $('x-chart-net-now');
    if (nowEl) nowEl.textContent = fmtHs(series[series.length - 1].net);
    const poolNowEl = $('x-chart-pool-now');
    if (poolNowEl) poolNowEl.textContent = fmtHs(poolLive || series[series.length - 1].pool || 0);

    const legend = $('x-chart-legend');
    if (legend) {
      legend.innerHTML = '<span><i class="sw net"></i>' + (EN ? 'Network hashrate' : '全网算力') + '</span>' +
        (showPool ? '<span><i class="sw pool"></i>' + (EN ? 'Pool hashrate' : '池子算力') + '</span>' : '') +
        '<span class="right" style="margin-left:auto;color:var(--faint)">' + (EN ? (scrollMode ? 'Last 24h · swipe' : 'Last 24h') : (scrollMode ? '近 24 小时 · 左右滑动' : '近 24 小时')) + '</span>';
    }
  }

  loadHistory();
  setInterval(loadHistory, 60000);
  draw();
})();
