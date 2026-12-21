'use strict';
(() => {
  const PAGE_SIZE = 10;
  function create(id, {label, columns, cells, search, status, filters, empty}) {
    const root = document.getElementById(id);
    let rows = [], page = 0;
    root.className = 'admin-list';
    root.innerHTML = `<div class="admin-list-tools"><div><label for="${id}-search">Cari ${esc(label.toLowerCase())}</label><input id="${id}-search" type="search" maxlength="100" placeholder="Nama atau ID" autocomplete="off"></div><div><label for="${id}-filter">Status</label><select id="${id}-filter"><option value="">Semua status</option>${filters.map(([key,text]) => `<option value="${esc(key)}">${esc(text)}</option>`).join('')}</select></div><button id="${id}-clear" class="button" type="button">Reset filter</button></div>
      <p id="${id}-hint" class="form-help">Maksimal 10 baris per halaman. Geser tabel untuk kolom lainnya.</p>
      <div class="admin-list-scroll" role="region" aria-label="${esc(label)}" aria-describedby="${id}-hint" tabindex="0"><table><caption class="admin-sr-only">${esc(label)}</caption><thead><tr>${columns.map(text => `<th scope="col">${esc(text)}</th>`).join('')}</tr></thead><tbody></tbody></table></div>
      <div class="admin-list-pages"><span id="${id}-count" role="status" aria-live="polite"></span><div><button id="${id}-prev" type="button" class="button" aria-label="Halaman sebelumnya: ${esc(label)}">← Sebelumnya</button><button id="${id}-next" type="button" class="button" aria-label="Halaman berikutnya: ${esc(label)}">Berikutnya →</button></div></div>`;
    const input = $(id+'-search'), filter = $(id+'-filter'), previous = $(id+'-prev'), next = $(id+'-next');
    function render() {
      const query = input.value.trim().toLocaleLowerCase('id');
      const filtered = rows.filter(row => (!filter.value || status(row) === filter.value)
        && String(search(row)).toLocaleLowerCase('id').includes(query));
      const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
      page = Math.min(page, pages-1);
      const visible = filtered.slice(page*PAGE_SIZE, (page+1)*PAGE_SIZE);
      root.querySelector('tbody').innerHTML = visible.length ? visible.map(row => `<tr>${cells(row).map((cell,i) => i===0 ? `<th scope="row">${cell}</th>` : `<td>${cell}</td>`).join('')}</tr>`).join('')
        : `<tr><td colspan="${columns.length}" class="empty-state"><div class="empty-state-body">${esc(rows.length ? 'Tidak ada hasil yang cocok. Ubah pencarian atau reset filter.' : empty)}</div></td></tr>`;
      $(id+'-count').textContent = `${filtered.length ? page*PAGE_SIZE+1 : 0}–${Math.min((page+1)*PAGE_SIZE, filtered.length)} dari ${filtered.length}${filtered.length!==rows.length ? ` (${rows.length} total)` : ''} · Halaman ${page+1}/${pages}`;
      const focused = document.activeElement, pageControls=previous.parentElement;
      previous.disabled = page===0; next.disabled = page+1>=pages;
      if (pages===1 && pageControls.contains(focused)) input.focus({preventScroll:true});
      pageControls.hidden=pages===1;
      if (pages>1 && ((focused===previous && previous.disabled) || (focused===next && next.disabled))) {
        (previous.disabled ? next.disabled ? input : next : previous).focus({preventScroll:true});
      }
    }
    input.addEventListener('input', () => { page=0; render(); });
    filter.addEventListener('change', () => { page=0; render(); });
    $(id+'-clear').addEventListener('click', () => { input.value=''; filter.value=''; page=0; render(); input.focus(); });
    previous.addEventListener('click', () => { if(page>0){page--; render();} });
    next.addEventListener('click', () => { if(!next.disabled){page++; render();} });
    render();
    return {
      set(nextRows) { rows=nextRows; render(); },
      reset() { rows=[]; page=0; input.value=''; filter.value=''; render(); },
      focus() { input.focus({preventScroll:true}); input.scrollIntoView({block:'center'}); },
    };
  }
  function editor(id, {title, field, cancel, reset}) {
    const details = $(id), summary = details.querySelector('summary');
    let busy = false;
    summary.textContent = title;
    summary.addEventListener('click', event => { if(busy)event.preventDefault(); });
    details.addEventListener('toggle', () => {
      if(details.open && document.activeElement===summary) $(field).focus({preventScroll:true});
    });
    const api = {
      open(text) { if(busy)return; summary.textContent=text; details.open=true; $(field).focus({preventScroll:true}); details.scrollIntoView({block:'center'}); },
      close(focus=true) { details.open=false; summary.textContent=title; if(focus){summary.focus({preventScroll:true}); summary.scrollIntoView({block:'center'});} },
      busy(value) { busy=value; $(cancel).disabled=value; summary.setAttribute('aria-disabled', String(value)); },
    };
    $(cancel).addEventListener('click', () => { if(!busy){reset(); api.close();} });
    return api;
  }
  window.adminTables = {create, editor};
})();
