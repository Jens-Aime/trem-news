'use strict';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const newId = () => [...crypto.getRandomValues(new Uint8Array(16))].map(b => b.toString(16).padStart(2, '0')).join('');
const LABEL = {offen: 'Offen', gewinn: 'Gewinn', verlust: 'Verlust', be: 'Break-even'};
const DIR = {long: 'Long', short: 'Short'};
const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';

const pref = {
  get(key, fallback) { try { return localStorage.getItem('journal-' + key) ?? fallback } catch { return fallback } },
  set(key, value) { try { localStorage.setItem('journal-' + key, value) } catch {} },
};

/* ── Numbers ── */
const num = (n, d = 2) => n.toLocaleString('de-DE', {maximumFractionDigits: d}).replace('-', '−');
const pct = n => num(n * 100, 0) + ' %';
/* "1.234,56", "1,5", "1.0850" and "−1" all read as numbers; null = empty, NaN = not a number */
const parse = text => {
  let t = String(text).trim().replace(/[\s'’]/g, '').replace('−', '-').replace(/(R|€|\$|£|CHF)$/i, '');
  if (!t) return null;
  if (t.includes(',') && t.includes('.')) t = t.lastIndexOf(',') > t.lastIndexOf('.') ? t.replaceAll('.', '').replace(',', '.') : t.replaceAll(',', '');
  else if ((t.match(/\./g) || []).length > 1) t = t.replaceAll('.', '');
  else t = t.replace(',', '.');
  return /^[+-]?(\d+\.?\d*|\.\d+)$/.test(t) ? Number(t) : NaN;
};
const show = n => n == null ? '' : String(n).replace('.', ',');
let unit = pref.get('unit', 'r'), currency = pref.get('currency', '€');
const val = (n, u = unit) => (n > 0 ? '+' : '') + (u === 'r' ? num(n) + ' R' : num(n, Math.abs(n) >= 1000 ? 0 : 2) + ' ' + currency);
const tone = n => n > 0 ? 'win' : n < 0 ? 'loss' : '';
const valued = n => n == null ? '–' : `<span class="${tone(n)}">${val(n)}</span>`;

/* ── Server ── */
const request = async (method, path, body) => {
  const binary = body instanceof Blob;
  const r = await fetch('/api/' + path, {method, headers: {'X-Journal': '1', ...(body && !binary ? {'Content-Type': 'application/json'} : {})}, body: binary || !body ? body : JSON.stringify(body)});
  if (r.status === 401) location.replace('/login');
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw Object.assign(new Error(typeof data.detail === 'string' ? data.detail : 'Fehler ' + r.status), {status: r.status});
  return data;
};
const offline = e => e instanceof TypeError ? 'Keine Verbindung zum Journal.' : e.message;
const dropShot = name => request('DELETE', 'shots/' + name).catch(() => {});
const src = name => '/shots/' + encodeURIComponent(name);

/* ── Page state ── */
let entries = [], moods = [], presetMistakes = [], hasAi = false, booted = false;
let period = pref.get('period', ''), layout = pref.get('layout', 'grid'), by = 'setup';
let fStatus = '', fDay = '', shown = 60, report = null, allDays = {}, month = new Date();
const press = (box, v) => box.querySelectorAll('button[data-v]').forEach(b => b.setAttribute('aria-pressed', b.dataset.v === v));
const since = () => {
  if (!period) return '';
  const d = new Date(); d.setHours(0, 0, 0, 0);
  if (period === 'year') d.setMonth(0, 1); else d.setDate(d.getDate() - Number(period) + 1);
  return d.toISOString();
};
const dayKey = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
const inPeriod = () => { const s = since(); return s ? entries.filter(t => new Date(t.at) >= new Date(s)) : entries };

let toastTimer;
const toast = (text, undo) => {
  const [span, button] = $('toast').children;
  span.textContent = text; button.hidden = !undo; button.onclick = () => { $('toast').hidden = true; undo() };
  $('toast').hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, undo ? 9000 : 4000);
};
const copy = async text => {
  try { await navigator.clipboard.writeText(text) } catch {
    const t = document.createElement('textarea'); t.value = text; (document.querySelector('dialog[open]') || document.body).append(t); t.select();
    const ok = document.execCommand('copy'); t.remove(); if (!ok) throw new Error('Kopieren hat nicht geklappt.');
  }
};

/* ── Views ── */
const VIEWS = {uebersicht: 'Übersicht', trades: 'Trades', auswertung: 'Auswertung'};
const route = () => {
  const view = VIEWS[location.hash.slice(1)] ? location.hash.slice(1) : 'uebersicht', none = !entries.length;
  $('title').textContent = VIEWS[view]; $('empty').hidden = !none; $('period').hidden = $('unit').hidden = none;
  for (const v in VIEWS) $('v-' + v).hidden = none || v !== view;
  document.querySelectorAll('nav a.tab').forEach(a => a.hash === '#' + view ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  if (view !== 'trades' && fDay) { fDay = ''; drawList() }
  if (view === 'uebersicht') drawCurve();
};
addEventListener('hashchange', () => { route(); scrollTo(0, 0) });

let reportRun = 0;
const loadReport = async () => {
  const run = ++reportRun, q = s => `report?unit=${unit}&tz=${encodeURIComponent(TZ)}&since=${encodeURIComponent(s)}`;
  try {
    const [now, all] = await Promise.all([request('GET', q(since())), period ? request('GET', q('')) : null]);
    if (run !== reportRun) return;
    report = now; allDays = (all || now).days; drawOverview(); drawGroups();
  } catch (e) { if (run === reportRun) toast(offline(e)) }
};
const render = state => {
  ({entries, moods, mistakes: presetMistakes, ai: hasAi} = state);
  $('ask').hidden = $('review').hidden = !hasAi; $('askCopy').hidden = $('reviewCopy').hidden = hasAi;
  $('aiState').textContent = hasAi ? 'Eingeschaltet. Screenshots und Notizen gehen nur beim Klick auf Auswerten an Claude.' : `Ohne API-Schlüssel kopierst du Anfragen in einen KI-Chat. Mit einem Claude-API-Schlüssel ${state.login ? 'als ANTHROPIC_API_KEY in den Vercel-Einstellungen' : 'in der Datei .env'} läuft die Auswertung direkt hier.`; $('logoutRow').hidden = !state.login;
  $('reviewHint').textContent = hasAi ? 'Claude deutet deine Kennzahlen und Notizen im gewählten Zeitraum.' : 'Kopiert Kennzahlen und Notizen als fertige Anfrage, zum Beispiel für Claude.';
  const names = key => [...new Set(entries.map(t => t[key]).filter(Boolean))].sort((a, b) => a.localeCompare(b, 'de'));
  const options = list => list.map(n => `<option value="${esc(n)}">`).join(''), old = $('fSetup').value, setups = names('setup');
  $('setups').innerHTML = options(setups); $('markets').innerHTML = options(names('market'));
  $('fSetup').innerHTML = '<option value="">Alle Setups</option>' + setups.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join('');
  $('fSetup').value = setups.includes(old) ? old : '';
  drawList(); drawRecent(); route(); return loadReport();
};

/* ── Overview ── */
const drawOverview = () => {
  const s = report.summary, missing = s.closed - s.valued;
  $('sum').innerHTML = s.sum == null ? '–' : valued(s.sum);
  $('coverage').textContent = missing ? `${missing} von ${s.closed} Trades ${missing === 1 ? 'hat' : 'haben'} kein Ergebnis in ${unit === 'r' ? 'R' : currency} und ${missing === 1 ? 'fehlt' : 'fehlen'} hier.` : '';
  $('rate').textContent = s.rate == null ? '–' : pct(s.rate);
  const need = s.needed_rate;
  $('gauge').innerHTML = s.rate == null ? '<div class="track"></div>' :
    `${need == null ? '' : `<span class="needlab mute" style="${need > .6 ? `right:${100 - need * 100}%` : `left:${need * 100}%`}">Nötig: ${pct(need)}</span><span class="need" style="left:${need * 100}%"></span>`}<div class="track"><div class="val" style="width:${s.rate * 100}%"></div></div><div class="ends"><span>${s.wins} gewonnen</span><span>${s.losses} verloren</span></div>`;
  $('rateText').textContent = s.rate == null ? 'Erscheint mit deinem ersten Gewinn oder Verlust.' :
    `Echte Quote mit 95 % Sicherheit zwischen ${pct(s.rate_low)} und ${pct(s.rate_high)}.${s.wins + s.losses < 20 ? ' Erst ab etwa 20 Trades wird sie aussagekräftig.' : ''}`;
  const k = report.streaks, run = !k.length ? '–' : `${k.length} ${k.kind === 'gewinn' ? (k.length === 1 ? 'Gewinn' : 'Gewinne') : (k.length === 1 ? 'Verlust' : 'Verluste')}`;
  $('kpis').innerHTML = [
    ['Profit-Faktor', s.profit_factor == null ? '–' : num(s.profit_factor), s.profit_factor == null && s.sum > 0 ? 'noch kein Verlust' : ''],
    ['Ø pro Trade', valued(s.avg), ''], ['Ø Gewinn', valued(s.avg_win), ''], ['Ø Verlust', valued(s.avg_loss), ''],
    ['Größter Rückgang', report.drawdown ? `<span class="loss">${val(-report.drawdown)}</span>` : '–', ''],
    ['Aktuelle Serie', run, k.worst_loss ? `längste Verlustserie: ${k.worst_loss}` : ''],
  ].map(([t, v, sub]) => `<div><dt>${t}</dt><dd>${v}</dd>${sub ? `<small>${sub}</small>` : ''}</div>`).join('');
  drawCurve(); drawCalendar();
};

let points = [];
const drawCurve = () => {
  const box = $('curve'), svg = box.firstElementChild, W = box.clientWidth, H = box.clientHeight;
  if (!report || !W) return;
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`); $('tip').hidden = true; points = [];
  if (!report.curve.length) { svg.innerHTML = `<line x1="0" x2="${W}" y1="${H / 2}" y2="${H / 2}" stroke="var(--edge)" stroke-dasharray="4 6"/><text x="0" y="${H / 2 + 26}">Die Kurve startet mit deinem ersten Ergebnis in ${unit === 'r' ? 'R' : esc(currency)}.</text>`; return }
  const totals = [0, ...report.curve.map(p => p.total)], hi = Math.max(...totals), lo = Math.min(...totals), span = hi - lo || 1;
  const step = [1, 2, 2.5, 5, 10].map(m => m * 10 ** Math.floor(Math.log10(span / 3))).find(s => span / s <= 4) || span;
  const ticks = []; for (let t = Math.ceil(lo / step) * step; t <= hi + step / 1e6; t += step) ticks.push(Math.abs(t) < step / 1e6 ? 0 : t);
  const label = t => num(t, step < 1 ? 2 : 1), left = Math.max(...ticks.map(t => label(t).length)) * 7 + 12;
  const y = n => 10 + (hi - n) / span * (H - 24), x = i => left + i / (totals.length - 1) * (W - left - 8);
  points = totals.map((n, i) => ({x: x(i), y: y(n), n, p: report.curve[i - 1]}));
  const line = points.map((p, i) => (i ? 'L' : 'M') + p.x.toFixed(1) + ' ' + p.y.toFixed(1)).join(''), end = points.at(-1), color = end.n < 0 ? 'var(--loss)' : 'var(--win)';
  svg.innerHTML = `<defs><linearGradient id="g" x1="0" x2="0" y1="0" y2="1"><stop stop-color="${color}" stop-opacity=".22"/><stop offset="1" stop-color="${color}" stop-opacity="0"/></linearGradient></defs>`
    + ticks.map(t => `<line x1="${left}" x2="${W}" y1="${y(t)}" y2="${y(t)}" stroke="var(${t === 0 ? '--edge' : '--line'})"/><text x="${left - 10}" y="${y(t) + 4}" text-anchor="end">${label(t)}</text>`).join('')
    + `<path d="${line}L${end.x} ${y(Math.max(lo, 0))}L${left} ${y(Math.max(lo, 0))}Z" fill="url(#g)"/><path d="${line}" fill="none" stroke="${color}" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round"/><circle id="dot" cx="${end.x}" cy="${end.y}" r="5" fill="${color}" stroke="var(--panel)" stroke-width="2"/>`;
};
const nearest = e => { const at = e.clientX - $('curve').getBoundingClientRect().left; return points.reduce((a, b) => Math.abs(b.x - at) < Math.abs(a.x - at) ? b : a) };
$('curve').onpointermove = e => {
  if (!points.length) return;
  const p = nearest(e), tip = $('tip'); $('dot').setAttribute('cx', p.x); $('dot').setAttribute('cy', p.y); tip.hidden = false;
  tip.textContent = p.p ? `${val(p.n)} nach ${p.p.setup || 'Trade'} (${val(p.p.value)}) am ${new Date(p.p.at).toLocaleDateString('de-DE')}` : 'Start';
  tip.style.left = Math.max(0, Math.min(p.x - tip.offsetWidth / 2, $('curve').clientWidth - tip.offsetWidth)) + 'px';
  tip.style.top = (p.y > tip.offsetHeight + 14 ? p.y - tip.offsetHeight - 12 : p.y + 14) + 'px';
};
$('curve').onpointerleave = () => drawCurve();
$('curve').onclick = e => { const p = points.length && nearest(e).p, t = p && entries.find(x => x.id === p.id); if (t) openEntry(t) };
new ResizeObserver(() => drawCurve()).observe($('curve'));

const drawCalendar = () => {
  const y = month.getFullYear(), m = month.getMonth(), first = new Date(y, m, 1), lead = (first.getDay() + 6) % 7, count = new Date(y, m + 1, 0).getDate(), today = dayKey(new Date());
  $('calTitle').textContent = first.toLocaleDateString('de-DE', {month: 'long', year: 'numeric'});
  $('calNext').disabled = new Date(y, m + 1, 1) > new Date();
  let html = ['Mo', 'Di', 'Mi', 'Do', 'Fr', 'Sa', 'So', 'Woche'].map(d => `<span class="h">${d}</span>`).join('');
  for (let start = 1 - lead; start <= count; start += 7) {
    let sum = null, trades = 0;
    for (let d = start; d < start + 7; d++) {
      if (d < 1 || d > count) { html += '<span class="d off"></span>'; continue }
      const key = dayKey(new Date(y, m, d)), day = allDays[key], now = key === today ? ' now' : '';
      if (!day) { html += `<span class="d${now}">${d}</span>`; continue }
      trades += day.trades; if (day.sum != null) sum = (sum || 0) + day.sum;
      html += `<button class="d${now} ${day.sum > 0 ? 'up' : day.sum < 0 ? 'down' : ''}" data-day="${key}" title="${day.trades} ${day.trades === 1 ? 'Trade' : 'Trades'}"><span>${d}</span><b>${day.sum == null ? day.trades + ' T' : (day.sum > 0 ? '+' : '') + num(day.sum, Math.abs(day.sum) >= 100 ? 0 : 1)}</b></button>`;
    }
    html += `<span class="w">${trades ? `<b class="${tone(sum)}">${sum == null ? '–' : val(sum)}</b>${trades} ${trades === 1 ? 'Trade' : 'Trades'}` : ''}</span>`;
  }
  $('cal').innerHTML = html;
};
$('calPrev').onclick = () => { month = new Date(month.getFullYear(), month.getMonth() - 1, 1); drawCalendar() };
$('calNext').onclick = () => { month = new Date(month.getFullYear(), month.getMonth() + 1, 1); drawCalendar() };
$('cal').onclick = e => { const day = e.target.closest('[data-day]')?.dataset.day; if (!day) return; fDay = day; fStatus = ''; $('q').value = ''; $('fSetup').value = ''; drawList(); location.hash = 'trades' };

const thumb = t => `<span class="th">${t.shots.length ? `<img loading="lazy" alt="" src="${esc(src(t.shots[0]))}">` : ''}</span>`;
const date = t => new Date(t.at).toLocaleDateString('de-DE', {day: 'numeric', month: 'short', year: 'numeric'});
const result = t => t[unit] == null ? `<span class="tag ${t.status}">${LABEL[t.status]}</span>` : `<strong class="${tone(t[unit])}">${val(t[unit])}</strong>`;
const drawRecent = () => {
  const open = entries.filter(t => t.status === 'offen'), list = [...open, ...entries.filter(t => t.status !== 'offen')].slice(0, 6);
  $('listTitle').textContent = open.length ? 'Offene und letzte Trades' : 'Letzte Trades';
  $('recent').innerHTML = list.map(t => `<button class="row" data-id="${t.id}">${thumb(t)}<span><b>${esc(t.setup || 'Ohne Namen')}</b><span>${[t.market, DIR[t.dir], date(t)].filter(Boolean).map(esc).join(', ')}</span></span>${result(t)}</button>`).join('');
};

/* ── Trades ── */
let visible = [];
const drawList = () => {
  const q = $('q').value.trim().toLowerCase(), setup = $('fSetup').value, sort = $('sort').value;
  visible = (fDay ? entries.filter(t => dayKey(new Date(t.at)) === fDay && t.status !== 'offen') : inPeriod()).filter(t => (!fStatus || t.status === fStatus) && (!setup || t.setup === setup)
    && (!q || [t.setup, t.market, t.tf, t.mood, t.note, t.lesson, t.ai?.chart, ...t.mistakes].join(' ').toLowerCase().includes(q)));
  if (sort === 'old') visible.reverse();
  if (sort === 'best' || sort === 'worst') { const worst = sort === 'worst' ? -1 : 1; visible = visible.filter(t => t[unit] != null).sort((a, b) => worst * (b[unit] - a[unit])).concat(visible.filter(t => t[unit] == null)) }
  press($('fStatus'), fStatus); press($('layout'), layout);
  $('dayFilter').hidden = !fDay; if (fDay) $('dayFilter').innerHTML = `Abgeschlossene Trades vom ${new Date(fDay + 'T12:00').toLocaleDateString('de-DE', {dateStyle: 'long'})}. <button class="link">Alle zeigen</button>`;
  const page = visible.slice(0, shown); $('list').className = layout === 'grid' ? 'grid' : 'panel scroll'; $('list').hidden = !page.length;
  $('list').innerHTML = layout === 'grid' ? page.map(t => `<button class="shot" data-id="${t.id}"><span class="pic">${t.shots.length ? `<img loading="lazy" alt="" src="${esc(src(t.shots[0]))}">` : `<span class="nopic">${esc(t.note.slice(0, 220) || 'Kein Screenshot')}</span>`}<span class="tag ${t.status}">${LABEL[t.status]}</span></span>
   <span class="cap"><span class="l"><span>${esc(t.setup || 'Ohne Namen')}</span>${t[unit] == null ? '' : `<span class="${tone(t[unit])}">${val(t[unit])}</span>`}</span><span class="s">${[t.market, t.tf, DIR[t.dir], t.mood, date(t)].filter(Boolean).map(esc).join(', ')}</span></span></button>`).join('')
    : `<table><thead><tr><th>Datum</th><th>Setup</th><th>Markt</th><th>Richtung</th><th>Stimmung</th><th>Ergebnis</th><th class="n">R</th><th class="n">${esc(currency)}</th></tr></thead><tbody>${page.map(t => `<tr data-id="${t.id}"><td>${date(t)}</td><td class="name"><button>${esc(t.setup || 'Ohne Namen')}</button></td><td>${esc(t.market)}</td><td>${DIR[t.dir] || ''}</td><td>${esc(t.mood)}</td><td><span class="tag ${t.status}">${LABEL[t.status]}</span></td><td class="n ${tone(t.r)}">${t.r == null ? '' : (t.r > 0 ? '+' : '') + num(t.r)}</td><td class="n ${tone(t.pnl)}">${t.pnl == null ? '' : (t.pnl > 0 ? '+' : '') + num(t.pnl)}</td></tr>`).join('')}</tbody></table>`;
  $('none').hidden = page.length > 0; $('more').hidden = visible.length <= shown;
};
const openFrom = e => { const t = entries.find(x => x.id === e.target.closest('[data-id]')?.dataset.id); if (t) openEntry(t) };
$('list').onclick = $('recent').onclick = openFrom;
$('fStatus').onclick = e => { const v = e.target.dataset.v; if (v !== undefined) { fStatus = v; shown = 60; drawList() } };
$('q').oninput = $('fSetup').onchange = $('sort').onchange = () => { shown = 60; drawList() };
$('dayFilter').onclick = e => { if (e.target.closest('button')) { fDay = ''; drawList() } };
$('more').onclick = () => { shown += 60; drawList() };
$('layout').onclick = e => { const v = e.target.dataset.v; if (v) { layout = v; pref.set('layout', v); drawList() } };
$('period').onclick = e => { const v = e.target.dataset.v; if (v !== undefined) { period = v; fDay = ''; pref.set('period', v); press($('period'), v); drawList(); clearReview(); loadReport() } };
const setUnit = v => { unit = v; pref.set('unit', v); press($('unit'), v); drawList(); drawRecent(); clearReview(); return loadReport() };
$('unit').onclick = e => { const v = e.target.dataset.v; if (v) setUnit(v) };

/* ── Breakdown ── */
const EMPTY = {setup: 'Gib deinen Trades Setup-Namen', mood: 'Wähle beim Eintragen eine Stimmung', plan: 'Halte nach dem Trade fest, ob du den Plan eingehalten hast', mistake: 'Markiere nach dem Trade deine Fehler', market: 'Trag den Markt ein', dir: 'Wähle Long oder Short', tf: 'Trag den Zeitrahmen ein', weekday: 'Schließ einen Trade ab', hour: 'Schließ einen Trade ab'};
const drawGroups = () => {
  press($('by'), by); const rows = report?.groups[by] || [];
  $('groups').innerHTML = rows.length ? `<table><thead><tr><th>${esc($('by').querySelector(`[data-v=${by}]`).textContent)}</th><th class="n">Trades</th><th>Trefferquote</th><th class="n">Ø pro Trade</th><th class="n">Summe</th><th class="n">Profit-Faktor</th></tr></thead><tbody>${rows.map(g => `<tr><td class="name">${esc(g.name)}</td><td class="n">${g.closed}</td><td>${g.rate == null ? '–' : `<span class="meter"><u style="width:${g.rate * 100}%"></u></span>${pct(g.rate)}`}</td><td class="n">${valued(g.avg)}</td><td class="n">${valued(g.sum)}</td><td class="n">${g.profit_factor == null ? '–' : num(g.profit_factor)}</td></tr>`).join('')}</tbody></table>${rows.some(g => g.closed < 20) ? '<p class="mute small" style="margin-top:14px">Unter 20 Trades ist ein Unterschied nur ein Hinweis, kein Beleg.</p>' : ''}` : `<p class="mute">${EMPTY[by]}, dann steht hier die Aufteilung.</p>`;
};
$('by').onclick = e => { const v = e.target.dataset.v; if (v) { by = v; drawGroups() } };
let reviewRun = 0;
const clearReview = () => { reviewRun++; $('reviewOut').hidden = true; $('review').disabled = false };
const reviewBody = () => ({unit, tz: TZ, since: since()});
$('review').onclick = async () => {
  const run = ++reviewRun, out = $('reviewOut'); $('review').disabled = true; out.hidden = false; out.textContent = 'Claude liest deine Trades. Das dauert bis zu einer Minute.';
  try { const {text} = await request('POST', 'review', reviewBody()); if (run === reviewRun) out.textContent = text }
  catch (e) { if (run === reviewRun) out.textContent = offline(e) }
  finally { if (run === reviewRun) $('review').disabled = false }
};
$('reviewCopy').onclick = async () => { try { await copy((await request('POST', 'review/prompt', reviewBody())).text); toast('Kopiert. Füg den Text in deinen KI-Chat ein.') } catch (e) { toast(offline(e)) } };

/* ── Editor ── */
const TEXT = ['note', 'setup', 'market', 'tf', 'at', 'lesson'], PRICE = ['entry', 'stop', 'target', 'exit'], NUM = [...PRICE, 'r', 'pnl'];
const blank = () => ({id: null, note: '', setup: '', market: '', tf: '', dir: '', mood: '', entry: '', stop: '', target: '', exit: '', status: 'offen', r: '', pnl: '', plan: '', mistakes: [], lesson: '', at: '', shots: [], ai: null, auto: false, nid: ''});
let cur = blank(), draft = blank(), orig = '', sel = 0, busy = false, armed = '';
try { const d = JSON.parse(pref.get('draft', 'null')); if (d) draft = {...blank(), ...d, id: null} } catch {}
const isEmpty = e => !e.note && !e.setup && !e.market && !e.shots.length && !e.entry;
const plain = e => JSON.stringify({...e, auto: 0, shots: e.shots.map(s => s.name || s.url)});
const keep = () => {
  if (cur.id) return; draft = cur;
  pref.set('draft', JSON.stringify({...cur, shots: cur.shots.filter(s => s.name).map(s => ({name: s.name}))}));
  $('newText').textContent = isEmpty(draft) ? 'Neuer Trade' : 'Entwurf fortsetzen';
};
const say = (text, err) => { $('msg').textContent = text; $('msg').className = err ? 'err' : 'mute' };
const tab = name => { const after = name === 'after'; $('before').hidden = after; $('after').hidden = !after; $('tabBefore').setAttribute('aria-selected', !after); $('tabAfter').setAttribute('aria-selected', after) };
$('tabBefore').onclick = () => tab('before'); $('tabAfter').onclick = () => tab('after');

const drawShots = () => {
  sel = Math.max(0, Math.min(sel, cur.shots.length - 1)); const s = cur.shots[sel], v = $('view'); v.className = s ? '' : 'drop';
  v.innerHTML = s ? `<img src="${esc(s.url || src(s.name))}" alt="Screenshot ${sel + 1}">` : '<div><h2>Screenshot einfügen</h2><p class="mute" style="margin-top:6px">Strg + V, hineinziehen oder klicken</p></div>';
  $('strip').hidden = !s;
  $('strip').innerHTML = (cur.shots.length > 1 ? cur.shots.map((x, i) => `<button type="button" class="th" data-i="${i}" aria-current="${i === sel}" aria-label="Screenshot ${i + 1} zeigen"><img alt="" src="${esc(x.url || src(x.name))}"></button>`).join('') : '')
    + `<button type="button" class="btn" data-add>Weiteres Bild</button><button type="button" class="btn plain" data-rm>Bild entfernen</button><span class="${s?.err ? 'loss' : 'mute'}">${s?.err ? esc(s.err) : s && !s.name ? 'Wird gespeichert …' : ''}</span>`;
};
const drawMistakes = () => { const all = [...new Set([...presetMistakes, ...entries.flatMap(t => t.mistakes), ...cur.mistakes])]; $('mistakes').innerHTML = all.map(m => `<button type="button" data-m="${esc(m)}" aria-pressed="${cur.mistakes.includes(m)}">${esc(m)}</button>`).join('') };
/* Plan and result from the prices: R = (exit − entry) / (entry − stop), for long and short alike */
const calc = () => {
  const [entry, stop, target, exit] = PRICE.map(f => parse(cur[f])), ok = n => n != null && !Number.isNaN(n), hint = (text, err) => { $('rr').textContent = text; $('rr').className = err ? 'hint err' : 'hint' };
  const out = {error: '', r: null}; hint('');
  if (!ok(entry) || !ok(stop)) return out;
  if (entry === stop) { out.error = 'Einstieg und Stop sind gleich.'; hint(out.error, 1); return out }
  const side = stop < entry ? 'long' : 'short';
  if (cur.dir && cur.dir !== side) { out.error = `Bei ${DIR[cur.dir]} liegt der Stop ${cur.dir === 'long' ? 'unter' : 'über'} dem Einstieg.`; hint(out.error, 1); return out }
  if (ok(target)) {
    const rr = (target - entry) / (entry - stop);
    if (rr <= 0) { out.error = `Bei ${DIR[side]} liegt das Ziel ${side === 'long' ? 'über' : 'unter'} dem Einstieg.`; hint(out.error, 1); return out }
    hint(`Chance zu Risiko: ${num(rr)} zu 1. Das lohnt sich ab einer Trefferquote von ${pct(1 / (1 + rr))}.`);
  }
  if (ok(exit)) out.r = Math.round((exit - entry) / (entry - stop) * 100) / 100 + 0;
  return out;
};
const autoResult = () => {
  const {r} = calc(); $('rHint').textContent = 'Aus Einstieg, Stop und Ausstieg rechnet das Journal R selbst aus.';
  if (r == null) return;
  if (cur.r === '' || cur.auto) { cur.auto = true; cur.r = show(r); $('r').value = cur.r; cur.status = r > 0 ? 'gewinn' : r < 0 ? 'verlust' : 'be'; press(document.querySelector('[data-f=status]'), cur.status); $('rHint').textContent = 'R ist aus Einstieg, Stop und Ausstieg berechnet.' }
  else if (Math.abs(Math.abs(parse(cur.r)) - Math.abs(r)) > .05) $('rHint').textContent = `Aus deinen Kursen ergeben sich ${val(r, 'r')}.`;
};
const fill = () => {
  [...TEXT, ...NUM].forEach(f => $(f).value = cur[f]); document.querySelectorAll('[data-f]').forEach(b => press(b, cur[b.dataset.f])); drawMistakes(); calc(); autoResult();
  $('aiOut').hidden = !cur.ai; $('aiOut').innerHTML = cur.ai ? [['Im Chart', cur.ai.chart], ['Dein Zustand', cur.ai.zustand], ['Zum Mitnehmen', cur.ai.hinweis]].filter(x => x[1]).map(([k, t]) => `<div><b>${k}</b>${esc(t)}</div>`).join('') : '';
};
const disarm = () => { armed = ''; $('close').textContent = 'Schließen'; $('close').classList.remove('risk') };
const openEditor = (e, start) => {
  cur = e; sel = 0; disarm(); say(''); $('moods').innerHTML = moods.map(m => `<button type="button" data-v="${esc(m)}">${esc(m)}</button>`).join('');
  $('edTitle').textContent = e.id ? date(e) : 'Neuer Trade'; $('del').hidden = $('prev').hidden = $('next').hidden = !e.id;
  if (e.id) { const i = visible.findIndex(t => t.id === e.id); $('prev').disabled = i < 1; $('next').disabled = i < 0 || i >= visible.length - 1 }
  fill(); drawShots(); tab(start); orig = plain(cur); if (!$('ed').open) $('ed').showModal(); $('before').scrollTop = $('after').scrollTop = 0; $('close').blur();
};
const openNew = () => { openEditor(draft, 'before'); $('note').focus() };
const localTime = iso => { const d = new Date(iso); return new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 16) };
const openEntry = t => openEditor({...t, ...Object.fromEntries(NUM.map(f => [f, show(t[f])])), mistakes: [...t.mistakes], at: localTime(t.at), iso: t.at, shots: t.shots.map(name => ({name, old: true})), auto: false}, 'after');
const step = by => { const t = visible[visible.findIndex(x => x.id === cur.id) + by]; if (!t) return; if (plain(cur) !== orig) return say('Speichere erst deine Änderungen.', 1); openEntry(t) };
$('prev').onclick = () => step(-1); $('next').onclick = () => step(1);
const shut = () => { stopMic(); $('ed').close(); cur = draft; disarm() };
const tryClose = () => {
  if (busy) return;
  if (cur.id && plain(cur) !== orig && armed !== 'close') { armed = 'close'; $('close').textContent = 'Änderungen verwerfen'; $('close').classList.add('risk'); return }
  if (cur.id) cur.shots.filter(s => s.name && !s.old).forEach(s => dropShot(s.name));
  shut();
};
$('close').onclick = tryClose; $('ed').addEventListener('cancel', e => { e.preventDefault(); if (!$('zoom').open) tryClose() });
$('form').addEventListener('input', e => {
  const f = e.target.id; if (!TEXT.includes(f) && !NUM.includes(f)) return;
  cur[f] = e.target.value; disarm();
  if (f === 'r') cur.auto = false;
  if (f === 'r' || f === 'pnl') { const n = parse(cur[f]); if (n && cur.status === 'offen') { cur.status = n > 0 ? 'gewinn' : 'verlust'; press(document.querySelector('[data-f=status]'), cur.status) } }
  if (PRICE.includes(f)) autoResult();
  keep();
});
/* Show how a number was read, so "40.000" cannot silently become 40 */
$('form').addEventListener('focusout', e => { const f = e.target.id; if (!NUM.includes(f)) return; const n = parse(cur[f]); if (n != null && !Number.isNaN(n)) { cur[f] = show(n); e.target.value = cur[f] } });
document.querySelectorAll('[data-f]').forEach(box => box.onclick = e => {
  const v = e.target.dataset.v, f = box.dataset.f; if (v === undefined) return;
  cur[f] = cur[f] === v && f !== 'status' ? '' : v; press(box, cur[f]); disarm();
  if (f === 'status') cur.auto = false; if (f === 'dir') autoResult(); keep();
});
$('mistakes').onclick = e => { const m = e.target.dataset.m; if (!m) return; cur.mistakes = cur.mistakes.includes(m) ? cur.mistakes.filter(x => x !== m) : [...cur.mistakes, m]; e.target.setAttribute('aria-pressed', cur.mistakes.includes(m)); disarm(); keep() };
const addMistake = () => { const m = $('mistakeNew').value.trim(); if (!m) return; if (!cur.mistakes.includes(m)) cur.mistakes = [...cur.mistakes, m]; $('mistakeNew').value = ''; drawMistakes(); keep() };
$('mistakeAdd').onclick = addMistake; $('mistakeNew').onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); addMistake() } };

/* Screenshots */
/* The website accepts 4.5 MB per request, so a large picture becomes a WebP in the same size on screen */
const shrink = async file => {
  if (file.size <= 1.5e6 || file.type === 'image/gif') return file;
  try {
    const bitmap = await createImageBitmap(file), scale = Math.min(1, 3840 / Math.max(bitmap.width, bitmap.height)), canvas = document.createElement('canvas');
    canvas.width = Math.round(bitmap.width * scale); canvas.height = Math.round(bitmap.height * scale); canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const small = await new Promise(ok => canvas.toBlob(ok, 'image/webp', .92)); return small && small.size < file.size ? small : file;
  } catch { return file }
};
const uploadShot = async (id, file) => (await request('PUT', 'shots/' + id, await shrink(file))).name;
const addFiles = files => {
  const list = [...files].filter(f => f.type.startsWith('image/')); if (!list.length || busy || !booted || $('settings').open) return;
  if (!$('ed').open) openNew(); const target = cur;
  list.forEach(async f => {
    const s = {url: URL.createObjectURL(f)}; target.shots.push(s); if (cur === target) { sel = target.shots.length - 1; drawShots() }
    try {
      if (!/^image\/(png|jpeg|webp|gif)$/.test(f.type)) throw new Error('Dieses Format geht nicht. Nimm PNG oder JPEG.');
      if (f.size > 20 * 1024 * 1024) throw new Error('Das Bild ist größer als 20 MB.');
      s.name = await uploadShot(newId(), f);
      if (!target.shots.includes(s) || (target !== cur && target !== draft)) dropShot(s.name);
    } catch (e) { s.err = e.status || e instanceof TypeError ? 'Nicht gespeichert. Entferne das Bild und füge es neu ein.' : e.message }
    if (cur === target) { drawShots(); keep() }
  });
};
$('file').onchange = e => { addFiles(e.target.files); e.target.value = '' };
$('emptyPick').onclick = () => $('file').click();
$('view').onclick = () => { if (!cur.shots.length) return $('file').click(); $('zoom').firstElementChild.src = $('view').firstElementChild.src; $('zoom').showModal() };
$('zoom').onclick = () => $('zoom').close();
$('strip').onclick = e => {
  const b = e.target.closest('button'); if (!b) return;
  if (b.dataset.i) { sel = +b.dataset.i; drawShots() } else if ('add' in b.dataset) $('file').click();
  else { const [s] = cur.shots.splice(sel, 1); if (s.name && !s.old) dropShot(s.name); drawShots(); keep() }
};
document.addEventListener('paste', e => {
  const files = [...e.clipboardData?.files || []]; if (files.some(f => f.type.startsWith('image/'))) { e.preventDefault(); return addFiles(files) }
  const text = e.clipboardData?.getData('text') || ''; if ($('ed').open && text.includes('{') && text.includes('"chart"')) { e.preventDefault(); applyAnswer(text) }
});
document.addEventListener('dragover', e => { e.preventDefault(); if (e.dataTransfer.types.includes('Files')) document.body.classList.add('over-drop') });
document.addEventListener('dragleave', e => { if (!e.relatedTarget) document.body.classList.remove('over-drop') });
document.addEventListener('drop', e => { e.preventDefault(); document.body.classList.remove('over-drop'); addFiles(e.dataTransfer.files) });

/* Dictation: the browser's own speech recognition (Chrome, Edge, Safari) */
const Rec = window.SpeechRecognition || window.webkitSpeechRecognition; let rec = null, listening = false;
const stopMic = () => { if (listening) rec.stop() };
const noMic = text => { if (text) say(text, 1); $('mic').hidden = true; $('micHint').hidden = false };
if (Rec) {
  rec = new Rec; rec.lang = 'de-DE'; rec.continuous = true; rec.interimResults = true; $('mic').hidden = false;
  const state = on => { listening = on; $('mic').textContent = on ? 'Aufnahme stoppen' : 'Diktieren'; $('mic').classList.toggle('on', on); if (!on) $('partial').textContent = '' };
  rec.onstart = () => state(true); rec.onend = () => state(false);
  rec.onresult = e => {
    let live = '';
    for (let i = e.resultIndex; i < e.results.length; i++) { const t = e.results[i][0].transcript; if (!e.results[i].isFinal) live += t; else if ($('ed').open) { cur.note = (cur.note.trimEnd() + ' ' + t.trim()).trim(); $('note').value = cur.note; keep() } }
    $('partial').textContent = live;
  };
  rec.onerror = e => { if (['not-allowed', 'service-not-allowed', 'audio-capture'].includes(e.error)) noMic('Das Mikrofon ist nicht freigegeben.'); else if (['network', 'language-not-supported'].includes(e.error)) noMic('Diktat ist in diesem Browser nicht verfügbar.') };
  $('mic').onclick = () => { if (listening) return rec.stop(); try { rec.start() } catch {} };
} else noMic();

/* AI: fills only what is still empty */
const applyEvaluation = a => {
  for (const f of ['setup', 'market', 'tf', 'dir', 'mood']) if (!cur[f] && a[f]) cur[f] = a[f];
  for (const f of ['entry', 'stop', 'target']) if (!cur[f] && a[f] != null) cur[f] = show(a[f]);
  cur.ai = a.ai; fill(); keep(); say('Leere Felder sind ausgefüllt. Prüf sie kurz und speichere.');
};
const applyAnswer = async text => { const target = cur; try { const a = await request('POST', 'evaluate/parse', {text}); if (cur === target) applyEvaluation(a) } catch (e) { say(offline(e), 1) } };
const evaluable = () => {
  if (!cur.note.trim() && !cur.shots.length) return say('Füg erst einen Screenshot ein oder schreib deine Gedanken auf.', 1);
  if (cur.shots.some(s => !s.name && !s.err)) return say('Der Screenshot wird noch gespeichert. Einen Moment.', 1);
  return {note: cur.note, shots: cur.shots.filter(s => s.name).map(s => s.name)};
};
$('ask').onclick = async () => {
  stopMic(); const target = cur, body = evaluable(); if (!body) return;
  $('ask').disabled = true; say('Claude sieht sich den Trade an …');
  try { const a = await request('POST', 'evaluate', body); if (cur === target && $('ed').open) applyEvaluation(a) }
  catch (e) { if (cur === target) say(offline(e), 1) } finally { $('ask').disabled = false }
};
$('askCopy').onclick = async () => {
  const body = evaluable(); if (!body) return;
  try { await copy((await request('POST', 'evaluate/prompt', body)).text); say(`Kopiert. Füg den Text${body.shots.length ? ' zusammen mit dem Screenshot' : ''} in deinen KI-Chat ein. Kopier danach die Antwort und drück hier Strg + V.`) } catch (e) { say(offline(e), 1) }
};

/* Save and delete */
$('form').onsubmit = async e => {
  e.preventDefault(); if (busy) return; stopMic();
  const n = Object.fromEntries(NUM.map(f => [f, parse(cur[f])])), bad = NUM.find(f => Number.isNaN(n[f])), after = ['exit', 'r', 'pnl'], stop = (text, field) => { if (field) { tab(after.includes(field) ? 'after' : 'before'); $(field).focus() } say(text, 1) };
  if (bad) return stop('Das ist keine Zahl. Schreib zum Beispiel 1,5.', bad);
  const {error} = calc(); if (error) return stop(error, 'stop');
  const wrong = ['r', 'pnl'].find(f => n[f] < 0 && cur.status === 'gewinn'); if (wrong) return stop('Ein Gewinn kann nicht negativ sein. Wähle Verlust oder ändere die Zahl.', wrong);
  if (cur.status === 'offen' && after.some(f => n[f] != null)) { tab('after'); return say('Wähle Gewinn, Verlust oder Break-even, damit das Ergebnis zählt.', 1) }
  if (cur.shots.some(s => s.err)) return say('Ein Bild wurde nicht gespeichert. Entferne es oder füg es neu ein.', 1);
  if (cur.shots.some(s => !s.name)) return say('Der Screenshot wird noch gespeichert. Einen Moment.', 1);
  if (isEmpty(cur)) return say('Füg einen Screenshot, eine Notiz oder einen Setup-Namen hinzu.', 1);
  const name = cur.setup.trim(), same = entries.find(t => t.id !== cur.id && t.setup.toLowerCase() === name.toLowerCase());
  /* an untouched time keeps its seconds, so trades within one minute stay in order */
  const at = !cur.at ? new Date : cur.iso && localTime(cur.iso) === cur.at ? new Date(cur.iso) : new Date(cur.at);
  /* the id is set before the first try, so saving again after a lost answer cannot create a second trade */
  if (!cur.id && !cur.nid) { cur.nid = newId(); keep() }
  const {id, rev, iso, auto, nid, ...rest} = cur, body = {...rest, ...n, setup: same ? same.setup : name, at: at.toISOString(), shots: cur.shots.map(s => s.name), ...(id ? {rev} : {})};
  busy = true; $('save').disabled = true; say('Wird gespeichert …');
  try { const state = await request('PUT', 'entries/' + (id || nid), body); if (!id) { cur = blank(); keep() } shut(); await render(state); toast('Gespeichert') }
  catch (e) { say(e.status === 409 ? 'Dieser Trade wurde in einem anderen Fenster geändert. Schließ ihn und öffne ihn neu.' : `Nicht gespeichert. ${offline(e)} Deine Eingaben sind noch da.`, 1) }
  finally { busy = false; $('save').disabled = false }
};
$('del').onclick = async () => {
  if (busy) return; busy = true; const id = cur.id;
  try { const state = await request('DELETE', 'entries/' + id); cur.shots.filter(s => s.name && !s.old).forEach(s => dropShot(s.name)); shut(); render(state); toast('Trade gelöscht', () => request('POST', `entries/${id}/undelete`).then(render).catch(e => toast(offline(e)))) }
  catch (e) { say(offline(e), 1) } finally { busy = false }
};

/* ── Settings ── */
const setCurrency = v => { currency = v; pref.set('currency', v); press($('currency'), v); $('unitMoney').textContent = v; $('pnlLab').textContent = 'In ' + v };
$('openSettings').onclick = () => { $('setMsg').textContent = ''; $('settings').showModal() }; $('setClose').onclick = () => $('settings').close();
$('theme').onclick = e => { const v = e.target.dataset.v; if (v === undefined) return; press($('theme'), v); pref.set('theme', v); if (v) document.documentElement.dataset.theme = v; else delete document.documentElement.dataset.theme };
$('currency').onclick = e => { const v = e.target.dataset.v; if (v) { setCurrency(v); drawList(); drawRecent(); if (report) { drawOverview(); drawGroups() } } };
const tell = text => $('setMsg').textContent = text;
$('logout').onclick = () => request('POST', 'logout').then(() => location.replace('/login')).catch(e => tell(offline(e)));
let link = null;
$('backup').onclick = async () => {
  $('backup').disabled = true;
  try {
    const {entries: all} = await request('GET', 'state'), names = [...new Set(all.flatMap(t => t.shots))], files = [], lost = new Set();
    for (const name of names) {
      tell(`Bild ${files.length + lost.size + 1} von ${names.length} wird geladen …`);
      const r = await fetch(src(name)); if (r.ok) files.push(['shots/' + name, new Uint8Array(await r.arrayBuffer())]); else if (r.status === 404) lost.add(name); else throw new Error('Ein Bild ließ sich nicht laden. Versuch es noch einmal.');
    }
    const list = all.map(({rev, ...t}) => ({...t, shots: t.shots.filter(name => !lost.has(name))}));
    if (link) URL.revokeObjectURL(link); link = URL.createObjectURL(zip([['entries.json', new TextEncoder().encode(JSON.stringify(list, null, 1))], ...files]));
    const a = document.createElement('a'); a.href = link; a.download = `trading-journal-${dayKey(new Date)}.zip`; a.click();
    tell(`${list.length} ${list.length === 1 ? 'Trade' : 'Trades'} und ${files.length} ${files.length === 1 ? 'Bild' : 'Bilder'} gesichert.${lost.size ? ` ${lost.size} Bilder fehlen auf dem Server.` : ''}`);
  } catch (e) { tell(offline(e)) } finally { $('backup').disabled = false }
};
$('restore').onclick = () => $('restoreFile').click();
$('restoreFile').onchange = async e => {
  const f = e.target.files[0]; e.target.value = ''; if (!f) return;
  let archive, list, added = 0, skipped = 0;
  try { archive = unzip(new Uint8Array(await f.arrayBuffer())); list = JSON.parse(new TextDecoder().decode(await archive.get('entries.json').read())) } catch {}
  if (!Array.isArray(list) || !list.every(t => t && /^[0-9a-f]{32}$/.test(t.id))) return tell('Das ist keine Backup-Datei dieses Journals.');
  $('restore').disabled = true; busy = true;
  try {
    const known = new Set((await request('GET', 'state')).entries.map(t => t.id));
    /* oldest first, so trades with the same time keep their order */
    for (const t of list.reverse()) {
      if (known.has(t.id)) { skipped++; continue }
      tell(`Trade ${added + skipped + 1} von ${list.length} wird übernommen …`);
      const shots = [];
      for (const name of Array.isArray(t.shots) ? t.shots : []) {
        const [, id, ext] = /^([0-9a-f]{32})\.(png|jpg|webp|gif)$/.exec(name) || [], file = archive.get('shots/' + name);
        if (id && file) shots.push(await uploadShot(id, new Blob([await file.read()], {type: 'image/' + ext.replace('jpg', 'jpeg')})));
      }
      if ((await request('POST', `entries/${t.id}/restore`, {...t, shots})).added) added++; else skipped++;
    }
    tell(`${added} ${added === 1 ? 'Trade' : 'Trades'} hinzugefügt${skipped ? `, ${skipped} schon vorhanden` : ''}.`);
  } catch (err) { tell(`${added} Trades übernommen, dann abgebrochen: ${offline(err)} Spiel die Datei noch einmal ein, dann geht es dort weiter.`) }
  finally { busy = false; $('restore').disabled = false; request('GET', 'state').then(render).catch(() => {}) }
};

/* ── Keyboard, start ── */
$('new').onclick = openNew;
document.addEventListener('keydown', e => {
  const typing = /INPUT|TEXTAREA|SELECT/.test(e.target.tagName);
  if ($('ed').open) { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $('form').requestSubmit() } else if (!typing && !$('zoom').open && cur.id && e.key === 'ArrowLeft') step(-1); else if (!typing && !$('zoom').open && cur.id && e.key === 'ArrowRight') step(1); return }
  if (typing || e.ctrlKey || e.metaKey || e.altKey || !booted || $('settings').open) return;
  if (e.key === 'n') { e.preventDefault(); openNew() } else if (e.key === '/' && entries.length) { e.preventDefault(); location.hash = 'trades'; setTimeout(() => $('q').focus()) }
});
/* Pick up changes from another window or device */
const refresh = () => { if (booted && !busy && !$('ed').open) request('GET', 'state').then(s => { if (!busy && !$('ed').open && JSON.stringify(s.entries) !== JSON.stringify(entries)) render(s) }).catch(() => {}) };
addEventListener('focus', refresh); $('ed').addEventListener('close', () => setTimeout(refresh));

{ const c = [[150, 132], [132, 144], [144, 120], [120, 128], [128, 108], [108, 118], [118, 104], [104, 116], [116, 106], [106, 112], [112, 84], [84, 92], [92, 62], [62, 70], [70, 40]];
  $('candles').innerHTML = '<path d="M20 100H540" stroke="var(--edge)" stroke-dasharray="4 6"/>' + c.map(([o, k], i) => { const x = 38 + i * 35, top = Math.min(o, k), col = `var(--${k < o ? 'win' : 'loss'})`; return `<path d="M${x} ${top - 12}V${Math.max(o, k) + 11}" stroke="${col}" stroke-width="2"/><rect x="${x - 9}" y="${top}" width="18" height="${Math.abs(o - k)}" rx="2" fill="${col}"/>` }).join('') }

setCurrency(currency); press($('theme'), pref.get('theme', '')); press($('period'), period); press($('unit'), unit);
$('loading').hidden = false;
request('GET', 'state').then(async state => {
  $('loading').hidden = true; $('app').hidden = false; booted = true; cur = draft; keep();
  const has = u => state.entries.some(t => t[u] != null); if (!has(unit) && has(unit === 'r' ? 'pnl' : 'r')) { unit = unit === 'r' ? 'pnl' : 'r'; press($('unit'), unit) }
  await render(state);
}).catch(e => { console.error(e); $('loading').hidden = true; $('fail').textContent = `${offline(e)} Lade die Seite noch einmal.`; $('fail').hidden = false });
