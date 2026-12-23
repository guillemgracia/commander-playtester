'use strict';
const $ = s => document.querySelector(s);
const PIP = {W: '#f7efc4', U: '#4a9ad4', B: '#4a4351', R: '#df5a3c', G: '#3f9a5c'};
const BRACKET = {1: 'Exhibition', 2: 'Core', 3: 'Upgraded', 4: 'Optimized', 5: 'cEDH'};
const BASIC = /^(Snow-Covered )?(Plains|Island|Swamp|Mountain|Forest|Wastes)$/;
const USE = {all: 'All', used: 'Used', theory: 'Theorycrafted'};
let use = USE[localStorage.use] ? localStorage.use : 'all';
const AI = {heuristic: 'Standard AI', mc: 'Look-ahead AI'};
let decks = [], status = {}, current = null, openRun = null, drawn = '';

// Builds elements; strings always become text, never markup.
function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'style') e.style.cssText = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kids.flat().filter(k => k !== null && k !== undefined && k !== false));
  return e;
}
async function api(path, method = 'GET', body) {
  const r = await fetch('/api' + path, {method, headers: body ? {'Content-Type': 'application/json'} : {}, body: body && JSON.stringify(body)});
  if (!r.ok) {
    let m = 'Something went wrong (' + r.status + ')';
    try { const d = (await r.json()).detail; m = typeof d === 'string' ? d : 'Check the values and try again'; } catch {}
    throw Error(m);
  }
  return r.json();
}
const pct = x => x === null || x === undefined ? 'n/a' : Math.round(x * 100) + '%';
const num = (x, d = 1) => x === null || x === undefined ? 'n/a' : x.toFixed(d);
const when = t => new Date(t * 1000).toLocaleString([], {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
const many = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');

function art(d) {
  const c = d.colors;
  const style = c.length > 1 ? `--a:${PIP[c[0]]};--b:${PIP[c[c.length - 1]]}` : c.length ? `--a:${PIP[c[0]]}` : null;
  if (!/^https:\/\//.test(d.art || '')) return h('span', {class: 'art', style});
  const i = h('img', {class: 'art', style, src: d.art, alt: '', loading: 'lazy'});
  i.onerror = () => i.replaceWith(h('span', {class: 'art', style}));
  return i;
}

// ---------- left panel
function drawSide() {
  const q = $('#filter').value.toLowerCase();
  const hit = d => (d.name + ' ' + d.commanders.join(' ')).toLowerCase().includes(q);
  const group = (title, kind) => {
    const list = decks.filter(d => d.kind === kind && hit(d) && (kind !== 'mine' || use === 'all' || d.theorycrafted === (use === 'theory')));
    return list.length ? [title && h('h2', {}, title), ...list.map(d =>
      h('button', {class: 'deck', 'aria-current': String(d.id === current), onclick: () => { location.hash = '#/deck/' + d.id; }},
        art(d), h('span', {}, h('strong', {}, d.name), h('small', {}, d.problems.length ? 'Unfinished: ' + d.problems[0].replace('The deck has ', '') : d.commanders.join(' + '))),
        d.games ? h('b', {title: 'Win rate over ' + many(d.games, 'game')}, pct(d.win_rate)) : ''))] : [];
  };
  const mine = decks.filter(d => d.kind === 'mine' && hit(d)), n = {all: mine.length, theory: mine.filter(d => d.theorycrafted).length};
  n.used = n.all - n.theory;
  for (const b of document.querySelectorAll('#use button')) {
    b.setAttribute('aria-pressed', String(b.dataset.use === use));
    b.textContent = `${USE[b.dataset.use]} ${n[b.dataset.use]}`;
  }
  const none = n.all && !n[use] ? h('p', {class: 'none'}, use === 'theory' ? 'No theorycrafted decks' : 'No used decks') : '';
  const top = $('#decks').scrollTop;
  $('#decks').replaceChildren(none, ...group('', 'mine').filter(Boolean), ...group('Other decks', 'other'), ...group('EDHREC opponents', 'edhrec'));
  $('#decks').scrollTop = top;
  const s = status.sync || {};
  $('#sync').disabled = !!s.running || !status.username;
  $('#syncnote').className = s.error ? 'bad' : '';
  $('#syncnote').textContent = s.running ? 'Syncing with Archidekt' : s.error ? s.error : s.finished ? 'Synced ' + when(s.finished) : '';
  $('#engine').textContent = status.engine ? 'Forge ' + (status.engine.forge_version || '') + ' is ready' : 'The Forge engine is not answering';
}

// ---------- main area
function drawEmpty() {
  const box = h('div', {class: 'empty'});
  if (!status.username) {
    const input = h('input', {id: 'username', required: true, autocomplete: 'off', value: status.username || ''});
    box.append(h('h2', {}, 'Load your decks'), h('p', {class: 'dim'}, 'Enter your Archidekt username. Your public Commander decks appear on the left and stay in sync every day.'),
      h('form', {onsubmit: async e => { e.preventDefault(); await act(() => api('/settings', 'PUT', {username: input.value})); }},
        h('label', {}, 'Archidekt username', input), h('button', {}, 'Load decks')));
  } else {
    box.append(h('h2', {}, decks.length ? 'Pick a deck' : 'No decks yet'), h('p', {class: 'dim'}, decks.length
      ? 'Choose one of your decks to test it against three opponents.'
      : 'Public Commander decks of ' + status.username + ' appear here after a sync. Unlisted or private decks need to be added by link or as text.'));
  }
  $('#main').replaceChildren(box);
}

function resultBlock(s) {
  if (!s.games) return h('p', {class: 'dim'}, 'No games yet for this version of the deck.');
  const [lo, hi] = s.interval, verdict = lo > .25 ? 'Better than an even share of wins.' : hi < .25 ? 'Worse than an even share of wins.'
    : 'Too close to an even share to call. More games will narrow it down.';
  const fact = (k, v) => [h('div', {}, h('dt', {}, k), h('dd', {}, v))];
  return h('div', {},
    h('div', {class: 'result'}, h('div', {}, h('div', {class: 'big'}, pct(s.win_rate)), h('div', {class: 'dim small'}, `${s.wins} of ${many(s.games, 'game')} won`)),
      h('div', {}, h('p', {}, verdict), h('p', {class: 'dim small'}, `The true win rate is likely between ${pct(lo)} and ${pct(hi)}.`),
        h('div', {class: 'scale', 'aria-hidden': 'true'}, h('div', {class: 'track'}),
          h('div', {class: 'range', style: `left:${lo * 100}%;width:${(hi - lo) * 100}%`}), h('div', {class: 'dot', style: `left:${s.win_rate * 100}%`}),
          h('div', {class: 'fair', style: 'left:25%'}), h('span', {}, '25% is an even share')))),
    h('dl', {class: 'facts'}, fact('Average winning turn', num(s.win_turn)), fact('Commander first cast, turn', num(s.commander_turn)),
      fact('Mulligans per game', num(s.mulligans, 2)), fact('Lands by turn 5', num(s.lands_t5)), fact('Short on lands', pct(s.screw)), fact('Flooded with lands', pct(s.flood)), fact('Draws', s.draws)),
    s.failed || s.timed_out ? h('p', {class: 'dim small'}, `Left out: ${many(s.timed_out, 'game')} over the time limit, ${s.failed} failed.`) : null);
}

function runForm(d) {
  if (d.problems.length) return h('p', {class: 'bad'}, d.problems.join('. ') + '. Fix it in Archidekt and sync again.');
  const ais = status.engine?.ais || [];
  const pick = id => h('select', {id}, ...(ais.length ? ais : ['']).map(a => h('option', {value: a}, AI[a] || a || 'Engine offline')));
  const others = decks.filter(x => x.id !== d.id && !x.problems.length);
  const opp = [1, 2, 3].map(i => h('label', {class: 'opp', hidden: true}, 'Opponent ' + i, h('select', {id: 'opp' + i},
    ...others.map((x, j) => h('option', {value: x.id, selected: j === i - 1}, x.name)))));
  const mode = h('select', {id: 'mode', onchange: () => { const own = mode.value === 'decks'; opp.forEach(o => { o.hidden = !own; }); level.hidden = own; }},
    h('option', {value: 'random'}, 'Random EDHREC decks'),
    others.length >= 3 && h('option', {value: 'decks'}, 'Decks I choose'));
  const guess = d.bracket || d.estimate, bracket = h('select', {id: 'bracket'}, h('option', {value: ''}, 'Any'),
    ...Object.entries(BRACKET).map(([n, t]) => h('option', {value: n, selected: +n === guess}, `${n}, ${t}`)));
  const level = h('label', {}, 'Opponents\' bracket', bracket);
  const games = h('input', {id: 'games', type: 'number', min: 1, max: 1000, value: localStorage.games || 20, required: true});
  const ai = pick('ai'), oai = pick('oai'), sub = h('input', {id: 'sub', type: 'checkbox'}), err = h('p', {class: 'bad wide', role: 'alert'});
  const go = h('button', {disabled: !ais.length}, 'Start playtest');
  return h('form', {class: 'form', onsubmit: async e => {
    e.preventDefault(); go.disabled = true; err.textContent = '';
    localStorage.games = games.value;
    try {
      const r = await api('/runs', 'POST', {deck_id: d.id, games: +games.value, ai: ai.value, opponent_ai: oai.value, substitute: sub.checked, bracket: +bracket.value || null,
        opponents: mode.value === 'decks' ? opp.map(o => +o.querySelector('select').value) : []});
      await refresh(true);
    } catch (x) { err.textContent = x.message; go.disabled = false; }
  }}, h('label', {}, 'Games', games), h('label', {}, 'Opponents', mode), level, h('label', {}, 'Your deck is played by', ai), h('label', {}, 'Opponents are played by', oai),
    ...opp, h('label', {class: 'check wide'}, sub, 'Replace cards Forge does not have with basic lands'), h('div', {class: 'row wide'}, go), err);
}

const RUN = {preparing: 'Preparing', running: 'Playing', done: 'Finished', stopped: 'Stopped', failed: 'Could not start'};
function runTable(d) {
  if (!d.runs.length) return h('p', {class: 'dim'}, 'Playtests of this deck will be listed here.');
  return h('div', {class: 'scroll'}, h('table', {}, h('thead', {}, h('tr', {}, ...['Started', 'Opponents', 'Progress', 'Won', ''].map(t => h('th', {}, t)))),
    h('tbody', {}, ...d.runs.map(r => {
      const live = ['preparing', 'running'].includes(r.status);
      return h('tr', {}, h('td', {}, when(r.created)), h('td', {}, r.opponents.mode === 'random' ? 'Random EDHREC' + (r.opponents.bracket ? ', bracket ' + r.opponents.bracket : '') : 'Chosen decks'),
        h('td', {}, live && h('progress', {max: r.games, value: r.finished}), `${RUN[r.status]}, ${r.finished} of ${r.games}`,
          r.note && h('div', {class: 'small ' + (r.status === 'failed' ? 'bad' : 'dim')}, r.note)),
        h('td', {}, r.finished ? `${r.wins} (${pct(r.win_rate)})` : ''),
        h('td', {}, h('div', {class: 'row'}, h('button', {class: 'link', onclick: () => showRun(r.id)}, 'Games'),
          live ? h('button', {class: 'link', onclick: () => act(() => api(`/runs/${r.id}/stop`, 'POST'))}, 'Stop')
            : h('button', {class: 'link', onclick: () => ask('Delete this playtest and its results?', 'Delete', () => api('/runs/' + r.id, 'DELETE'))}, 'Delete'))));
    }))));
}

function versionTable(d) {
  if (d.versions.length < 2) return null;
  return h('section', {}, h('h3', {}, 'Versions of this deck'), h('div', {class: 'scroll'}, h('table', {},
    h('thead', {}, h('tr', {}, ...['Card list from', 'Games', 'Win rate', 'Likely range'].map(t => h('th', {}, t)))),
    h('tbody', {}, ...d.versions.map(v => h('tr', {}, h('td', {}, when(v.created) + (v.current ? ' (current)' : '')), h('td', {}, v.games),
      h('td', {}, pct(v.win_rate)), h('td', {}, v.interval ? `${pct(v.interval[0])} to ${pct(v.interval[1])}` : 'n/a')))))));
}

function cardList(d) {
  const order = ['Commander', 'Creature', 'Planeswalker', 'Battle', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Other', 'Land'], by = {};
  for (const c of d.cards) (by[c.commander ? 'Commander' : c.type] ||= []).push(c);
  const plural = {Sorcery: 'Sorceries', Other: 'Cards', Battle: 'Battles', Commander: 'Commander'};
  return h('div', {class: 'cards'}, ...order.filter(t => by[t]).map(t => h('div', {},
    h('h4', {}, `${plural[t] || t + 's'} (${by[t].reduce((n, c) => n + c.qty, 0)})`),
    h('ul', {}, ...by[t].sort((a, b) => a.name.localeCompare(b.name)).map(c => h('li', {}, c.qty > 1 || BASIC.test(c.name) ? c.qty + ' ' : '',
      h('a', {href: 'https://scryfall.com/search?q=' + encodeURIComponent('!"' + c.name + '"'), target: '_blank', rel: 'noreferrer',
        onmouseenter: e => peek(e, c), onmouseleave: unpeek}, c.name)))))));
}
function unpeek() { $('#peek')?.remove(); }
function peek(e, c) {
  unpeek();
  if (!/^[0-9a-f-]{36}$/.test(c.uid || '')) return;
  const b = e.target.getBoundingClientRect(), i = h('img', {id: 'peek', alt: '', src: `https://cards.scryfall.io/normal/front/${c.uid[0]}/${c.uid[1]}/${c.uid}.jpg`});
  i.onerror = unpeek;
  i.style.left = Math.min(b.right + 12, innerWidth - 260) + 'px';
  i.style.top = Math.max(8, Math.min(b.top - 120, innerHeight - 350)) + 'px';
  document.body.append(i);
}

async function drawDeck(force) {
  const id = current, d = await api('/decks/' + id);
  if (id !== current) return;
  // Redraw only the parts that changed, so a half-filled form survives polling.
  const live = JSON.stringify([d.stats, d.runs, d.versions]), still = JSON.stringify([id, d.cards, d.name, d.problems, status.engine?.ais, decks.length]);
  if (!force && drawn === still + live) return;
  const sameDeck = !force && drawn.startsWith(still);
  drawn = still + live;
  const results = h('section', {id: 'results'}, h('h3', {}, 'How it performs'), resultBlock(d.stats));
  const runs = h('section', {id: 'runs'}, h('h3', {}, 'Playtests'), runTable(d));
  const versions = h('div', {id: 'versions'}, versionTable(d) || '');
  if (sameDeck) { $('#results').replaceWith(results); $('#runs').replaceWith(runs); $('#versions').replaceWith(versions); return; }
  unpeek();
  const by = d.source === 'text' ? 'Pasted list' : d.owner ? 'by ' + d.owner : '';
  $('#main').replaceChildren(
    h('div', {class: 'head'}, art(d), h('div', {}, h('h2', {}, d.name),
      h('p', {}, h('span', {class: 'pips'}, ...d.colors.map(c => h('span', {class: 'pip', style: 'background:' + PIP[c]}))), d.commanders.join(' + ')),
      h('p', {class: 'dim small'}, [d.bracket ? `Bracket ${d.bracket}, ${BRACKET[d.bracket]}` : d.estimate && `Bracket ${d.estimate} by Game Changers count (${d.game_changers.length}), not set in Archidekt`, by].filter(Boolean).join(' · ')),
      h('p', {class: 'small row'}, d.source === 'archidekt' && h('a', {href: 'https://archidekt.com/decks/' + d.source_id, target: '_blank', rel: 'noreferrer', style: 'color:var(--accent)'}, 'Open in Archidekt'),
        d.kind !== 'mine' || d.source === 'text' ? h('button', {class: 'link', onclick: () => ask('Remove ' + d.name + ' from the list?', 'Remove', async () => {
          await api('/decks/' + d.id, 'DELETE'); location.hash = ''; })}, 'Remove') : ''))),
    h('section', {style: 'margin-top:0'}, h('h3', {}, 'New playtest'), runForm(d)), results, runs, versions,
    h('section', {}, h('h3', {}, 'Card list'), cardList(d)));
}

// ---------- dialogs
function dialog(cls, ...kids) {
  const d = $('#dialog'); d.className = cls; d.replaceChildren(...kids);
  if (!d.open) d.showModal();
}
const close = () => $('#dialog').close();
const cancel = (t = 'Cancel') => h('button', {type: 'button', class: 'quiet', onclick: close}, t);
function ask(text, yes, fn) {
  dialog('', h('h3', {}, text), h('div', {class: 'row'}, h('button', {onclick: () => { close(); act(fn); }}, yes), cancel()));
}
async function act(fn) {
  try { await fn(); } catch (e) { dialog('', h('h3', {}, e.message), cancel('Close')); }
  await refresh(true);
}
async function showRun(id) {
  openRun = id;
  let r;
  try { r = await api('/runs/' + id); } catch { return; }
  if (openRun !== id) return;
  const row = g => {
    const res = g.result, live = {waiting: 'Waiting', sent: 'Playing', stopped: 'Stopped', failed: 'Failed'}[g.status];
    const won = res && (res.timed_out ? 'Over the time limit' : res.winner === null || res.winner === undefined ? 'Draw' : g.seats[res.winner].name + (res.winner === g.hero ? ' (you)' : ''));
    return h('tr', {}, h('td', {}, g.idx + 1), h('td', {}, won || live, g.error && h('div', {class: 'bad small'}, g.error)), h('td', {}, res ? Math.max(...res.seats.map(s => s.own_turns || 0)) || '' : ''),
      h('td', {class: 'small'}, g.seats.filter((_, i) => i !== g.hero).map(s => s.name).join(', ')),
      h('td', {}, g.has_log ? h('button', {class: 'link', onclick: () => showLog(g.id, id)}, 'Log') : ''));
  };
  dialog('log', h('h3', {}, `Playtest from ${when(r.created)}`), h('div', {class: 'scroll'}, h('table', {}, h('thead', {}, h('tr', {}, ...['Game', 'Winner', 'Turns', 'Opponents', ''].map(t => h('th', {}, t)))),
    h('tbody', {}, ...r.game_list.map(row)))), r.game_list.length ? '' : h('p', {class: 'dim'}, r.note || 'The games are being prepared.'), cancel('Close'));
}
async function showLog(id, run) {
  const text = await (await fetch(`/api/games/${id}/log`)).text();
  dialog('log', h('h3', {}, 'Game log'), h('pre', {}, text), h('div', {class: 'row'}, h('button', {onclick: () => showRun(run)}, 'Back to games'), cancel('Close')));
}
function showAdd() {
  const f = {}, field = (k, label, tag = 'input', p = {}) => h('label', {}, label, f[k] = h(tag, {id: 'add-' + k, ...p}));
  const bracket = () => h('label', {}, 'Bracket', f.bracket = h('select', {id: 'add-bracket'}, h('option', {value: ''}, 'Not set'), ...Object.entries(BRACKET).map(([n, t]) => h('option', {value: n}, `${n}, ${t}`))));
  const views = {
    link: () => [field('link', 'Archidekt link', 'input', {placeholder: 'https://archidekt.com/decks/...', required: true})],
    text: () => [field('name', 'Deck name', 'input', {required: true}), field('commander', 'Commander (partners joined with +)'), bracket(),
      field('text', 'Card list', 'textarea', {rows: 9, placeholder: '1 Sol Ring\n1 Arcane Signet', required: true})],
    edhrec: () => [field('edhrec', 'Commander', 'input', {required: true}), bracket()],
  };
  const body = h('div', {style: 'display:grid;gap:14px'}), err = h('p', {class: 'bad', role: 'alert'}), mine = h('input', {type: 'checkbox', id: 'add-mine'});
  const mineRow = h('label', {class: 'check'}, mine, 'This is my deck');
  const from = h('select', {id: 'add-from', onchange: () => draw()}, h('option', {value: 'link'}, 'An Archidekt link'), h('option', {value: 'text'}, 'A pasted card list'), h('option', {value: 'edhrec'}, "EDHREC's average deck"));
  const draw = () => { for (const k in f) delete f[k]; body.replaceChildren(...views[from.value]()); mineRow.hidden = from.value === 'edhrec'; };
  draw();
  const go = h('button', {}, 'Add deck');
  dialog('', h('h3', {}, 'Add a deck'), h('form', {onsubmit: async e => {
    e.preventDefault(); go.disabled = true; err.textContent = '';
    const data = {mine: mine.checked};
    for (const k in f) if (f[k].value) data[k] = k === 'bracket' ? +f[k].value : f[k].value;
    try { const r = await api('/decks', 'POST', data); close(); location.hash = '#/deck/' + r.id; await refresh(true); }
    catch (x) { err.textContent = x.message; go.disabled = false; }
  }}, h('label', {}, 'From', from), body, mineRow, err, h('div', {class: 'row'}, go, cancel())));
}

// ---------- refresh
async function refresh(force) {
  try { [status, decks] = await Promise.all([api('/status'), api('/decks')]); }
  catch { $('#engine').textContent = 'The app is not answering'; return; }
  drawSide();
  if (current) {
    try { await drawDeck(force); } catch { current = null; location.hash = ''; }
  } else if (force || drawn !== 'empty' + status.username + decks.length) { drawn = 'empty' + status.username + decks.length; drawEmpty(); }
}
function route() {
  const m = location.hash.match(/^#\/deck\/(\d+)$/);
  current = m ? +m[1] : null; openRun = null; drawn = '';
  refresh(true).then(() => { if (current && innerWidth <= 760) $('#main').scrollIntoView(); });
}
$('#dialog').addEventListener('close', () => { openRun = null; });
$('#filter').addEventListener('input', drawSide);
$('#use').addEventListener('click', e => { const v = e.target.dataset.use; if (v) { use = localStorage.use = v; drawSide(); } });
$('#sync').addEventListener('click', () => act(() => api('/sync', 'POST')));
$('#add').addEventListener('click', showAdd);
addEventListener('hashchange', route);
setInterval(() => { if (!document.hidden) refresh(false); }, 4000);
route();
