'use strict';
(() => {
  const calendar = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta',day:'2-digit',month:'short',year:'numeric'});
  const clock = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta',hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  // Display only: API timestamps, operational dates and CSV values are unchanged.
  window.productionPeriod = (start, end) => {
    const first = new Date(start * 1000), last = new Date(end * 1000);
    const firstDay = calendar.format(first), lastDay = calendar.format(last);
    const sameDay = firstDay === lastDay;
    const primary = sameDay ? firstDay : `${firstDay}, ${clock.format(first)}`;
    const secondary = sameDay ? `${clock.format(first)}–${clock.format(last)}` : `→ ${lastDay}, ${clock.format(last)}`;
    return {primary, secondary, text:`${primary}${sameDay ? ' · ' : ' '}${secondary}`};
  };
})();
