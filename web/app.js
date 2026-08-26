'use strict';

const REFRESH_MS = 60000;
const STATE_RANK = { STALE: 0, NO_DATA: 1, STOPPED: 2, SAILING: 3 };
const STATE_COLOR = { SAILING: '#0f7a4a', STOPPED: '#a25a06', STALE: '#b3261e', NO_DATA: '#9aa3af' };

let DATA = null;
let timer = null;
let sortKey = 'service';
let sortAsc = true;

const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, text) => {
  const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  if (text != null) n.textContent = text;
  return n;
};

/* ------------------------------------------------------------------ store */
const store = {
  get(k, d) { try { const v = localStorage.getItem('fleet.' + k); return v === null ? d : v; } catch { return d; } },
  set(k, v) { try { localStorage.setItem('fleet.' + k, v); } catch { /* 사생활 모드 등 */ } },
};

/* ------------------------------------------------------------------ fetch */
async function load() {
  try {
    const res = await fetch('/api/fleet', { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    DATA = await res.json();
    render();
  } catch (err) {
    banner('error', '현황판 서버에 연결하지 못했습니다: ' + err.message, 'python src/server.py 실행 확인');
  }
}

function banner(level, msg, fix) {
  const b = $('banner');
  b.className = 'banner ' + level;
  $('banner-msg').textContent = msg;
  let f = b.querySelector('.fix');
  if (fix) {
    if (!f) { f = document.createElement('span'); f.className = 'fix'; b.appendChild(f); }
    f.textContent = fix;
  } else if (f) f.remove();
}

/* ----------------------------------------------------------------- render */
function render() {
  if (!DATA) return;
  $('stamp').textContent = DATA.generated_at_kst;

  const ribbon = $('demo-ribbon');
  if (DATA.demo) { ribbon.removeAttribute('hidden'); document.title = '[데모] 선대 현황판'; }
  else ribbon.setAttribute('hidden', '');

  const c = DATA.collector;
  banner(c.level, c.message, c.level === 'ok' ? '' : 'python src/collector.py');

  const s = DATA.summary;
  $('c-total').textContent = s.total;
  $('c-sailing').textContent = s.sailing;
  $('c-stopped').textContent = s.stopped;
  $('c-stale').textContent = s.stale;
  $('c-nodata').textContent = s.no_data;

  buildServiceOptions();
  const rows = filtered();
  renderTable(rows);
  renderMap(rows);
  syncTiles();
}

function buildServiceOptions() {
  const sel = $('f-service');
  const services = [...new Set(DATA.vessels.map((v) => v.service).filter(Boolean))].sort();
  const current = sel.value;
  if (sel.dataset.built === services.join('|')) return;
  sel.dataset.built = services.join('|');
  sel.innerHTML = '<option value="">전체 항로</option>' +
    services.map((x) => `<option value="${esc(x)}">${esc(x)}</option>`).join('');
  sel.value = current;
}

function filtered() {
  const q = $('q').value.trim().toLowerCase();
  const svc = $('f-service').value;
  const oper = $('f-oper').value;
  const st = $('f-state').value;

  let rows = DATA.vessels.filter((v) => {
    if (svc && v.service !== svc) return false;
    if (oper && v.operator_type !== oper) return false;
    if (st && v.state !== st) return false;
    if (q) {
      const hay = [v.vessel_name, v.ais_name, v.mmsi, v.imo, v.destination, v.location, v.service]
        .join(' ').toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const dir = sortAsc ? 1 : -1;
  rows.sort((a, b) => {
    let x = a[sortKey], y = b[sortKey];
    if (sortKey === 'state') { x = STATE_RANK[a.state]; y = STATE_RANK[b.state]; }
    if (x === null || x === undefined || x === '') x = sortAsc ? Infinity : -Infinity;
    if (y === null || y === undefined || y === '') y = sortAsc ? Infinity : -Infinity;
    if (typeof x === 'number' && typeof y === 'number') return (x - y) * dir;
    return String(x).localeCompare(String(y), 'ko') * dir;
  });
  return rows;
}

function renderTable(rows) {
  const tbody = $('rows');
  tbody.innerHTML = '';
  $('count').textContent = `${rows.length} / ${DATA.vessels.length}척`;

  const empty = $('empty');
  if (!rows.length) {
    empty.hidden = false;
    empty.innerHTML = DATA.vessels.length
      ? '조건에 맞는 선박이 없습니다.'
      : '선대 목록이 비어 있습니다. <code>config/fleet.csv</code> 에 선박을 입력하세요.';
    return;
  }
  empty.hidden = true;

  const frag = document.createDocumentFragment();
  for (const v of rows) {
    const tr = document.createElement('tr');
    if (v.state === 'NO_DATA') tr.className = 'dim';
    tr.innerHTML = `
      <td>
        <div class="vname">${esc(v.vessel_name)}</div>
        <div class="vsub">${esc(v.mmsi)}${v.imo ? ' · IMO ' + esc(v.imo) : ''}</div>
      </td>
      <td>${v.service ? `<span class="tag">${esc(v.service)}</span>` : '<span class="sub">-</span>'}</td>
      <td><span class="sub">${esc(v.operator_label)}</span></td>
      <td>
        <span class="chip ${v.state}">${esc(v.state_label)}</span>
        ${v.duration_label ? `<div class="sub">${esc(v.duration_label)}</div>` : ''}
      </td>
      <td>
        ${esc(v.location)}
        ${v.nav_status_ko && v.nav_status_ko !== '-' ? `<div class="sub">AIS 신고: ${esc(v.nav_status_ko)}</div>` : ''}
      </td>
      <td class="num">${v.sog == null ? '-' : v.sog.toFixed(1) + ' kn'}</td>
      <td>${v.destination ? esc(v.destination) : '<span class="sub">미기입</span>'}</td>
      <td>${v.eta_kst ? esc(v.eta_kst) : '<span class="sub">미기입</span>'}</td>
      <td>
        ${esc(v.last_seen_ago)}
        ${v.last_seen_kst ? `<div class="sub">${esc(v.last_seen_kst)}</div>` : ''}
      </td>`;
    frag.appendChild(tr);
  }
  tbody.appendChild(frag);
}

/* -------------------------------------------------------------------- map */
function renderMap(rows) {
  const svg = $('map');
  svg.innerHTML = '';
  const W = 1200, H = 620, PAD = 40;

  const pts = rows.filter((v) => v.lat != null && v.lon != null);
  if (!pts.length) {
    svg.appendChild(el('text', {
      x: W / 2, y: H / 2, 'text-anchor': 'middle',
      fill: 'currentColor', 'font-size': 15, opacity: .55,
    }, '표시할 위치 데이터가 없습니다.'));
    return;
  }

  // ---- 범위 계산 (여백 15%, 최소 폭 6도)
  let latMin = Math.min(...pts.map((p) => p.lat)), latMax = Math.max(...pts.map((p) => p.lat));
  let lonMin = Math.min(...pts.map((p) => p.lon)), lonMax = Math.max(...pts.map((p) => p.lon));
  const padLat = Math.max((latMax - latMin) * 0.15, 3);
  const padLon = Math.max((lonMax - lonMin) * 0.15, 3);
  latMin -= padLat; latMax += padLat; lonMin -= padLon; lonMax += padLon;

  const midLat = (latMin + latMax) / 2, midLon = (lonMin + lonMax) / 2;
  const kx = Math.max(0.2, Math.cos(midLat * Math.PI / 180));
  const scale = Math.min((W - PAD * 2) / ((lonMax - lonMin) * kx), (H - PAD * 2) / (latMax - latMin));
  const cx = W / 2, cy = H / 2;
  const px = (lon) => cx + (lon - midLon) * kx * scale;
  const py = (lat) => cy - (lat - midLat) * scale;

  // ---- 경위도 격자
  const span = latMax - latMin;
  const step = span > 40 ? 10 : span > 16 ? 5 : span > 6 ? 2 : 1;
  const g = el('g', { stroke: 'currentColor', 'stroke-width': .5, opacity: .12 });
  for (let la = Math.ceil(latMin / step) * step; la <= latMax; la += step) {
    g.appendChild(el('line', { x1: PAD / 2, y1: py(la), x2: W - PAD / 2, y2: py(la) }));
  }
  for (let lo = Math.ceil(lonMin / step) * step; lo <= lonMax; lo += step) {
    g.appendChild(el('line', { x1: px(lo), y1: PAD / 2, x2: px(lo), y2: H - PAD / 2 }));
  }
  svg.appendChild(g);

  const labelBoxes = [];
  const fits = (x, y, w, h) => {
    if (x < 2 || y < 2 || x + w > W - 2 || y + h > H - 2) return false;
    return !labelBoxes.some((b) => x < b.x + b.w && x + w > b.x && y < b.y + b.h && y + h > b.y);
  };
  const place = (x, y, text, size) => {
    const w = text.length * size * 0.62, h = size + 3;
    for (const [dx, dy, anchor] of [[8, 4, 'start'], [-8 - w, 4, 'start'], [-w / 2, -8, 'start'], [-w / 2, 16, 'start']]) {
      if (fits(x + dx, y + dy - h + 3, w, h)) {
        labelBoxes.push({ x: x + dx, y: y + dy - h + 3, w, h });
        return { x: x + dx, y: y + dy, anchor };
      }
    }
    return null;
  };

  // ---- 선박 라벨 자리를 먼저 잡는다 (항만보다 선박이 중요하므로 우선권을 준다)
  const gv = el('g');
  for (const v of pts) {
    const x = px(v.lon), y = py(v.lat);
    const color = STATE_COLOR[v.state] || '#9aa3af';
    const node = el('g', { style: 'cursor:pointer' });
    node.appendChild(el('title', {},
      `${v.vessel_name}\n${v.state_label} · ${v.location}\n속도 ${v.sog == null ? '-' : v.sog.toFixed(1) + 'kn'}` +
      `\n신고 목적지 ${v.destination || '미기입'}\n최종 수신 ${v.last_seen_ago}`));

    if (v.state === 'SAILING' && v.cog != null) {
      node.appendChild(el('path', {
        d: 'M 0,-9 L 6,8 L 0,4.5 L -6,8 Z',
        fill: color, stroke: '#fff', 'stroke-width': 1.2,
        transform: `translate(${x},${y}) rotate(${v.cog})`,
      }));
    } else {
      node.appendChild(el('circle', { cx: x, cy: y, r: 6, fill: color, stroke: '#fff', 'stroke-width': 1.4 }));
    }

    const pos = place(x, y, v.vessel_name, 12.5);
    if (pos) node.appendChild(el('text', {
      x: pos.x, y: pos.y, 'text-anchor': pos.anchor, fill: color,
      'font-size': 12.5, 'font-weight': 700, 'font-family': 'sans-serif',
      // var() 는 SVG 표현 속성에서 동작하지 않으므로 style 로 넣는다
      style: 'stroke:var(--card); stroke-width:3px; paint-order:stroke',
    }, v.vessel_name));

    node.addEventListener('click', () => { $('q').value = v.vessel_name; render(); });
    gv.appendChild(node);
  }

  // ---- 항만 (선박이 잡고 남은 자리에만, 가까운 것부터)
  const inView = (DATA.ports || []).filter((p) =>
    p.lat > latMin && p.lat < latMax && p.lon > lonMin && p.lon < lonMax);
  inView.forEach((p) => {
    p._d = Math.min(...pts.map((v) =>
      Math.hypot((v.lat - p.lat), (v.lon - p.lon) * kx)));
  });
  inView.sort((a, b) => a._d - b._d);

  const gp = el('g');
  inView.forEach((p, i) => {
    const x = px(p.lon), y = py(p.lat);
    gp.appendChild(el('rect', { x: x - 2.5, y: y - 2.5, width: 5, height: 5, fill: '#9aa3af', opacity: .8 }));
    if (i < 30) {
      const pos = place(x, y, p.name, 11);
      if (pos) gp.appendChild(el('text', {
        x: pos.x, y: pos.y, 'text-anchor': pos.anchor, fill: '#9aa3af',
        'font-size': 11, 'font-family': 'sans-serif',
      }, p.name));
    }
  });

  svg.appendChild(gp);   // 항만이 아래, 선박이 위
  svg.appendChild(gv);
}

/* ----------------------------------------------------------------- events */
function syncTiles() {
  const st = $('f-state').value;
  document.querySelectorAll('.tile').forEach((t) => {
    const f = t.dataset.filter;
    t.classList.toggle('active', f === st || (f === 'ALL' && !st));
  });
}

function saveFilters() {
  ['q', 'f-service', 'f-oper', 'f-state'].forEach((k) => store.set(k, $(k).value));
}

function restoreFilters() {
  ['q', 'f-service', 'f-oper', 'f-state'].forEach((k) => { $(k).value = store.get(k, ''); });
  sortKey = store.get('sortKey', 'service');
  sortAsc = store.get('sortAsc', '1') === '1';
}

function setupEvents() {
  ['q', 'f-service', 'f-oper', 'f-state'].forEach((k) => {
    $(k).addEventListener('input', () => { saveFilters(); render(); });
  });

  $('reset').addEventListener('click', () => {
    ['q', 'f-service', 'f-oper', 'f-state'].forEach((k) => { $(k).value = ''; });
    saveFilters(); render();
  });

  document.querySelectorAll('.tile').forEach((t) => {
    t.addEventListener('click', () => {
      const f = t.dataset.filter;
      $('f-state').value = f === 'ALL' ? '' : f;
      saveFilters(); render();
    });
  });

  document.querySelectorAll('th[data-sort]').forEach((th) => {
    th.addEventListener('click', () => {
      const k = th.dataset.sort;
      if (sortKey === k) sortAsc = !sortAsc; else { sortKey = k; sortAsc = true; }
      store.set('sortKey', sortKey); store.set('sortAsc', sortAsc ? '1' : '0');
      markSort(); render();
    });
  });

  $('refresh').addEventListener('click', load);

  $('auto').addEventListener('change', (e) => {
    if (timer) { clearInterval(timer); timer = null; }
    if (e.target.checked) timer = setInterval(load, REFRESH_MS);
    store.set('auto', e.target.checked ? '1' : '0');
  });

  $('map-toggle').addEventListener('click', () => {
    const body = $('map-body');
    const hidden = body.hasAttribute('hidden');
    if (hidden) { body.removeAttribute('hidden'); $('map-toggle').textContent = '접기'; }
    else { body.setAttribute('hidden', ''); $('map-toggle').textContent = '펼치기'; }
    store.set('map', hidden ? '1' : '0');
  });
}

function markSort() {
  document.querySelectorAll('th[data-sort]').forEach((th) => {
    const old = th.querySelector('.arrow');
    if (old) old.remove();
    if (th.dataset.sort === sortKey) {
      const s = document.createElement('span');
      s.className = 'arrow';
      s.textContent = sortAsc ? '▲' : '▼';
      th.appendChild(s);
    }
  });
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g,
    (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

/* -------------------------------------------------------------------- init */
restoreFilters();
setupEvents();
markSort();

if (store.get('map', '1') === '0') {
  $('map-body').setAttribute('hidden', '');
  $('map-toggle').textContent = '펼치기';
}
const autoOn = store.get('auto', '1') === '1';
$('auto').checked = autoOn;
if (autoOn) timer = setInterval(load, REFRESH_MS);

load();
