'use strict';
(() => {
  let catalog = [], original = [], lines = [], editing = false, enabled = false, serial = 0;
  let catalogRequired = false;
  const itemText = items => items?.length ? items.map(item => `${item.item_name}: ${num(item.grams / 1000, 3)} kg`).join(' · ') : 'Item belum tercatat';
  function parseGrams(value) {
    if (!/^\d{1,7}(?:[.,]\d{1,3})?$/.test(value)) return null;
    const [whole, fraction = ''] = value.replace(',', '.').split('.');
    const grams = Number(whole) * 1000 + Number(fraction.padEnd(3, '0'));
    return grams <= 1000000000 ? grams : null;
  }
  function updateTotal() {
    if (!enabled) return;
    const grams = lines.map(line => parseGrams(line.kg));
    const total = grams.every(g => g !== null) ? grams.reduce((a,b) => a+b, 0) : null;
    $('production-entry-kg').value = total === null ? '' : String(total/1000);
  }
  function renderLines() {
    $('production-item-entry').hidden = !enabled;
    $('production-item-legacy-note').hidden = enabled;
    $('production-item-enable').hidden = enabled || !catalog.some(item => item.active);
    $('production-item-enable').textContent = editing ? 'Lengkapi rincian item laporan lama →' : 'Gunakan rincian item →';
    $('production-entry-kg').readOnly = enabled;
    $('production-kg-label').textContent = enabled ? 'Total input (kg)' : editing ? 'Produk baik terkoreksi (kg)' : 'Tambahan produk baik (kg)';
    $('production-quantity-hint').textContent = enabled ? 'Dijumlahkan otomatis dari item.' : 'Desimal boleh koma atau titik; tanpa pemisah ribuan.';
    $('production-line-add').disabled = lines.length >= 20;
    $('production-item-lines').innerHTML = lines.map((line,index) => {
      const options = catalog.filter(item => item.active && !original.some(prior => prior.item_id === item.id));
      return `<div class="production-item-line"><div><label for="item-choice-${line.key}">Item ${index+1}</label><select id="item-choice-${line.key}" data-line-index="${index}" data-line-field="item_id" required><option value="">Pilih item</option>${original.map(prior => `<option value="${prior.item_id}">${esc(prior.item_name)} · tercatat</option>`).join('')}${options.map(item => `<option value="${item.id}">${esc(item.name)}</option>`).join('')}</select></div><div><label for="item-kg-${line.key}">${editing ? 'Hasil terkoreksi (kg)' : 'Tambahan (kg)'}</label><input id="item-kg-${line.key}" data-line-index="${index}" data-line-field="kg" inputmode="decimal" maxlength="20" required placeholder="Contoh: 800,5" value="${esc(line.kg)}"></div><button class="button" type="button" data-remove-line="${index}" aria-label="Hapus item ${index+1} dari draf">Hapus</button></div>`;
    }).join('');
    lines.forEach((line,index) => { document.querySelector(`[data-line-index="${index}"][data-line-field="item_id"]`).value = line.item_id; });
    updateTotal();
  }
  function resetEntry(row = null) {
    original = row?.items || []; editing = !!row?.version;
    enabled = original.length > 0 || (!editing && catalogRequired);
    lines = original.map(item => ({key:++serial,item_id:String(item.item_id),kg:String(item.grams/1000)}));
    if (enabled && !lines.length) lines.push({key:++serial,item_id:'',kg:''});
    renderLines();
  }
  function payload() {
    if (!enabled) return {kg:$('production-entry-kg').value};
    if (!lines.length) throw new Error('Tambahkan setidaknya satu item.');
    const seen = new Set(); let total = 0;
    const items = lines.map(line => {
      const id = Number(line.item_id), grams = parseGrams(line.kg);
      if (!id || seen.has(id)) throw new Error('Pilih item yang berbeda untuk setiap baris.');
      if (grams === null) throw new Error('Kg item harus 0–1.000.000 tanpa pemisah ribuan, maksimal 3 desimal.');
      seen.add(id); total += grams;
      return {item_id:id,kg:line.kg};
    });
    if (total > 1000000000) throw new Error('Total hasil maksimal 1.000.000 kg per laporan.');
    return {items,kg:String(total/1000)};
  }
  function setCatalog(next, required = catalogRequired || next.length > 0) {
    catalog = next; catalogRequired = required;
    // Loading/refresh must never rewrite a typed scalar or multi-item draft.
    if (!editing && !lines.length && !$('production-entry-kg').value) resetEntry();
    else renderLines();
  }
  $('production-item-lines').addEventListener('input', event => {
    const field = event.target.closest('[data-line-index]'); if (!field) return;
    lines[Number(field.dataset.lineIndex)][field.dataset.lineField] = field.value;
    updateTotal();
  });
  $('production-item-lines').addEventListener('click', event => {
    const button = event.target.closest('[data-remove-line]'); if (!button) return;
    const index = Number(button.dataset.removeLine); lines.splice(index,1); renderLines();
    const focus = $('production-item-lines').querySelector('select') || $('production-line-add'); focus.focus();
  });
  $('production-line-add').addEventListener('click', () => {
    if (lines.length >= 20) return;
    lines.push({key:++serial,item_id:'',kg:''}); renderLines();
    document.getElementById(`item-choice-${lines.at(-1).key}`).focus();
  });
  $('production-item-enable').addEventListener('click', () => { enabled=true; lines=[{key:++serial,item_id:'',kg:''}];renderLines(); });
  window.productionItems={setCatalog,resetEntry,payload,itemText,
    refreshHistory:()=>window.productionHistory?.refresh(), openHistory:()=>window.productionHistory?.open(),
    reset(){
      catalog=[];catalogRequired=false;window.productionHistory?.reset();
      resetEntry();
    }
  };
})();
