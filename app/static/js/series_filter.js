/*
 * series_filter.js - files that stack several sites / sensors, e.g.
 *
 *   Site | SensorCategory | SensorID | Date | Time | Timezone | Timestamp (UTC) | Day/Night | AHU 1 (channel 0)
 *
 * Step 2 gets one dropdown per column that splits the file (Site, SensorCategory, SensorID):
 * each analysis - and every report, listing, export and history save made from it -
 * uses only the readings of the chosen site, sensor category and sensor, never a mix.
 * The choice is sent as "filters": {"Site": "...", "SensorCategory": "...", "SensorID": "..."}
 * with every request that carries value_column. SensorID gets a dropdown (one sensor or
 * All sensors) when it names sensors; a per-reading ID column is only shown.
 * "All sites" (value "__all__") keeps every site: the server analyses each site on its
 * own and joins the results (the listing then has a Site filter).
 * Files without these columns see nothing new.
 */
(function () {
  'use strict';
  if (window.TAL_seriesFilters) return;

  const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const ALL = '__all__';
  let groups = [], combos = [], choice = {}, box = null, lastKey = '';
  const isId = (col) => /^sensor[\s_-]*id$/i.test(String(col).trim());
  const allLabel = (col) => (/^site/i.test(col) ? 'All sites' : isId(col) ? 'All sensors' : `All (${col})`);

  function token() { try { return currentToken; } catch (e) { return null; } }   // app.js

  // the dropdown box, under the Timestamp / Value columns of step 2
  function ensureBox() {
    if (box) return box;
    const panel = document.getElementById('columnsPanel');
    if (!panel) return null;
    box = document.createElement('div');
    box.id = 'seriesFilter';
    box.hidden = true;
    const first = panel.querySelector('.controls');
    if (first) first.after(box); else panel.appendChild(box);
    return box;
  }

  // rows matching the choices made in the dropdowns before column i
  function matching(i) {
    return combos.filter((c) => groups.slice(0, i).every((g) => !choice[g.column] || choice[g.column] === ALL || c.values[g.column] === choice[g.column]));
  }

  function render() {
    const b = ensureBox();
    if (!b) return;
    if (!groups.length) { b.hidden = true; b.innerHTML = ''; return; }
    const sites = groups[0] ? groups[0].values.length : 0;
    const several = combos.length > 1;
    b.hidden = false;
    b.innerHTML = `
      <div class="group-title" style="margin-top:6px">Site and sensor</div>
      <div class="controls" style="grid-template-columns:repeat(auto-fill,minmax(340px,1fr))">${groups.map((g, i) => {
        const avail = matching(i);
        const vals = [...new Map(avail.map((c) => [c.values[g.column], 0])).keys()];
        if (vals.length > 1) vals.unshift(ALL);                        // "All sites"
        if (!vals.includes(choice[g.column])) choice[g.column] = vals[0];      // several: All sites first
        const count = (v) => avail.filter((c) => v === ALL || c.values[g.column] === v).reduce((n, c) => n + c.count, 0);
        const label = (v) => (v === ALL ? allLabel(g.column) : v);
        return `<div><label for="sf_${i}">${esc(g.column)}</label>
          <select id="sf_${i}" data-col="${esc(g.column)}" style="width:100%"${vals.length < 2 ? ' disabled' : ''}>
          ${vals.map((v) => `<option value="${esc(v)}"${v === choice[g.column] ? ' selected' : ''}>${esc(label(v))} (${count(v).toLocaleString()} rows)</option>`).join('')}
          </select></div>`;
      }).join('')}</div>
      <p class="muted" style="margin-top:-8px">${!several ? 'Every row of this file belongs to this site and sensor.'
        : Object.values(choice).includes(ALL)
          ? 'All chosen: each site / sensor is analysed on its own (its own limits and extremes) and the results are shown together. Save to history saves one run per sensor.'
          : `This file holds ${combos.length} site / sensor combinations${sites > 1 ? ` across ${sites} sites` : ''} - choose one, or All to see them together.`}</p>`;
    b.querySelectorAll('select[data-col]').forEach((sel) => {
      sel.onchange = () => {
        choice[sel.dataset.col] = sel.value;
        render();                                        // later lists follow the earlier choice
        if (window.TAL_reloadTimeRange) window.TAL_reloadTimeRange();
      };
    });
  }

  async function load(force) {
    const t = token();
    if (!t) return;
    const sheet = document.getElementById('sheetSelect')?.value || '';
    const key = t + '|' + sheet;
    if (!force && key === lastKey) return;
    lastKey = key;
    try {
      const res = await fetch(`/api/groups?token=${encodeURIComponent(t)}&sheet=${encodeURIComponent(sheet)}`);
      const d = await res.json();
      if (!res.ok) throw new Error(d.error);
      groups = d.groups || []; combos = d.group_combos || [];
    } catch (e) {
      groups = []; combos = [];
    }
    choice = {};
    render();
    if (groups.length && window.TAL_reloadTimeRange) window.TAL_reloadTimeRange();
  }

  // {column: value} for the requests, or null when the file has no such columns
  window.TAL_seriesFilters = () => (groups.length ? Object.assign({}, choice) : null);
  // "Site - Sensor category" of the chosen series (report titles / locations)
  // (the SensorID itself is left out: it is long, and the reports name it next to the site)
  // ("All sites" + one SensorID names that sensor's own site)
  window.TAL_seriesLabel = () => {
    if (!groups.length) return '';
    const hit = matching(groups.length);
    return groups.filter((g) => !isId(g.column)).map((g) => {
      if (choice[g.column] !== ALL) return choice[g.column];
      const vals = [...new Set(hit.map((c) => c.values[g.column]))];
      return vals.length === 1 ? vals[0] : allLabel(g.column);
    }).filter(Boolean).join(' - ');
  };

  // new upload or sheet: the Value column list is filled again
  function watch() {
    const val = document.getElementById('valueColumn');
    if (val) new MutationObserver(() => load(false)).observe(val, { childList: true });
    document.getElementById('sheetSelect')?.addEventListener('change', () => setTimeout(() => load(true), 300));
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', watch); else watch();

  // send the choice with every analysis / report / export request
  const originalFetch = window.fetch.bind(window);
  window.fetch = function (url, opts) {
    try {
      const u = typeof url === 'string' ? url : (url && url.url) || '';
      if (groups.length && opts && String(opts.method || '').toUpperCase() === 'POST' &&
          u.indexOf('/api/') !== -1 && typeof opts.body === 'string') {
        const body = JSON.parse(opts.body);
        if (body && typeof body === 'object' && 'value_column' in body && !body.filters) {
          body.filters = Object.assign({}, choice);
          opts = Object.assign({}, opts, { body: JSON.stringify(body) });
        }
      }
    } catch (e) { /* not JSON - leave the request unchanged */ }
    return originalFetch(url, opts);
  };
})();
