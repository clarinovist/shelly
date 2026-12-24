'use strict';
(() => {
  const view = { period: '24h', device: '', chart: null };
  let requestSerial = 0;
  const degrees = (v) => v == null ? '—' : num(v, 1);
  const age = (seconds) => seconds == null ? 'belum ada data' : seconds < 90 ? `${Math.round(seconds)} detik lalu` : seconds < 5400 ? `${Math.round(seconds / 60)} menit lalu` : date(Date.now() / 1000 - seconds);

  function deviceBadge(d) {
    if (d.age_seconds == null) return '<span class="badge neutral">Belum ada data</span>';
    return d.stale ? '<span class="badge warning">Data lama · perangkat offline?</span>' : '<span class="badge live">Terhubung</span>';
  }

  function runBadge(u, stale) {
    if (stale || u.run == null) return '<span class="badge neutral">Status —</span>';
    return u.run === 0 ? '<span class="badge live">RUN</span>' : '<span class="badge neutral">STOP</span>';
  }

  function unitCard(u, d) {
    // An old reading must never look current: stale devices show a dash and the last value in text.
    const failed = !d.stale && u.pv == null;
    const note = d.stale ? (u.last_good ? `Terakhir terbaca ${degrees(u.pv)} °C, ${date(u.last_good)} WIB` : 'Belum pernah terbaca')
      : failed ? 'Gagal membaca pengontrol (periksa kabel RS-485 dan ID unit).' : 'Suhu aktual (PV)';
    const shown = d.stale ? '—' : degrees(u.pv);
    // Heater current only appears once a CT is wired and the controller reports it.
    const current = !d.stale && u.current_a != null ? `<p class="metric-bottom">Arus heater (CT): <strong>${degrees(u.current_a)} A</strong></p>` : '';
    return `<article class="metric-card thermo-unit${failed || d.stale ? ' is-unreliable' : ''}">
      <div class="metric-label">UNIT ${esc(u.unit)} · ${runBadge(u, d.stale)}</div>
      <div class="metric-value"><span>${shown}</span><small>°C</small></div>
      <p class="metric-bottom">${esc(note)}</p>
      <p class="metric-bottom">Target (SV): <strong>${d.stale ? '—' : degrees(u.sv)} °C</strong></p>${current}</article>`;
  }

  function deviceBlock(d) {
    const name = d.label ? `${d.label} · ${d.id}` : d.id;
    const meta = [`Data ${age(d.age_seconds)}`, d.rssi != null ? `Wi-Fi ${d.rssi} dBm` : ''].filter(Boolean).join(' · ');
    const units = d.units.length ? d.units.map((u) => unitCard(u, d)).join('') : '<p class="muted">Menunggu kiriman data pertama dari perangkat.</p>';
    return `<section class="thermo-device" aria-label="${esc(name)}"><div class="section-actions"><div><h2>${esc(name)}</h2><p class="muted">${esc(meta)}</p></div>${deviceBadge(d)}</div><div class="metrics-grid thermo-grid">${units}</div></section>`;
  }

  function renderDashboard(data) {
    const devices = data.devices;
    $('thermo-devices').innerHTML = devices.map(deviceBlock).join('');
    $('thermo-status').textContent = devices.length
      ? `Data dianggap lama bila tidak diperbarui lebih dari ${data.offline_seconds} detik. Halaman ini hanya untuk melihat; suhu target diubah langsung di pengontrol.`
      : 'Belum ada perangkat suhu aktif.' + (state.user.role === 'admin' ? ' Daftarkan perangkat di bagian bawah halaman ini.' : ' Minta admin mendaftarkan perangkat.');
    const select = $('thermo-device');
    const ids = devices.map((d) => d.id);
    if (select.dataset.ids !== ids.join(',')) {
      select.innerHTML = devices.map((d) => `<option value="${esc(d.id)}">${esc(d.label || d.id)}</option>`).join('');
      select.dataset.ids = ids.join(',');
    }
    if (!ids.includes(view.device)) view.device = (devices.find((d) => !d.stale) || devices.find((d) => d.age_seconds != null) || devices[0] || {}).id || '';
    select.value = view.device;
    const many = devices.length > 1;
    select.hidden = !many; $('thermo-device-label').hidden = !many;
    $('thermo-chart-panel').hidden = !devices.length;
  }

  function renderChart(history) {
    if (!window.Chart) return;
    const series = history.units;
    const palette = { 1: '#167568', 2: '#b77837' };
    const datasets = [];
    for (const unit of Object.keys(series)) {
      for (const [key, label, dash] of [['pv', 'PV', []], ['sv', 'SV', [6, 4]]]) {
        const points = series[unit].map((p) => ({ x: p.ts * 1000, y: p[key] }));
        // Break the line over gaps instead of drawing across missing data.
        const data = points.flatMap((p, i) => i && p.x - points[i - 1].x > history.bucket_seconds * 1500
          ? [{ x: points[i - 1].x + history.bucket_seconds * 1000, y: null }, p] : [p]);
        datasets.push({ label: `Unit ${unit} ${label}`, data, borderColor: palette[unit], backgroundColor: palette[unit], borderDash: dash,
          borderWidth: key === 'pv' ? 2.2 : 1.6, pointRadius: 0, tension: .25, spanGaps: false });
      }
    }
    $('thermo-chart-empty').hidden = datasets.some((d) => d.data.length >= 2);
    const options = chartOptions();
    options.scales.y.beginAtZero = false;
    options.scales.x.type = 'linear';
    options.scales.x.ticks.callback = (v) => new Intl.DateTimeFormat('id-ID', { timeZone: 'Asia/Jakarta', ...(view.period === '24h' ? { hour: '2-digit', minute: '2-digit' } : { day: '2-digit', month: 'short' }) }).format(new Date(v));
    options.plugins.tooltip.callbacks = { title: (items) => date(items[0].parsed.x / 1000) + ' WIB', label: (item) => `${item.dataset.label}: ${degrees(item.parsed.y)} °C` };
    if (view.chart) { view.chart.data.datasets = datasets; view.chart.options = options; view.chart.update(); }
    else view.chart = new Chart($('thermo-chart'), { type: 'line', data: { datasets }, options });
  }

  function renderAdminList(list) {
    $('thermo-admin-list').innerHTML = list.length ? list.map((d) => `<div class="thermo-admin-row" data-id="${esc(d.id)}">
      <div><strong>${esc(d.label || d.id)}</strong><p class="muted">${esc(d.id)} · ${d.active ? 'aktif' : 'nonaktif'} · data ${esc(age(d.last_seen == null ? null : Date.now() / 1000 - d.last_seen))}</p></div>
      <div class="production-actions"><button class="button" type="button" data-thermo-rotate>Ganti token</button><button class="button" type="button" data-thermo-active="${d.active ? 0 : 1}">${d.active ? 'Nonaktifkan' : 'Aktifkan'}</button></div></div>`).join('')
      : '<p class="muted">Belum ada perangkat terdaftar.</p>';
  }

  function showToken(title, token) {
    $('thermo-token-title').textContent = title; $('thermo-token-value').value = token; $('thermo-token').hidden = false;
    $('thermo-token-value').focus(); $('thermo-token-value').select();
  }

  function hideToken() { $('thermo-token-value').value = ''; $('thermo-token').hidden = true; }

  async function refresh() {
    // Only the newest request may draw: a slow 7-day answer must not replace a later 24-hour one.
    const serial = ++requestSerial, isLatest = () => serial === requestSerial;
    const admin = state.user?.role === 'admin';
    $('thermo-admin').hidden = !admin;
    const dashboard = await api('thermo/dashboard');
    if (state.page !== 'thermo' || !isLatest()) return;
    renderDashboard(dashboard);
    const requests = [];
    if (view.device) requests.push(api(`thermo/history?period=${view.period}&device=${encodeURIComponent(view.device)}`).then((history) => { if (isLatest()) renderChart(history); }));
    if (admin) requests.push(api('thermo/devices').then((r) => { if (isLatest()) renderAdminList(r.devices); }));
    await Promise.all(requests);
  }

  async function guarded(action) {
    try { await action(); await refresh(); } catch (e) { toast(e.message, true); }
  }

  $('thermo-form').addEventListener('submit', (event) => {
    event.preventDefault();
    guarded(async () => {
      const r = await api('thermo/devices', { method: 'POST', body: JSON.stringify({ id: $('thermo-id').value.trim(), label: $('thermo-label').value.trim() }) });
      $('thermo-form').reset(); $('thermo-add').open = false;
      showToken(`Token untuk ${r.id}`, r.token);
    });
  });
  $('thermo-token-close').addEventListener('click', hideToken);
  $('thermo-admin-list').addEventListener('click', (event) => {
    const row = event.target.closest('[data-id]');
    if (!row) return;
    const id = row.dataset.id;
    if (event.target.closest('[data-thermo-rotate]')) {
      if (!confirm(`Ganti token ${id}? Token lama langsung berhenti berlaku dan ESP32 perlu diperbarui.`)) return;
      guarded(async () => { const r = await api(`thermo/devices/${encodeURIComponent(id)}/token`, { method: 'POST' }); showToken(`Token baru untuk ${r.id}`, r.token); });
    }
    const toggle = event.target.closest('[data-thermo-active]');
    if (toggle) guarded(() => api(`thermo/devices/${encodeURIComponent(id)}/active`, { method: 'POST', body: JSON.stringify({ active: toggle.dataset.thermoActive === '1' }) }));
  });
  document.querySelectorAll('[data-thermo-period]').forEach((button) => button.addEventListener('click', () => {
    view.period = button.dataset.thermoPeriod;
    document.querySelectorAll('[data-thermo-period]').forEach((b) => { b.classList.toggle('selected', b === button); b.setAttribute('aria-pressed', String(b === button)); });
    refresh().catch((e) => toast(e.message, true));
  }));
  $('thermo-device').addEventListener('change', () => { view.device = $('thermo-device').value; refresh().catch((e) => toast(e.message, true)); });

  window.thermoPage = { open: hideToken, refresh };
})();
