'use strict';
(() => {
  // Move existing nodes, never clone forms: ownership, IDs and drafts stay intact.
  const ownerSection = $('owners-panel').parentElement;
  $('settings-form').before(ownerSection);
  const receiver = $('production-receiver-panel');
  receiver.parentElement.append(receiver);
  const graph = $('daily-chart').closest('article');
  const graphDetails = document.createElement('details');
  graphDetails.className = 'panel list-filters';
  const graphSummary = document.createElement('summary');
  graphSummary.textContent = 'Lihat grafik konsumsi harian';
  graph.before(graphDetails); graphDetails.append(graphSummary, graph);
  const energyTable = document.querySelector('.history-table');
  graphDetails.before(energyTable);

  function pager(ids, onChange, {limit = 25, sizes = [10,25,50], label = 'laporan', hideSinglePage = false} = {}) {
    let value = {offset:0, total:0, limit}, busy = false;
    for (const id of ids) {
      $(id).className = 'list-pagination';
      $(id).innerHTML = `<span data-count role="status"></span><div><label for="${id}-size">Per halaman</label><select id="${id}-size" aria-label="Jumlah ${label} per halaman">${sizes.map(n=>`<option value="${n}">${n}</option>`).join('')}</select><button class="button" type="button" data-prev aria-label="Halaman sebelumnya ${label}">←</button><button class="button" type="button" data-next aria-label="Halaman berikutnya ${label}">→</button></div>`;
      $(id).querySelector('select').addEventListener('change', event => {
        if (!busy) onChange({offset:0,limit:Number(event.target.value)});
      });
      $(id).querySelector('[data-prev]').addEventListener('click',()=>{if(!busy)onChange({offset:Math.max(0,value.offset-value.limit),limit:value.limit});});
      $(id).querySelector('[data-next]').addEventListener('click',()=>{if(!busy&&value.offset+value.limit<value.total)onChange({offset:value.offset+value.limit,limit:value.limit});});
    }
    function update(next = value, loading = false) {
      value = next; busy = loading;
      for (const id of ids) {
        const root = $(id);
        root.querySelector('[data-count]').textContent = `${value.total ? value.offset+1 : 0}–${Math.min(value.offset+value.limit,value.total)} dari ${value.total} ${label} · Halaman ${Math.floor(value.offset/value.limit)+1}/${Math.max(1,Math.ceil(value.total/value.limit))}`;
        root.querySelector('select').value = value.limit;
        root.querySelector('select').disabled = busy;
        const controls=root.querySelector(':scope > div'), previous=root.querySelector('[data-prev]'), nextButton=root.querySelector('[data-next]');
        previous.disabled = busy || value.offset === 0;
        nextButton.disabled = busy || value.offset+value.limit >= value.total;
        const singlePage=hideSinglePage&&value.total<=value.limit;
        if(singlePage&&controls.contains(document.activeElement)) {
          const count=root.querySelector('[data-count]');count.tabIndex=-1;count.focus({preventScroll:true});
        }
        controls.hidden=singlePage;
        if(!busy && !singlePage && [previous,nextButton].includes(document.activeElement) && document.activeElement.disabled) {
          (previous.disabled ? nextButton.disabled ? root.querySelector('select') : nextButton : previous).focus({preventScroll:true});
        }
      }
    }
    update();
    return {update};
  }
  function dayRange(days) {
    const today = new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());
    const start = new Date(today+'T00:00:00Z'); start.setUTCDate(start.getUTCDate()-days+1);
    return {start:start.toISOString().slice(0,10),end:today};
  }
  function returnFocus(trigger, fallback) {
    const target = trigger?.isConnected && trigger.checkVisibility() ? trigger : fallback;
    if (target?.checkVisibility()) target.focus({preventScroll:true});
  }
  function observeHorizontalScrolls(root) {
    let sequence=0;
    const updates=new Map();
    function setup(region) {
      if(updates.has(region))return updates.get(region)();
      const cue=document.createElement('p');
      cue.id=`horizontal-scroll-cue-${++sequence}`;cue.className='horizontal-scroll-cue';cue.hidden=true;
      region.before(cue);region.classList.add('horizontal-scroll-region');
      const described=(region.getAttribute('aria-describedby')||'').split(/\s+/).filter(Boolean);
      if(!described.includes(cue.id))region.setAttribute('aria-describedby',[...described,cue.id].join(' '));
      const update=()=>{
        if(!region.isConnected)return;
        const overflow=region.scrollWidth>region.clientWidth+2;
        const start=region.scrollLeft<=2,end=region.scrollLeft+region.clientWidth>=region.scrollWidth-2;
        region.classList.toggle('is-scrollable',overflow);region.classList.toggle('scroll-start',start);region.classList.toggle('scroll-end',end);
        cue.hidden=!overflow;
        const message=start&&!end?'↔ Geser tabel ke samping untuk kolom lainnya':end&&!start?'← Geser kembali untuk kolom sebelumnya':'← Geser tabel ke kiri atau kanan →';
        if(cue.textContent!==message)cue.textContent=message;
      };
      updates.set(region,update);region.addEventListener('scroll',update,{passive:true});update();
    }
    function enhance(){root.querySelectorAll('.table-scroll,.admin-list-scroll').forEach(setup);updates.forEach((update,region)=>region.isConnected?update():updates.delete(region));}
    const observer=new MutationObserver(enhance);observer.observe(root,{childList:true,subtree:true});enhance();
    return enhance;
  }
  window.listWorkspaces = {pager, dayRange, returnFocus, observeHorizontalScrolls};
})();
