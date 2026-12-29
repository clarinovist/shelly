'use strict';
// Nilai per shift dan waktu berhenti di Laporan produksi; semua angka dari production/ratings.
// Di ringkasan hari hanya chip, waktu berhenti, dan catatan target yang berasal dari sini.
(() => {
  const RATING_NAMES = {excellent:'Excellent', normal:'Normal', poor:'Jelek'};
  const BAND_COLORS = {stop:'#f3cba8', break:'#dfe5e2'};
  const UNOBSERVED_NOTE_MINUTES = 5;
  const GAP_FACTOR = 1.5; // jeda lebih lebar dari ini kali jarak lazim memutus garis
  const TICK_HOURS = {wide:4, phone:6};
  let chart = null, bands = [], requestedDay = '', shownDay = '';
  const written = new Map();

  const clock = ts => date(ts, {day:undefined, month:undefined});
  const range = span => `${clock(span.start)}–${clock(span.end)}`;
  const dayText = (day, options) => new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', ...options}).format(new Date(`${day}T00:00:00+07:00`));
  const isRated = rating => Object.hasOwn(RATING_NAMES, rating ?? '');
  const ratingClass = rating => `rating-${isRated(rating) ? rating : 'none'}`;
  const ratingName = rating => isRated(rating) ? RATING_NAMES[rating] : 'Belum dinilai';
  const chip = rating => `<span class="rating-chip ${ratingClass(rating)}">${ratingName(rating)}</span>`;
  const hasStarted = shift => shift.finished || shift.in_progress;
  const dayHeading = day => `Nilai hari produksi ${dayText(day, {weekday:'long', day:'numeric', month:'long'})}`;

  function duration(minutes) {
    if (minutes == null) return '—';
    const total = Math.round(minutes), hours = Math.floor(total / 60), rest = total % 60;
    if (!hours) return `${rest} mnt`;
    return rest ? `${hours} j ${rest} mnt` : `${hours} j`;
  }

  // Hanya menulis bila berubah, supaya muat ulang 30 detik tidak berkedip atau mereset guliran.
  function setHtml(id, html) {
    if (written.get(id) === html) return;
    $(id).innerHTML = html;
    written.set(id, html);
  }

  function energyNote({kwh_per_kg:value, criteria:{target, limit}}) {
    if (value == null || target == null || limit == null) return '';
    if (value > limit) return `Di atas batas ${num(limit, 3)}`;
    return value <= target ? `Sesuai target ${num(target, 3)}` : `Di atas target ${num(target, 3)}`;
  }

  const perShift = (shifts, value) => shifts.filter(hasStarted)
    .map(shift => `Shift ${shift.shift_number}: ${value(shift)}`).join(' · ');

  // Hijau hanya bila sesuai target, cokelat bila melewati batas, selain itu netral.
  function energyTone({kwh_per_kg:value, criteria:{target, limit}}) {
    if (value == null || target == null || limit == null) return '';
    if (value > limit) return 'is-alert';
    return value <= target ? 'is-good' : '';
  }

  // ready juga false bila meter pabrik belum dipilih, bukan hanya saat target kosong.
  function setupNote({criteria:{target, limit}}) {
    return target == null || limit == null
      ? 'Nilai belum bisa dihitung: admin perlu mengisi target dan batas kWh/kg di Produksi → Pengaturan produksi → Target & nilai shift.'
      : 'Nilai belum bisa dihitung: meter pabrik belum dipilih atau belum tersedia. Admin dapat memilihnya di Pengaturan produksi → Telegram & akses pelapor.';
  }

  function renderSummary(data) {
    $('shift-rating-setup').hidden = data.ready;
    $('shift-rating-setup').textContent = data.ready ? '' : setupNote(data);
    setHtml('shift-rating-day-chip', chip(data.rating));
    $('production-target-note').textContent = energyNote(data);
    $('production-target-note').className = `shift-rating-note ${energyTone(data)}`;
    $('production-stop').textContent = duration(data.stop_minutes);
    $('production-stop-note').textContent = perShift(data.shifts, s => duration(s.stop_minutes));
  }

  function shiftState(shift) {
    if (shift.in_progress) return 'Sedang berjalan';
    if (!shift.finished) return 'Belum dimulai';
    if (shift.status === 'cancelled') return 'Laporan dibatalkan';
    return shift.kg == null ? 'Belum dilaporkan' : '';
  }

  function stopList(shift) {
    if (!hasStarted(shift)) return '';
    if (!shift.stops.length) return '<p class="shift-rating-state">Tidak ada berhenti tercatat.</p>';
    return `<ul class="shift-rating-stops">${shift.stops.map(stop => `<li>${range(stop)} · ${duration(stop.minutes)}</li>`).join('')}</ul>`;
  }

  function shiftCard(shift) {
    const state = shiftState(shift);
    const unobserved = shift.unobserved_minutes >= UNOBSERVED_NOTE_MINUTES
      ? `<p class="shift-rating-state is-alert">${Math.round(shift.unobserved_minutes)} mnt tanpa data meter</p>` : '';
    return `<section class="shift-rating-card"><header><div><h3>Shift ${esc(shift.shift_number)}</h3><p>${range(shift)}</p></div>${chip(shift.rating)}</header>`
      + (state ? `<p class="shift-rating-state">${state}</p>` : '')
      + `<dl><div><dt>Berhenti</dt><dd>${hasStarted(shift) ? duration(shift.stop_minutes) : '—'}</dd></div></dl>${stopList(shift)}${unobserved}</section>`;
  }

  function renderShifts(data) {
    setHtml('shift-rating-shifts', data.shifts.length ? data.shifts.map(shiftCard).join('')
      : '<p class="shift-rating-state">Belum ada shift untuk tanggal ini.</p>');
    const breaks = data.criteria.breaks.map(pair => esc(pair.join('–').replaceAll(':', '.'))).join(' dan ');
    setHtml('shift-rating-breaks', breaks ? `Waktu berhenti tidak termasuk istirahat ${breaks} WIB.` : '');
  }

  function historyCell(shift) {
    if (!shift || shift.kwh_per_kg == null) return '<td><span class="shift-rating-cell is-empty">–<span class="admin-sr-only">Tidak dinilai</span></span></td>';
    const label = isRated(shift.rating) ? `<span>${ratingName(shift.rating)}</span>` : '<span class="admin-sr-only">Belum dinilai</span>';
    return `<td><span class="shift-rating-cell ${ratingClass(shift.rating)}"><strong>${num(shift.kwh_per_kg, 3)}</strong>${label}</span></td>`;
  }

  function renderHistory({history, counts}) {
    const days = [...history].sort((a, b) => a.day.localeCompare(b.day));
    const numbers = [...new Set(days.flatMap(d => d.shifts.map(s => s.shift_number)))].sort((a, b) => a - b);
    setHtml('shift-rating-history-head', `<tr><th scope="col">Shift</th>${days.map(d => `<th scope="col">${dayText(d.day, {day:'numeric', month:'short'})}</th>`).join('')}</tr>`);
    const rows = numbers.map(number => `<tr><th scope="row">Shift ${esc(number)}</th>${days.map(d => historyCell(d.shifts.find(s => s.shift_number === number))).join('')}</tr>`);
    setHtml('shift-rating-history-body', rows.join('') || `<tr><td colspan="${days.length + 1}">Belum ada shift pada rentang ini.</td></tr>`);
    setHtml('shift-rating-counts', Object.keys(RATING_NAMES).map(rating => `<li>${chip(rating)} ${esc(counts[rating])} shift</li>`).join(''));
  }

  function powerSeries(points) {
    const steps = points.slice(1).map((p, i) => p.ts - points[i].ts).sort((a, b) => a - b);
    const usual = steps[Math.floor(steps.length / 2)] || 0;
    return points.flatMap((p, i) => {
      const point = {x:p.ts * 1000, y:p.kw};
      const hasGap = i > 0 && p.ts - points[i - 1].ts > usual * GAP_FACTOR;
      return hasGap ? [{x:(points[i - 1].ts + usual) * 1000, y:null}, point] : [point];
    });
  }

  const shading = {id:'shiftRatingBands', beforeDatasetsDraw({ctx, chartArea:{top, bottom, left, right}, scales:{x}}) {
    ctx.save();
    for (const band of bands) {
      const from = Math.max(left, x.getPixelForValue(band.start * 1000));
      const to = Math.min(right, x.getPixelForValue(band.end * 1000));
      if (to > from) { ctx.fillStyle = band.color; ctx.fillRect(from, top, to - from, bottom - top); }
    }
    ctx.restore();
  }};

  function timeAxis(base, {shifts, points}) {
    const stamps = [...shifts.flatMap(s => [s.start, s.end]), ...points.map(p => p.ts)];
    const min = stamps.length ? Math.min(...stamps) * 1000 : undefined;
    const max = stamps.length ? Math.max(...stamps) * 1000 : undefined;
    const step = (window.matchMedia('(max-width: 767px)').matches ? TICK_HOURS.phone : TICK_HOURS.wide) * 3600000;
    return {...base, type:'linear', min, max,
      // Garis waktu tiap beberapa jam sejak awal shift, bukan angka bulat milidetik.
      afterBuildTicks: axis => { axis.ticks = Array.from({length:Math.floor((axis.max - axis.min) / step) + 1}, (_, i) => ({value:axis.min + i * step})); },
      ticks:{...base.ticks, font:{size:12}, maxTicksLimit:8, callback:value => clock(value / 1000)}};
  }

  function trendOptions(data) {
    const base = chartOptions();
    const tooltip = {...base.plugins.tooltip, callbacks:{title:items => `${clock(items[0].parsed.x / 1000)} WIB`, label:item => `${num(item.parsed.y, 1)} kW`}};
    return {...base, plugins:{...base.plugins, tooltip},
      scales:{x:timeAxis(base.scales.x, data), y:{...base.scales.y, ticks:{...base.scales.y.ticks, font:{size:12}}}}};
  }

  function chartSummary({points, stop_minutes:total}, stops) {
    if (!points.length) return 'Belum ada data daya untuk tanggal ini.';
    if (!stops.length) return 'Tidak ada berhenti tercatat di luar istirahat.';
    return `${stops.length} kali berhenti di luar istirahat, total ${duration(total)}. Rinciannya ada di daftar tiap shift.`;
  }

  function renderChart(data) {
    const stops = data.shifts.flatMap(shift => shift.stops);
    // Istirahat digambar di atas: rentang berhenti bisa melintasinya, padahal menitnya tidak dihitung.
    bands = [...stops.map(span => ({...span, color:BAND_COLORS.stop})), ...data.breaks.map(span => ({...span, color:BAND_COLORS.break}))];
    $('shift-rating-chart-empty').hidden = data.points.length >= 2;
    $('shift-rating-chart-summary').textContent = chartSummary(data, stops);
    if (!window.Chart) throw new Error('Pustaka grafik belum termuat. Silakan muat ulang.');
    const datasets = [{label:'Daya (kW)', data:powerSeries(data.points), borderColor:'#167568', borderWidth:2, pointRadius:0, pointHoverRadius:4, spanGaps:false}];
    const options = trendOptions(data);
    if (!chart) { chart = new Chart($('shift-rating-chart'), {type:'line', data:{datasets}, options, plugins:[shading]}); return; }
    chart.data.datasets = datasets; chart.options = options; chart.update();
  }

  function render(data) {
    const isNewDay = shownDay !== data.day;
    $('shift-rating-error').textContent = '';
    showRatings(true);
    renderSummary(data); renderShifts(data); renderHistory(data); renderChart(data);
    shownDay = data.day;
    // Tanggal terbaru ada di kanan; tampilkan itu dulu pada layar sempit.
    if (isNewDay) $('shift-rating-history').scrollLeft = $('shift-rating-history').scrollWidth;
  }

  // Isi ratings dan panel 14 hari selalu tampil atau tersembunyi bersamaan.
  function showRatings(isShown) {
    $('shift-rating-body').hidden = !isShown;
    $('shift-rating-history-section').hidden = !isShown;
  }

  // Angka laporan di ringkasan tetap; hanya bagian dari ratings yang dikosongkan.
  function clearSummary() {
    $('shift-rating-day-label').textContent = 'Nilai hari produksi';
    setHtml('shift-rating-day-chip', '');
    $('production-stop').textContent = '—';
    ['production-target-note', 'production-stop-note'].forEach(id => { $(id).textContent = ''; });
  }

  function clear() {
    shownDay = '';
    showRatings(false);
    clearSummary();
    $('shift-rating-error').textContent = '';
    $('shift-rating-loading').textContent = '';
  }

  function fail(message) {
    const stale = $('shift-rating-body').hidden ? '' : ' Nilai yang tampil mungkin tidak terkini.';
    $('shift-rating-error').textContent = `Nilai shift gagal dimuat: ${message}${stale}`;
  }

  // isCurrent: penjaga basi yang sama dengan laporan, jadi jawaban lama tidak menimpa tanggal baru.
  async function load(day, isCurrent) {
    if (day !== requestedDay) { clear(); requestedDay = day; $('shift-rating-loading').textContent = 'Memuat nilai shift…'; }
    $('shift-rating-day-label').textContent = dayHeading(day); // Tetap benar walau ratings gagal.
    try {
      const data = await api('production/ratings?' + new URLSearchParams({day}));
      if (isCurrent()) render(data);
    } catch (error) {
      if (isCurrent()) fail(error.message);
    } finally {
      if (isCurrent()) $('shift-rating-loading').textContent = '';
    }
  }

  function reset() {
    if (chart) { chart.destroy(); chart = null; }
    bands = []; requestedDay = ''; written.clear(); clear();
    ['shift-rating-shifts', 'shift-rating-breaks', 'shift-rating-counts',
      'shift-rating-history-head', 'shift-rating-history-body', 'shift-rating-chart-summary'].forEach(id => { $(id).textContent = ''; });
  }

  window.shiftRating = {load, reset};
})();
// Total kg bulan berjalan. Bulannya ditentukan server, terlepas dari tanggal laporan yang dipilih.
(() => {
  let ticket = 0, hasValue = false;
  const amount = kg => kg == null ? '—' : new Intl.NumberFormat('id-ID', {maximumFractionDigits:3}).format(kg);

  function noteFor({kg, expected_shifts:expected, reported_shifts:reported}) {
    const shifts = expected ? `${reported} dari ${expected} shift selesai sudah dilaporkan.` : 'Belum ada shift selesai bulan ini.';
    return kg == null ? `Belum ada laporan produksi bulan ini. ${shifts}` : shifts;
  }

  function show(title, kg, note) {
    $('production-month-title').textContent = title;
    $('production-month-kg').textContent = amount(kg);
    $('production-month-note').textContent = note;
  }

  async function load() {
    const request = ++ticket, user = state.user;
    const isCurrent = () => request === ticket && state.user === user;
    try {
      const data = await api('production/month-total');
      if (!isCurrent()) return;
      show(`Total produksi ${monthName(data.month)}`, data.kg, noteFor(data));
      hasValue = true;
    } catch (error) {
      if (!isCurrent()) return;
      const stale = hasValue ? ' Angka yang tampil mungkin tidak terkini.' : '';
      $('production-month-note').textContent = `Total bulan ini gagal dimuat: ${error.message}${stale}`;
    }
  }

  function reset() {
    ticket++;
    hasValue = false;
    show('Total produksi bulan ini', null, 'Menunggu data…');
  }

  window.monthTotal = {load, reset};
})();
// Rekap per grup: dihitung hanya saat panel dibuka atau rentang diganti, tidak ikut muat ulang 30 detik.
(() => {
  const RATINGS = [['excellent', 'Excellent'], ['normal', 'Normal'], ['poor', 'Jelek']];
  const COLUMNS = 9;
  let ticket = 0, isLoaded = false;
  const amount = (value, digits = 0) => value == null ? '—' : new Intl.NumberFormat('id-ID', {maximumFractionDigits:digits}).format(value);

  function fillRange() {
    if ($('operator-recap-end').value) return;
    const {end} = listWorkspaces.dayRange(1);
    $('operator-recap-start').value = `${end.slice(0, 8)}01`;
    $('operator-recap-end').value = end;
  }

  function groupRow(group) {
    const partial = group.measured_shifts < group.shifts ? `<small>dari ${esc(group.measured_shifts)} shift</small>` : '';
    const mixed = group.operators.length > 1 ? '<small>diisi bersama</small>' : '';
    const scores = RATINGS.map(([key, name]) => `${name} ${esc(group.counts[key])}`).join(' · ');
    return `<tr><th scope="row">${esc(group.operators.join(' + '))}${mixed}</th><td><strong>${num(group.kwh_per_kg, 3)}</strong></td><td>${amount(group.kg, 1)}</td>`
      + `<td>${amount(group.kwh, 1)}${partial}</td><td>${esc(group.shifts)}</td><td>${esc(group.entries)}</td><td>${amount(group.kg_per_shift)}</td>`
      + `<td>${group.stop_minutes_per_shift == null ? '—' : amount(group.stop_minutes_per_shift) + ' mnt'}</td><td>${scores}</td></tr>`;
  }

  function render(data) {
    const reported = data.groups.reduce((total, group) => total + group.shifts, 0);
    $('operator-recap-status').textContent = data.ready
      ? `${data.start_day} – ${data.end_day} · ${reported} shift dilaporkan · ${data.unreported_shifts} shift tanpa laporan`
      : 'Meter pabrik belum dipilih atau belum tersedia.';
    $('operator-recap-body').innerHTML = data.groups.map(groupRow).join('')
      || `<tr><td colspan="${COLUMNS}">Belum ada shift selesai yang dilaporkan pada rentang ini.</td></tr>`;
    $('operator-recap-region').hidden = !data.ready;
    $('operator-recap-export').hidden = !data.groups.length;
  }

  function clear() {
    isLoaded = false;
    $('operator-recap-body').textContent = ''; $('operator-recap-status').textContent = '';
    $('operator-recap-region').hidden = true; $('operator-recap-export').hidden = true;
  }

  async function load() {
    const user = state.user, current = ++ticket;
    const query = new URLSearchParams({start_day:$('operator-recap-start').value, end_day:$('operator-recap-end').value});
    const isCurrent = () => current === ticket && state.user === user;
    clear(); $('operator-recap-status').textContent = 'Memuat rekap…';
    try {
      const data = await api('production/operator-recap?' + query);
      if (!isCurrent()) return;
      render(data); isLoaded = true;
      $('operator-recap-export').href = '/shelly/api/production/operator-recap/export?' + query;
    } catch (error) {
      if (isCurrent()) $('operator-recap-status').textContent = `Rekap gagal dimuat: ${error.message}`;
    }
  }

  function reset() {
    ++ticket; clear();
    $('operator-recap').open = false; $('operator-recap-form').reset();
  }

  $('operator-recap').addEventListener('toggle', () => {
    if (!$('operator-recap').open || isLoaded || !state.user) return;
    fillRange(); load();
  });
  $('operator-recap-form').addEventListener('submit', event => { event.preventDefault(); load(); });
  window.operatorRecap = {reset};
})();
(() => {
  const REPORT_TITLE = 'Produksi per shift';
  const reportDayFormat = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', weekday:'short', day:'numeric', month:'short', year:'numeric'});
  const reportTitle = day => `${REPORT_TITLE} · ${reportDayFormat.format(new Date(`${day}T00:00:00+07:00`))}`;
  let rows = [], workers = [], reporters = [], version = 0, editingOperator = null, reportRequest = 0, owner = '', displayedDay = '';
  const workerTable = adminTables.create('production-worker-list', {
    label:'Operator produksi', columns:['Operator / ID','Status','Aksi'],
    search:w=>`${w.name} ${w.id}`, status:w=>w.active?'active':'inactive', filters:[['active','Aktif'],['inactive','Nonaktif']],
    empty:'Belum ada operator. Gunakan Tambah operator untuk mendaftarkan nama.',
    cells:w=>[`<strong>${esc(w.name)}</strong><small>#${w.id}</small>`, `<span class="badge ${w.active?'live':'neutral'}">${w.active?'Aktif':'Nonaktif'}</span>`, `<div class="admin-row-actions"><button type="button" class="button" data-worker="${w.id}" aria-label="Ubah operator ${esc(w.name)}">Ubah</button><button type="button" class="button danger-button" data-delete-worker="${w.id}" aria-label="Hapus operator ${esc(w.name)}">Hapus</button></div>`],
  });
  const reporterTable = adminTables.create('production-reporter-list', {
    label:'Akun pelapor', columns:['Akun / ID Telegram','Operator terhubung','Akses','Aksi'],
    search:r=>`${r.name} ${r.telegram_id} ${r.operator_name||''}`, status:r=>r.active?'active':'inactive', filters:[['active','Aktif'],['inactive','Nonaktif']],
    empty:'Belum ada akun pelapor. Pendaftaran operator tidak memberikan izin Telegram.',
    cells:r=>[`<strong>${esc(r.name)}</strong><small>ID ${esc(r.telegram_id)}</small>`, `${esc(r.operator_name||'Belum dihubungkan')}${r.operator_id&&(!r.operator_active||r.operator_deleted_at!=null)?'<small>Nonaktif / dihapus · input diblokir</small>':''}`, `<span class="badge ${r.active?'live':'neutral'}">${r.active?'Aktif':'Nonaktif'}</span>`, `<button type="button" class="button" data-reporter="${esc(r.telegram_id)}" aria-label="Ubah akses pelapor ${esc(r.name)}">Ubah</button>`],
  });
  const workerEditor = adminTables.editor('production-worker-editor', {title:'+ Tambah operator',field:'production-worker-name',cancel:'production-worker-reset',reset:()=>{resetWorkerForm();$('production-worker-feedback').textContent='';}});
  const reporterEditor = adminTables.editor('production-reporter-editor', {title:'+ Tambah akun pelapor',field:'production-reporter-id',cancel:'production-reporter-reset',reset:()=>{resetReporterForm();$('production-reporter-feedback').textContent='';}});
  let reporterBusy = false, editingEntry = null, requestKey = null;
  const newRequestKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), b => b.toString(16).padStart(2,'0')).join('');
  const today = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Jakarta', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
  const hourLabel = (stamp) => new Intl.DateTimeFormat('id-ID', { timeZone: 'Asia/Jakarta', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date(stamp * 1000));
  let scheduleRevision = 0, entryRows = [], entryDay = '', entryRequest = 0, saving = false, workerBusy = false;
  const reportQuery = day => new URLSearchParams({day, view: 'shift'});
  const endpoint = () => 'production/report?' + reportQuery($('production-day').value);
  const canWrite = () => ['admin','inventory'].includes(state.user?.role);
  const emptyShiftMessage = () => isAdmin()
    ? 'Belum ada jadwal shift untuk tanggal ini. Buka Pengaturan shift untuk mengatur jadwal, atau pilih tanggal yang sesuai.'
    : 'Belum ada jadwal shift untuk tanggal ini. Hubungi admin atau pilih tanggal yang sesuai.';
  const isAdmin = () => state.user?.role === 'admin';
  $('production-entry-hour').innerHTML = '<option value="">Pilih shift</option>';
  const dayLabel = stamp => new Intl.DateTimeFormat('en-CA', {timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(stamp*1000));
  const scheduleTable = adminTables.create('production-shift-list', {
    label:'Jadwal shift', columns:['Mulai berlaku WIB','Pola','Status'],
    search:s=>`${dayLabel(s.effective_start)} ${hourLabel(s.effective_start)} ${s.shift_count}`, status:s=>s.listStatus,
    filters:[['active','Berlaku saat ini'],['future','Mendatang'],['past','Riwayat']], empty:'Belum ada jadwal shift. Gunakan Tambah jadwal shift.',
    cells:s=>[`${dayLabel(s.effective_start)} ${hourLabel(s.effective_start)}<small>#${s.id}</small>`,`${s.shift_count} shift × ${24/s.shift_count} jam`,s.listStatus==='active'?'Berlaku saat ini':s.listStatus==='future'?'Mendatang':'Riwayat'],
  });
  const periodLabel = row => `Shift ${row.shift_number} · ${hourLabel(row.start)}–${dayLabel(row.end) !== dayLabel(row.start) ? dayLabel(row.end) + ' ' : ''}${hourLabel(row.end)}`;
  const rowKey = row => `shift:${row.start}`;
  const entryRow = () => $('production-entry-day').value === entryDay
    ? entryRows.find(row => rowKey(row) === $('production-entry-hour').value) : null;
  function setEntryPeriods(data, selected = $('production-entry-hour').value) {
    entryRows = data.rows.filter(row => !row.historical); entryDay = data.day;
    const input = $('production-entry-hour');
    const typedDraft = !!version || !!$('production-entry-kg').value || !!$('production-entry-operator').value || !!$('production-reason').value;
    input.innerHTML = '<option value="">Pilih shift</option>' + entryRows.map(r => `<option value="${rowKey(r)}">${esc(periodLabel(r))}${r.in_progress ? ' · berjalan' : !r.finished ? ' · belum dimulai' : ''}</option>`).join('');
    input.value = selected;
    const proposed = entryRows.find(r => r.in_progress && r.can_input) || entryRows.filter(r => r.can_input && !r.version).at(-1);
    if (!input.value && !typedDraft && proposed) input.value = rowKey(proposed);
    if (selected && !input.value && typedDraft) $('production-entry-feedback').textContent = 'Periode sebelumnya tidak tersedia setelah jadwal berubah. Kg tetap di draf; pilih periode secara eksplisit.';
    renderEntryContext();
  }
  async function loadEntryPeriods() {
    const request = ++entryRequest, requestedDay = $('production-entry-day').value;
    if (!requestedDay || !state.user) return;
    try {
      const data = await api('production/report?' + reportQuery(requestedDay));
      if (request !== entryRequest || requestedDay !== $('production-entry-day').value || !state.user) return;
      setEntryPeriods(data);
    } catch(e) { if (request === entryRequest) { entryRows=[]; entryDay=''; renderEntryContext(); $('production-entry-feedback').textContent=e.message; } }
  }
  function setAdminVisibility() {
    document.querySelectorAll('[data-production-write]').forEach(el => { el.hidden = !canWrite(); });
    document.querySelectorAll('[data-production-admin]').forEach(el => { el.hidden = !isAdmin(); });
    $('production-audit-panel').hidden = !canWrite() || !$('production-audit').hasChildNodes();
  }
  function renderWorkerChoices(selected = $('production-entry-operator').value) {
    const input = $('production-entry-operator');
    const options = workers.filter(w => w.active && w.id !== editingOperator?.id);
    input.innerHTML = `<option value="">${version && !editingOperator?.id ? 'Pertahankan: operator belum tercatat (laporan lama)' : 'Pilih operator'}</option>`
      + (editingOperator?.id ? `<option value="${editingOperator.id}">${esc(editingOperator.name)} · tercatat pada laporan</option>` : '')
      + options.map(w => `<option value="${w.id}">${esc(w.name)}</option>`).join('');
    input.value = selected;
    input.required = !version || !!editingOperator?.id;
    $('production-worker-hint').textContent = workers.some(w => w.active)
      ? 'Akun pelapor dicatat terpisah.'
      : 'Belum ada operator aktif. Buka Daftar operator produksi untuk menambahkan atau mengaktifkan nama.';
  }
  function renderEntryContext() {
    const row = entryRow(), context = $('production-entry-context');
    $('production-save').disabled = saving || (!!row && !row.can_input);
    if (!row) {
      $('production-save').disabled = true;
      const missing = entryDay === $('production-entry-day').value && !entryRows.length;
      context.innerHTML = missing
        ? 'Belum ada jadwal pada tanggal ini. <button type="button" class="text-button" data-section-target="production:manage" data-open-disclosure="production-shift-settings">Atur shift →</button>'
        : 'Pilih shift berjalan atau yang sudah selesai.';
      return;
    }
    const quality = row.in_progress ? 'Shift berjalan · hasil sementara. Boleh tambah hasil; rasio menunggu shift selesai.'
      : !row.finished ? 'Shift belum dimulai; belum dapat diisi.'
      : !row.complete ? `Energi parsial (${num(row.covered_seconds / (row.end-row.start)*100, 1)}%); rasio belum tersedia.`
      : row.estimated_seconds ? 'Energi lengkap · alokasi estimasi.' : 'Energi lengkap.';
    const recorded = row.status === 'cancelled' ? 'Dibatalkan · lihat riwayat' : row.kg == null ? 'Belum dilaporkan' : `${num(row.kg, 3)} kg · ${row.entry_count || 0} input aktif`;
    context.innerHTML = `<span>Tercatat: <strong>${recorded}</strong></span><p>${quality}</p>`;
  }
  function resetEntry() {
    version = 0; editingEntry = null; requestKey = newRequestKey(); editingOperator = null; $('production-entry').reset(); renderWorkerChoices('');
    $('production-entry-day').value = $('production-day').value || today();
    $('production-entry-day').disabled = false; $('production-entry-hour').disabled = false;
    entryRows=[]; entryDay='';
    $('production-entry-hour').innerHTML='<option value="">Pilih shift</option>';
    $('production-reason').required = false; $('production-reason').minLength = 0;
    $('production-reason').placeholder = 'Opsional untuk input baru';
    $('production-save').textContent = 'Simpan tambahan';
    $('production-entry-title').textContent = 'Tambah hasil produksi';
    $('production-reason-label').textContent = 'Catatan (opsional)';
    $('production-edit-state').textContent = 'Masukkan tambahan hasil, bukan total shift.';
    $('production-entry-feedback').textContent = '';
    window.productionItems.resetEntry();
    renderEntryContext();
    loadEntryPeriods();
  }
  function editEntry(row, correction = false) {
    if (saving) return;
    row = correction ? row : {...row, version:0, kg:null, items:[], operator_id:null, operator_name:null};
    selectSection('production', 'entry');
    const contextRows = entryRows.some(r => r.start === row.start) ? [...entryRows] : rows.filter(r=>r.day===row.day);
    if (!contextRows.some(r=>r.start===row.start)) contextRows.push({...row,can_input:true,finished:true,kwh:null,cost:null});
    resetEntry(); version = row.version; editingEntry = row.entry_id ?? null;
    editingOperator = version ? {id:row.operator_id, name:row.operator_name} : null;
    renderWorkerChoices(row.operator_id == null ? '' : String(row.operator_id));
    ++entryRequest;
    $('production-entry-day').value = row.day;
    setEntryPeriods({day:row.day,rows:contextRows}, rowKey(row));
    $('production-entry-hour').value = rowKey(row);
    $('production-entry-kg').value = row.kg ?? '';
    window.productionItems.resetEntry(row);
    const periodEditable = !version || editingEntry !== null;
    $('production-entry-day').disabled = !periodEditable; $('production-entry-hour').disabled = !periodEditable;
    $('production-reason').required = !!version; $('production-reason').minLength = version ? 5 : 0;
    $('production-reason').placeholder = version ? 'Wajib saat mengoreksi laporan' : 'Opsional untuk input baru';
    $('production-save').textContent = version ? 'Simpan koreksi' : 'Simpan tambahan';
    $('production-entry-title').textContent = version ? 'Koreksi hasil produksi' : 'Tambah hasil produksi';
    $('production-reason-label').textContent = version ? 'Alasan koreksi (wajib)' : 'Catatan (opsional)';
    $('production-edit-state').textContent = version ? `Koreksi input ${row.record_ref || ''} · versi ${version}. ${periodEditable ? 'Tanggal/shift dapat diperbaiki; nilai dan periode lama tetap di audit.' : 'Periode laporan lama tetap; nilai lama tersimpan di audit.'}` : 'Masukkan tambahan hasil, bukan total shift.';
    renderEntryContext();
    loadEntryPeriods();
    const focus = $('production-entry-operator').value || version ? $('production-entry-kg') : $('production-entry-operator');
    focus.focus({preventScroll:true}); focus.scrollIntoView({block:'center'});
  }
  async function refreshProduction() {
    if (!state.user || !$('production-day').value) return;
    const request = ++reportRequest, user = state.user;
    window.monthTotal.load(); // Tidak ditunggu: kegagalannya hanya tampil di kartu bulan.
    try {
      const data = await api(endpoint());
      if (!isCurrentReport(request, user)) return;
      rows = data.rows;
      displayedDay = data.day;
      $('production-inventory-link').disabled=false;
      const s = data.summary;
      $('production-kg').textContent = s.reported_periods ? num(s.kg, 3) : '—';
      $('production-count').textContent = `${s.reported_periods} shift dilaporkan · ${s.missing_periods} belum diisi${s.cancelled_periods ? ' · '+s.cancelled_periods+' dibatalkan' : ''}${s.in_progress_periods ? ' · '+s.in_progress_periods+' sementara (shift berjalan)' : ''}`;
      const title = $('production-report-title');
      title.textContent = reportTitle(data.day);
      title.dataset.day = data.day;
      $('production-table-region').setAttribute('aria-label', $('production-report-title').textContent);
      const notice = $('production-historical-note');
      notice.textContent = data.historical_notice || '';
      $('production-historical-help').hidden = !notice.textContent;
      const warning = $('production-historical-warning');
      warning.textContent = data.historical_unmapped_inputs ? `${data.historical_unmapped_inputs} input melintasi batas shift dan belum direkap; periksa Riwayat.` : '';
      warning.hidden = !warning.textContent;
      if (!version && $('production-entry-day').value === data.day) setEntryPeriods(data);
      $('production-unit-cost').textContent = money(s.rp_per_kg);
      $('production-intensity').textContent = num(s.kwh_per_kg, 3);
      replaceReportRows(rows.length ? rows.map(r => {
        const quality = r.energy_issue === 'mixed_meters' ? 'Meter berbeda · listrik tidak digabung' : r.in_progress ? 'Shift berjalan · hasil sementara' : !r.finished ? 'Shift belum dimulai' : !r.complete ? `Energi parsial (${num(r.covered_seconds/(r.end-r.start)*100,1)}%)` : r.estimated_seconds ? 'Alokasi estimasi' : 'Energi lengkap';
        const label = periodLabel(r);
        const canAdd = r.can_input;
        const hasHistory = r.historical || r.entry_count || r.status === 'cancelled';
        const actions = canWrite() ? `<td class="production-row-actions" data-label="Aksi">${canAdd ? `<button type="button" class="button" aria-label="Tambah input ${label} WIB" data-production-edit="${r.start}">Tambah input</button>` : ''}${hasHistory ? '<button type="button" class="text-button" data-section-target="production:history">Riwayat input</button>' : canAdd ? '' : '—'}</td>` : '';
        const historical = r.historical ? '<br><button type="button" class="badge neutral production-historical-link" data-historical-help>Rekap historis</button>' : '';
        const secondary = `<details class="production-row-detail"><summary>Detail shift</summary><p>Produktivitas: ${num(r.kg_per_kwh,3)} kg/kWh</p><p>Pelapor awal: ${window.productionReporter.cell(r.reported_by)}</p></details>`;
        return `<tr data-start="${r.start}"><th scope="row">${label}${historical}</th><td data-label="Produk jadi">${r.status === 'cancelled' ? 'Dibatalkan' : r.kg == null ? (r.can_input ? 'Belum dilaporkan' : 'Dicatat per shift') : num(r.kg,3)+' kg'}${r.entry_count ? `<details class="production-item-cell"><summary>${r.entry_count} input aktif</summary>${esc(window.productionItems.itemText(r.items))}</details>` : ''}</td><td class="production-identity" data-label="Operator">${esc(r.operator_name || (r.version ? 'Belum tercatat (laporan lama)' : '—'))}</td><td data-label="kWh pabrik">${num(r.kwh,3)}</td><td data-label="Biaya listrik">${money(r.cost)}</td><td data-label="Rp/kg listrik">${money(r.rp_per_kg)}</td><td data-label="kWh/kg">${num(r.kwh_per_kg,4)}</td><td class="production-quality" data-label="Kualitas"><span class="badge ${r.complete?'neutral':'warning'}">${quality}</span>${secondary}</td>${actions}</tr>`;
      }).join('') : `<tr><td colspan="${canWrite() ? 9 : 8}" class="empty-state"><div class="empty-state-body"><strong>Belum ada shift untuk tanggal ini</strong>${esc(emptyShiftMessage())}${isAdmin() ? '<br><button type="button" class="button" data-section-target="production:manage" data-open-disclosure="production-shift-settings">Atur jadwal shift →</button>' : ''}</div></td></tr>`);
      updateTableHint();
      renderEntryContext();
      $('production-export').href = '/shelly/api/production/export?' + reportQuery(data.day);
      $('production-error').textContent = data.meter ? '' : 'Meter pabrik belum dipilih atau belum tersedia. Admin dapat memilihnya di Telegram & akses pelapor.';
      // Sengaja tidak ditunggu: kegagalan nilai shift hanya tampil di panelnya, laporan tetap utuh.
      window.shiftRating.load(data.day, () => isCurrentReport(request, user));
    } catch(e) {
      if (isCurrentReport(request, user)) $('production-error').textContent = e.message;
    }
  }
  // Muat ulang 30 detik tidak boleh menutup rincian yang sedang dibuka.
  const detailKey = el => `${el.closest('tr')?.dataset.start}:${el.className}`;
  function replaceReportRows(html) {
    const table = $('production-table');
    const opened = new Set(Array.from(table.querySelectorAll('details[open]'), detailKey));
    table.innerHTML = html;
    table.querySelectorAll('details').forEach(el => { if (opened.has(detailKey(el))) el.open = true; });
  }
  function isCurrentReport(request, user) {
    return request === reportRequest && state.user === user;
  }
  function renderWorkers() {
    renderWorkerChoices();
    workerTable.set(workers);
  }
  function renderReporterWorker(selected = $('production-reporter-worker').value) {
    const input = $('production-reporter-worker');
    const linked = reporters.find(r => r.telegram_id === $('production-reporter-id').value)?.operator_id;
    const unavailable = selected && !workers.some(w => w.active && String(w.id) === selected);
    const current = reporters.find(r => String(r.operator_id) === selected);
    input.innerHTML = '<option value="">Belum dihubungkan</option>'
      + (unavailable && String(linked) === selected ? `<option value="${Number(selected)}">${esc(current?.operator_name || 'Operator')} · nonaktif / dihapus</option>` : '')
      + workers.filter(w => w.active).map(w => `<option value="${w.id}">${esc(w.name)} · #${w.id}</option>`).join('');
    input.value = selected;
  }
  function renderBotFailures(count) {
    const warning = $('production-bot-failed');
    warning.textContent = count > 0 ? `${count} pesan bot gagal terkirim dalam 7 hari terakhir. Periksa Riwayat sebelum mengetik ulang input.` : '';
    warning.hidden = !warning.textContent;
  }
  async function loadConfig() {
    const requestedUser = state.user;
    const d = await api('production/config');
    if (!canWrite() || state.user !== requestedUser) return;
    workers = d.workers; renderWorkers();
    window.productionItems.setCatalog(d.items || [], d.items_required);
    if (!isAdmin()) return;
    reporters = d.reporters; renderReporterWorker();
    scheduleRevision = d.shift_schedules.at(-1)?.id || 0;
    const now=Date.now()/1000, active=d.shift_schedules.filter(s=>s.effective_start<=now).at(-1), next=d.shift_schedules.find(s=>s.effective_start>now);
    $('production-shift-current').textContent=`Saat ini: ${active?`${active.shift_count} shift × ${24/active.shift_count} jam, mulai ${hourLabel(active.effective_start)} WIB`:'Belum ada jadwal aktif'}. Berikutnya: ${next?`${dayLabel(next.effective_start)} ${hourLabel(next.effective_start)} WIB`:'Belum dijadwalkan'}.`;
    scheduleTable.set([...d.shift_schedules].reverse().map(s=>({...s,listStatus:s.id===active?.id?'active':s.effective_start>now?'future':'past'})));
    $('production-device').innerHTML = '<option value="">Otomatis jika hanya satu meter</option>'+d.devices.map(v=>`<option value="${esc(v.id)}">${esc(v.model)} · …${esc(v.id.slice(-6))}</option>`).join('');
    $('production-device').value=d.device;
    $('production-receiver-enabled').checked=!!d.enabled;
    $('production-bot-status').textContent = !d.token_configured ? 'Bot token belum diisi di Pengaturan. Penerimaan Telegram belum aktif.' : !d.enabled ? 'Penerima nonaktif. Daftarkan operator dan akun pelapor, lalu aktifkan bila siap.' : d.error || `Penerima aktif. Koneksi terakhir: ${date(d.last_success)} WIB.`;
    renderBotFailures(d.outbox_failed || 0);
    reporterTable.set(reporters);
  }
  window.productionPage = {
    editRecord(record) {
      if (!canWrite() || !record.schedule_id) return;
      editEntry({...record,day:record.operational_day,end:record.period_end,kg:record.grams/1000,kind:'shift'},true);
    },
    async open() {
      if (owner !== state.user?.username) { owner=state.user?.username||''; $('production-day').value=today(); resetEntry(); }
      setAdminVisibility();
      $('production-day').max=today();$('production-entry-day').max=today();
      if (canWrite()) { try { await loadConfig(); } catch(e) { $('production-error').textContent=e.message; } }
    },
    async refresh() {
      await refreshProduction();
      if (document.querySelector('.section-button[data-section-target="production:history"]').getAttribute('aria-pressed') === 'true') {
        await window.productionItems.refreshHistory();
      }
    },
    reset() {
      $('production-inventory-link').disabled=true;
      owner=''; rows=[]; workers=[]; reporters=[]; version=0; displayedDay=''; entryRows=[]; entryDay=''; ++entryRequest; $('production-shift-form').reset(); scheduleTable.reset(); $('production-shift-current').textContent=''; $('production-shift-editor').open=false; $('production-shift-feedback').textContent=''; $('production-shift-settings').open=false; scheduleRevision=0;
      window.productionItems.reset();
      window.shiftRating.reset();
      window.operatorRecap.reset();
      window.monthTotal.reset();
      ['production-kg', 'production-intensity', 'production-unit-cost'].forEach(id => { $(id).textContent = '—'; });
      $('production-count').textContent = 'Menunggu laporan';
      renderBotFailures(0); resetEntry(); $('production-table').textContent=''; $('production-historical-note').textContent=''; $('production-historical-help').hidden=true; $('production-historical-help').open=false; $('production-historical-warning').hidden=true; $('production-historical-warning').textContent='';
      resetWorkerForm(); resetReporterForm(); workerEditor.close(false); reporterEditor.close(false);
      workerTable.reset(); reporterTable.reset();
      $('production-worker-feedback').textContent=''; $('production-reporter-feedback').textContent='';
      $('production-workers-panel').open=false; $('production-audit').textContent='';
      $('production-audit-period').textContent='Pilih Audit pada periode yang ingin diperiksa.';
      $('production-audit-panel').open=false; $('production-audit-panel').hidden=true; $('production-settings').open=false;
      setAdminVisibility();
    }
  };
  document.querySelectorAll('[data-goods-catalog]').forEach(button=>button.addEventListener('click',()=>goPage('inventory',{catalog:true})));
  $('production-inventory-link').addEventListener('click',()=>{
    if(displayedDay)goPage('inventory',{day:displayedDay});
  });
  function updateTableHint() {
    const region = $('production-table-region'), hint = $('production-table-hint');
    const directions = [];
    if (region.scrollWidth > region.clientWidth + 1) directions.push('Geser untuk kolom lain');
    if (region.scrollHeight > region.clientHeight + 1) directions.push('Gulir untuk shift lain');
    hint.textContent = directions.join(' · ');
    hint.hidden = !directions.length;
  }
  new ResizeObserver(updateTableHint).observe($('production-table-region'));
  $('production-day').addEventListener('change', refreshProduction);
  $('production-filter').addEventListener('submit',e=>{
    e.preventDefault();
    if (!version && !$('production-entry-operator').value && !$('production-entry-kg').value && !$('production-reason').value) resetEntry();
    refreshProduction();
  });
  $('production-reset').addEventListener('click',resetEntry);
  ['production-entry-day', 'production-entry-hour'].forEach(id => $(id).addEventListener('change', () => {
    $('production-entry-feedback').textContent = '';
    if (id==='production-entry-day') loadEntryPeriods();
    renderEntryContext();
  }));
  $('page-production').addEventListener('click',async e=>{
    if(e.target.closest('[data-historical-help]')){
      $('production-calculation-help').open=true;$('production-historical-help').open=true;
      $('production-historical-help').querySelector('summary').focus();
      $('production-historical-help').scrollIntoView({block:'nearest'});
    }
    const edit=e.target.closest('[data-production-edit]'), audit=e.target.closest('[data-production-audit]');
    if(edit){
      const sourceRows = edit.closest('#production-entry-context') ? entryRows : rows;
      const r=sourceRows.find(r=>r.start===Number(edit.dataset.productionEdit)); if(!r)return;
      editEntry(r);
    }
    if(audit){
      try{
        const data=await api('production/audit?start='+audit.dataset.productionAudit);
        $('production-audit').innerHTML=data.map(r=>`<div><strong>Versi ${r.version}${r.after_status === 'cancelled' ? ' · Dibatalkan' : ''}</strong> · ${date(r.created)} WIB<p>${r.before_grams==null?'Input awal':num(r.before_grams/1000,3)+' kg'} → ${num(r.after_grams/1000,3)} kg</p><p>Operator: ${esc(r.before_operator_name || 'Belum tercatat')} → ${esc(r.after_operator_name || 'Belum tercatat')}</p><p>${esc(window.productionItems.itemText(JSON.parse(r.before_items || '[]')))} → ${esc(window.productionItems.itemText(JSON.parse(r.after_items || '[]')))}</p><p>Dicatat / diubah oleh ${esc(r.actor)} · ${esc(r.reason||'Input baru')}</p></div>`).join('');
        const row = rows.find(row => row.start === Number(audit.dataset.productionAudit));
        $('production-audit-period').textContent = row ? `${displayedDay} · ${periodLabel(row)} WIB` : 'Riwayat laporan terpilih';
        selectSection('production', 'report');
        $('production-audit-panel').hidden = !canWrite();
        $('production-audit-panel').open = true;
        $('production-audit').focus({preventScroll:true});
        $('production-audit-panel').scrollIntoView({block:'start'});
      }catch(err){toast(err.message,true);}
    }
  });
  $('production-entry').addEventListener('submit',async e=>{
    e.preventDefault();
    if (saving) return;
    const selectedOperator = $('production-entry-operator').selectedOptions[0]?.textContent || 'Belum tercatat';
    const selectedPeriod = entryRow();
    if (!$('production-entry-hour').value) { toast('Pilih periode secara eksplisit.',true); return; }
    if (!selectedPeriod || selectedPeriod.kind !== 'shift') { toast('Pilih periode shift yang valid.',true); return; }
    let itemPayload;
    try { itemPayload = window.productionItems.payload(); }
    catch(error) { $('production-entry-feedback').textContent=error.message; return; }
    if(!confirm(`Simpan ${version?'koreksi input':'TAMBAHAN hasil (bukan total berjalan)'} untuk operator ${selectedOperator}: ${itemPayload.kg} kg produk jadi${itemPayload.items ? ' ('+itemPayload.items.length+' item)' : ''}, ${$('production-entry-day').value}, ${periodLabel(selectedPeriod)} WIB?`))return;
    saving=true; $('production-save').disabled=true; $('production-reset').disabled=true;
    const user = state.user;
    try{
      const savedDay = $('production-entry-day').value, savedHour = $('production-entry-hour').value;
      const period = {shift_number:selectedPeriod.shift_number,schedule_id:selectedPeriod.schedule_id};
      const common = {...itemPayload,operator_id:$('production-entry-operator').value ? Number($('production-entry-operator').value) : null,expected_version:version,reason:$('production-reason').value};
      const path = editingEntry !== null ? `production/shifts/entries/${editingEntry}` : version ? 'production/shifts/records' : 'production/shifts/entries';
      const body = editingEntry !== null ? {day:savedDay,...period,...common} : {day:savedDay,...period,...common,...(!version ? {request_key:requestKey} : {})};
      const receipt = await api(path,{method:editingEntry !== null ? 'PUT' : 'POST',body:JSON.stringify(body)});
      if (state.user !== user) return;
      $('production-day').value=savedDay; resetEntry();
      $('production-entry-day').value=savedDay; $('production-entry-hour').value=savedHour;
      await refreshProduction();
      await loadEntryPeriods();
      if (state.user !== user) return;
      $('production-entry-hour').value=savedHour;
      renderEntryContext();
      $('production-entry-feedback').textContent=receipt.status === 'cancelled'
        ? 'Pengiriman ini sudah tercatat tetapi inputnya telah dibatalkan. Tidak ditambahkan ulang; periksa Riwayat.'
        : `Input ${receipt.id ? '#'+receipt.id+' · ' : ''}${num(receipt.grams/1000,3)} kg untuk ${savedDay}, ${periodLabel(selectedPeriod)} WIB tersimpan beserta audit.`;
      toast(receipt.status === 'cancelled' ? 'Input sudah dibatalkan; tidak ditambahkan ulang.' : 'Laporan produksi tersimpan.');
    }catch(err){if(state.user===user){$('production-entry-feedback').textContent=err.message+' Jika koneksi terputus, coba Simpan kembali tanpa mengubah draf atau periksa Riwayat dahulu.';toast(err.message,true);}}
    finally{saving=false; $('production-reset').disabled=false; renderEntryContext();}
  });
  function previewShift() {
    const value=$('production-shift-time').value, count=Number($('production-shift-count').value);
    if (!value) { $('production-shift-preview').textContent='Isi jam mulai untuk melihat pratinjau.'; return; }
    const [h,m]=value.split(':').map(Number), start=h*60+m, duration=1440/count;
    const label=minutes=>`${String(Math.floor(minutes/60)%24).padStart(2,'0')}:${String(minutes%60).padStart(2,'0')}${minutes>=1440?' (+1 hari)':''}`;
    $('production-shift-preview').textContent=Array.from({length:count},(_,i)=>`Shift ${i+1}: ${label(start+i*duration)}–${label(start+(i+1)*duration)} WIB`).join('\n');
  }
  ['production-shift-count','production-shift-time'].forEach(id=>$(id).addEventListener('change',previewShift));
  $('production-shift-form').addEventListener('submit',async e=>{
    e.preventDefault();
    if (!confirm(`Simpan jadwal mulai ${$('production-shift-day').value}, ${$('production-shift-time').value} WIB?\n${$('production-shift-preview').textContent}\nJadwal dan laporan lama tidak ditimpa.`)) return;
    $('production-shift-save').disabled=true;
    try {
      await api('production/shifts/schedules',{method:'POST',body:JSON.stringify({day:$('production-shift-day').value,start_time:$('production-shift-time').value,shift_count:Number($('production-shift-count').value),expected_revision:scheduleRevision})});
      await loadConfig(); await refreshProduction(); await loadEntryPeriods();
      $('production-shift-feedback').textContent='Jadwal tersimpan. Telegram mengikuti jadwal saat mulai berlaku; laporan lama dipertahankan.';
      $('production-shift-editor').open=false;
      $('production-shift-editor').querySelector('summary').focus({preventScroll:true});
    } catch(err) { $('production-shift-feedback').textContent=err.message; }
    finally { $('production-shift-save').disabled=false; }
  });
  $('production-config-form').addEventListener('submit',async e=>{
    e.preventDefault();const b=e.target.querySelector('button');b.disabled=true;
    try{await api('production/config',{method:'PUT',body:JSON.stringify({enabled:$('production-receiver-enabled').checked,device:$('production-device').value})});await loadConfig();toast('Konfigurasi penerima tersimpan.');}
    catch(err){toast(err.message,true);}finally{b.disabled=false;}
  });
  function resetWorkerForm() {
    $('production-worker-form').reset();
    // Hidden input .value also updates its default; form.reset() cannot clear it.
    $('production-worker-id').value='';
  }
  function resetReporterForm() {
    $('production-reporter-form').reset(); renderReporterWorker('');
  }
  $('production-worker-form').addEventListener('submit', async e => {
    e.preventDefault(); if(workerBusy)return;
    const b=$('production-worker-save'),user=state.user; b.disabled=true;workerBusy=true;workerEditor.busy(true);
    try {
      await api('production/workers', {method:'PUT',body:JSON.stringify({id:$('production-worker-id').value ? Number($('production-worker-id').value) : null,name:$('production-worker-name').value.trim(),active:$('production-worker-active').checked})});
      if(state.user!==user)return;
      resetWorkerForm(); await loadConfig();
      if(state.user!==user)return;
      workerEditor.close();
      $('production-worker-feedback').textContent='Operator tersimpan. Tidak ada izin Telegram yang ditambahkan.'; toast('Operator tersimpan.');
    } catch(err) { if(state.user===user){$('production-worker-feedback').textContent=err.message; toast(err.message,true);} }
    finally { b.disabled=false; workerBusy=false; workerEditor.busy(false); }
  });
  $('production-worker-list').addEventListener('click', async e => {
    if(!isAdmin() || workerBusy)return;
    const remove=e.target.closest('[data-delete-worker]');
    if(remove){
      const worker=workers.find(w=>w.id===Number(remove.dataset.deleteWorker));if(!worker)return;
      if(!confirm(`Delete operator “${worker.name}” (ID ${worker.id})?\nOperator akan dihapus dari daftar dan pilihan laporan baru. Riwayat laporan dan akses akun pelapor Telegram tidak berubah. Tindakan ini tidak dapat dibatalkan.`))return;
      workerBusy=true;remove.disabled=true;const user=state.user;
      try{
        await api(`production/workers/${worker.id}`,{method:'DELETE',body:JSON.stringify({expected_updated:worker.updated})});
        if(state.user!==user)return;
        if($('production-worker-id').value===String(worker.id)){resetWorkerForm();workerEditor.close(false);}
        await loadConfig();
        if(state.user!==user)return;
        $('production-worker-feedback').textContent=`Operator “${worker.name}” dihapus. Riwayat dan akses pelapor tetap tersimpan.`;
        workerTable.focus();toast('Operator dihapus.');
      }catch(error){if(state.user===user){$('production-worker-feedback').textContent=error.message;toast(error.message,true);}}
      finally{workerBusy=false;remove.disabled=false;}
      return;
    }
    const b=e.target.closest('[data-worker]'); if(!b)return;
    const w=workers.find(w=>w.id===Number(b.dataset.worker)); if(!w)return;
    $('production-worker-id').value=w.id; $('production-worker-name').value=w.name; $('production-worker-active').checked=!!w.active;
    $('production-worker-feedback').textContent='Mengubah operator. Riwayat laporan tetap memakai nama saat dicatat.';
    workerEditor.open('Ubah operator');
  });
  $('production-reporter-form').addEventListener('submit',async e=>{
    e.preventDefault();if(reporterBusy)return;
    const b=e.target.querySelector('[type="submit"]'),user=state.user;b.disabled=true;reporterBusy=true;reporterEditor.busy(true);
    try {
      await api('production/reporters',{method:'PUT',body:JSON.stringify({telegram_id:$('production-reporter-id').value.trim(),name:$('production-reporter-name').value.trim(),active:$('production-reporter-active').checked,operator_id:$('production-reporter-worker').value ? Number($('production-reporter-worker').value) : null})});
      if(state.user!==user)return;
      resetReporterForm();await loadConfig();if(state.user!==user)return;
      reporterEditor.close();$('production-reporter-feedback').textContent='Akses dan hubungan operator tersimpan. Akun tanpa operator aktif belum bisa mengisi laporan.';toast('Pelapor tersimpan.');
    }catch(err){if(state.user===user){$('production-reporter-feedback').textContent=err.message;toast(err.message,true);}}
    finally{b.disabled=false;reporterBusy=false;reporterEditor.busy(false);}
  });
  $('production-reporter-list').addEventListener('click',e=>{
    if(!isAdmin()||reporterBusy)return;
    const b=e.target.closest('[data-reporter]');if(!b)return;
    const reporter=reporters.find(r=>r.telegram_id===b.dataset.reporter);if(!reporter)return;
    $('production-reporter-id').value=reporter.telegram_id;$('production-reporter-name').value=reporter.name;$('production-reporter-active').checked=!!reporter.active;
    renderReporterWorker(reporter.operator_id == null ? '' : String(reporter.operator_id));
    $('production-reporter-feedback').textContent='';reporterEditor.open('Ubah akun pelapor');
  });
})();
