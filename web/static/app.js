'use strict';
const $ = s => document.querySelector(s);
const PIP = {W: '#f7efc4', U: '#4a9ad4', B: '#4a4351', R: '#df5a3c', G: '#3f9a5c'};
const BRACKET = {1: 'Exhibition', 2: 'Core', 3: 'Upgraded', 4: 'Optimized', 5: 'cEDH'};
const BASIC = /^(Snow-Covered )?(Plains|Island|Swamp|Mountain|Forest|Wastes)$/;
const PAGES = {};     // pages that aren't a deck, by hash: {draw(force)}. settings.js and library.js fill it
let page = null;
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
const KNOWS = 'Share of the cards the playtest AI can play. 100% means it has no card known to cause trouble.';
function drawSide() {
  const q = $('#filter').value.toLowerCase();
  const hit = d => (d.name + ' ' + d.commanders.join(' ')).toLowerCase().includes(q);
  // One group per Archidekt user, then the decks that belong to none. Theorycrafted decks stay out.
  const users = status.users || [], groups = new Map([...users, 'Other decks', 'EDHREC decks'].map(u => [u, []]));
  const known = name => users.find(u => u.toLowerCase() === (name || '').toLowerCase());
  for (const d of decks) {
    if (d.theorycrafted || !hit(d)) continue;
    groups.get(d.kind === 'edhrec' ? 'EDHREC decks' : known(d.owner) || (d.kind === 'mine' && known(status.username)) || 'Other decks').push(d);
  }
  const deck = d => h('button', {class: 'deck', 'aria-current': String(d.id === current), onclick: () => { location.hash = '#/deck/' + d.id; }},
    art(d), h('span', {}, h('strong', {}, d.name), h('small', {}, d.problems.length ? 'Unfinished: ' + d.problems[0].replace('The deck has ', '') : d.commanders.join(' + '))),
    h('span', {class: 'nums'}, d.ai && h('small', {class: d.ai.knows < 100 ? '' : 'full', title: d.ai.commander.length ? ability(d) : KNOWS}, `AI ${d.ai.knows}%${d.ai.commander.length ? ' !' : ''}`), d.games ? h('b', {title: 'Won, over ' + many(d.games, 'game')}, `Won ${pct(d.win_rate)}`) : ''));
  const list = [...groups].filter(([, l]) => l.length).flatMap(([title, l]) => [h('h2', {}, title, h('span', {}, l.length)), ...l.map(deck)]);
  const top = $('#decks').scrollTop;
  $('#decks').replaceChildren(...(list.length || !decks.length ? list : [h('p', {class: 'none'}, q ? 'No deck matches' : 'No decks in use')]));
  $('#decks').scrollTop = top;
  const s = status.sync || {};
  $('#sync').disabled = !!s.running || !status.users?.length;
  $('#syncnote').className = s.error ? 'bad' : '';
  $('#syncnote').textContent = s.running ? 'Syncing with Archidekt' : s.error ? s.error : s.finished ? 'Synced ' + when(s.finished) : '';
  const c = status.collection || {};
  $('#collection').className = c.error ? 'bad' : '';
  $('#collection').textContent = c.running ? `Reading ${c.user === status.username ? 'your collection' : 'the collection of ' + c.user}, ${c.done.toLocaleString()} of ${(c.total || 0).toLocaleString()}` : c.error ? c.error
    : c.cards ? `Collection: ${c.cards.toLocaleString()} cards` : '';
  $('#engine').textContent = status.engine ? 'Forge ' + (status.engine.forge_version || '') + ' is ready' : 'The Forge engine is not answering';
}

// ---------- main area
function drawEmpty() {
  const box = h('div', {class: 'empty'});
  if (!status.username) {
    const input = h('input', {id: 'username', required: true, autocomplete: 'off', value: status.username || ''});
    box.append(h('h2', {}, 'Load your decks'), h('p', {class: 'dim'}, 'Enter your Archidekt username. Your public Commander decks appear on the left and stay in sync every day.'),
      h('form', {onsubmit: async e => { e.preventDefault(); await act(() => api('/archidekt/users', 'POST', {username: input.value})); }},
        h('label', {}, 'Archidekt username', input), h('button', {}, 'Load decks')));
  } else {
    box.append(h('h2', {}, decks.length ? 'Pick a deck' : 'No decks yet'), h('p', {class: 'dim'}, decks.length
      ? 'Choose one of your decks to test it against three opponents.'
      : 'Public Commander decks of ' + status.username + ' appear here after a sync. Unlisted or private decks need to be added by link or as text.'));
  }
  $('#main').replaceChildren(box);
}

const aiName = id => (status.engine?.ai_details || []).find(a => a.id === id)?.label || id;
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
    s.failed || s.timed_out ? h('p', {class: 'dim small'}, `Left out: ${many(s.timed_out, 'game')} over the time limit, ${s.failed} failed.`) : null,
    ...s.stand_ins.map(a => h('p', {class: 'bad small'}, `Forge made ${pct(a.share)} of the decisions for ${aiName(a.ai)}, so these results say little about that AI.${a.problem ? ' Last problem: ' + a.problem : ''}`)),
    s.by_players.length > 1 && h('div', {class: 'scroll', style: 'margin-top:20px'}, h('table', {}, h('thead', {}, h('tr', {}, ...['Your deck played by', 'Opponents played by', 'Games', 'Win rate', 'Likely range'].map(t => h('th', {}, t)))),
      h('tbody', {}, ...s.by_players.map(p => h('tr', {}, h('td', {}, aiName(p.ai)), h('td', {}, aiName(p.opponent_ai)), h('td', {}, p.games), h('td', {}, pct(p.win_rate)), h('td', {}, `${pct(p.interval[0])} to ${pct(p.interval[1])}`)))))));
}

function runForm(d) {
  if (d.problems.length) return h('p', {class: 'bad'}, d.problems.join('. ') + '. Fix it in Archidekt and sync again.');
  const ais = (status.engine?.ais || []).map(id => ({id, label: id, ...(status.engine.ai_details || []).find(a => a.id === id)}));
  const about = h('p', {class: 'dim small wide'});
  const pick = (id, key) => h('select', {id, onchange: e => { localStorage[key] = e.target.value; tell(); }}, ...(ais.length ? ais : [{id: '', label: 'Engine offline'}]).map(a =>
    h('option', {value: a.id, selected: localStorage[key] === a.id}, a.label)));
  const tell = () => { about.textContent = [...new Set([ai.value, oai.value])].map(v => ais.find(a => a.id === v)).filter(a => a?.description).map(a => `${a.label}: ${a.description}`).join(' '); };
  const others = decks.filter(x => x.id !== d.id && !x.problems.length);
  const opp = [1, 2, 3].map(i => h('label', {class: 'opp', hidden: true}, 'Opponent ' + i, h('select', {id: 'opp' + i},
    ...others.map((x, j) => h('option', {value: x.id, selected: j === i - 1}, x.name + (x.ai ? ` (AI ${x.ai.knows}%)` : ''))))));
  const mode = h('select', {id: 'mode', onchange: () => { const own = mode.value === 'decks'; opp.forEach(o => { o.hidden = !own; }); level.hidden = own; }},
    h('option', {value: 'random'}, 'EDHREC, AI 100%'),
    others.length >= 3 && h('option', {value: 'decks'}, 'Decks I choose'));
  const guess = d.my_bracket || d.bracket || d.estimate, bracket = h('select', {id: 'bracket'}, h('option', {value: ''}, 'Any'),
    ...Object.entries(BRACKET).map(([n, t]) => h('option', {value: n, selected: +n === guess}, `${n}, ${t}`)));
  const level = h('label', {}, 'Opponents\' bracket', bracket);
  const games = h('input', {id: 'games', type: 'number', min: 1, max: 1000, value: localStorage.games || 20, required: true});
  const ai = pick('ai', 'ai'), oai = pick('oai', 'oai'), sub = h('input', {id: 'sub', type: 'checkbox'}), err = h('p', {class: 'bad wide', role: 'alert'});
  const go = h('button', {disabled: !ais.length}, 'Start playtest');
  tell();
  return h('form', {class: 'form', onsubmit: async e => {
    e.preventDefault(); go.disabled = true; err.textContent = '';
    localStorage.games = games.value;
    try {
      const r = await api('/runs', 'POST', {deck_id: d.id, games: +games.value, ai: ai.value, opponent_ai: oai.value, substitute: sub.checked, bracket: +bracket.value || null,
        opponents: mode.value === 'decks' ? opp.map(o => +o.querySelector('select').value) : []});
      await refresh(true);
    } catch (x) { err.textContent = x.message; go.disabled = false; }
  }}, h('label', {}, 'Games', games), h('label', {}, 'Opponents', mode), level, h('label', {}, 'Your deck is played by', ai), h('label', {}, 'Opponents are played by', oai),
    about, d.ai && h('p', {class: 'dim small wide'}, ability(d) + (d.ai.weak.length && !d.ai.commander.length ? ' Its results may come out lower than the deck deserves.' : '')), ...opp, h('label', {class: 'check wide'}, sub, 'Replace cards Forge does not have with basic lands'), h('div', {class: 'row wide'}, go), err);
}

const RUN = {preparing: 'Preparing', running: 'Playing', done: 'Finished', stopped: 'Stopped', failed: 'Could not start'};
function runTable(d) {
  if (!d.runs.length) return h('p', {class: 'dim'}, 'Playtests of this deck will be listed here.');
  return h('div', {class: 'scroll'}, h('table', {}, h('thead', {}, h('tr', {}, ...['Started', 'Opponents', 'Progress', 'Won', ''].map(t => h('th', {}, t)))),
    h('tbody', {}, ...d.runs.map(r => {
      const live = ['preparing', 'running'].includes(r.status);
      return h('tr', {}, h('td', {}, when(r.created)), h('td', {}, h('div', {class: 'small dim'}, r.ai === r.opponent_ai ? aiName(r.ai) : `${aiName(r.ai)} against ${aiName(r.opponent_ai)}`), r.opponents.mode === 'random' ? 'Random EDHREC' + (r.opponents.bracket ? ', bracket ' + r.opponents.bracket : '') : 'Chosen decks'),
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

// ---------- card view, laid out like Archidekt
const VIEW = {as: {stacks: 'Stacks', grid: 'Grid', text: 'Text'},
  group: {category: 'Category', type: 'Type', cmc: 'Mana value', color: 'Color'},
  sort: {name: 'Name', cmc: 'Mana value', price: 'Price'}};
const view = {as: 'stacks', group: 'category', sort: 'name', ...JSON.parse(localStorage.view || '{}')};
const TYPES = ['Creature', 'Planeswalker', 'Battle', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Other', 'Land'];
const COLORS = {W: 'White', U: 'Blue', B: 'Black', R: 'Red', G: 'Green'};
const euro = x => x ? x.toLocaleString([], {style: 'currency', currency: 'EUR'}) : '';
const total = l => l.reduce((n, c) => n + c.qty, 0);
const cost = l => l.reduce((n, c) => n + c.qty * (c.price || 0), 0);
const image = (uid, size = 'normal') => /^[0-9a-f-]{36}$/.test(uid || '') ? `https://cards.scryfall.io/${size}/front/${uid[0]}/${uid[1]}/${uid}.jpg` : null;

function symbols(text) {    // {2}{W/U} as mana symbols
  return (text || '').split(/(\{[^{}]+\})/).map(p => {
    const m = p.match(/^\{(.+)\}$/);
    return m ? h('span', {class: 'mana', style: PIP[m[1][0]] && `background:${PIP[m[1][0]]};color:${m[1][0] === 'W' ? '#1d1829' : '#fff'}`}, m[1]) : p;
  });
}
function groupOf(c) {
  if (c.commander) return 'Commander';
  if (view.group === 'type') return c.type;
  if (view.group === 'cmc') return c.type === 'Land' ? 'Land' : 'Mana value ' + (c.cmc ?? 0);
  if (view.group === 'color') return c.type === 'Land' ? 'Land' : !c.colors ? 'Colorless' : c.colors.length > 1 ? 'Multicolor' : COLORS[c.colors];
  return c.category || c.type;
}
function rank(name) {
  const known = ['Commander', ...Object.values(COLORS), 'Multicolor', 'Colorless'].indexOf(name);
  if (known >= 0) return known;
  if (name.startsWith('Mana value ')) return 10 + +name.slice(11);
  if (/^lands?$/i.test(name)) return 999;
  return view.group === 'type' ? 100 + TYPES.indexOf(name) : 500;
}
const WEAK = 'The playtest AI plays this card badly and often leaves it in hand.', LACKS = 'Forge does not have this card, so the deck cannot be played with it.';
let weakHere = new Map();      // of the open deck, for the card dialog
const aiMark = (c, cls = '') => (c.weak || c.lacks) && h('span', {class: 'weak' + cls, title: c.lacks ? LACKS : WEAK}, 'AI');
// "The playtest AI can play 97% of this deck. It plays 2 cards badly and Forge lacks 1."
function ability(d) {
  if (!d.ai) return '';
  const {knows, weak, lacks, commander} = d.ai;
  return `The playtest AI can play ${knows}% of this deck. ` + (knows === 100 && !weak.length && !lacks.length ? 'None of its cards is known to cause trouble.'
    : [weak.length && `It plays ${many(weak.length, 'card')} badly and often leaves ${weak.length === 1 ? 'it' : 'them'} in hand.`, lacks.length && `Forge does not have ${lacks.join(', ')}.`,
      commander.length && `That includes the commander, ${commander.join(' and ')}, so expect much worse results than ${knows}% suggests.`].filter(Boolean).join(' '));
}
function face(c) {
  const src = image(c.uid), label = c.qty > 1 ? c.qty + ' ' + c.name : c.name;
  const b = h('button', {class: 'card' + (src ? '' : ' blank'), title: c.name, 'aria-label': label, onclick: () => showCard(c.name)}, src ? '' : label);
  if (src) { const i = h('img', {src, alt: '', loading: 'lazy'}); i.onerror = () => { i.remove(); b.classList.add('blank'); b.prepend(label); }; b.append(i); }
  if (c.qty > 1 && src) b.append(h('span', {class: 'qty'}, c.qty));
  if (c.owned === 0 && !BASIC.test(c.name)) b.append(h('span', {class: 'missing', title: 'Not in your collection'}));
  b.append(aiMark(c, c.qty > 1 && src ? ' low' : '') || '');
  return b;
}
function curve(cards) {
  const spells = cards.filter(c => c.type !== 'Land'), n = Array(8).fill(0);
  for (const c of spells) n[Math.min(7, Math.floor(c.cmc || 0))] += c.qty;
  const top = Math.max(...n, 1), avg = spells.reduce((s, c) => s + c.qty * (c.cmc || 0), 0) / (total(spells) || 1);
  return h('div', {class: 'curve'}, h('div', {class: 'bars', role: 'img', 'aria-label': 'Mana curve: ' + n.map((x, i) => `${i === 7 ? '7+' : i}: ${x}`).join(', ')},
    ...n.map((x, i) => h('div', {}, h('small', {}, x || ''), h('i', {style: `height:${x / top * 56}px`}), h('small', {}, i === 7 ? '7+' : i)))),
    h('p', {class: 'small dim'}, `Average mana value ${avg.toFixed(2)}`));
}
function cardList(d) {
  const by = {}, box = h('div', {class: view.as});
  for (const c of d.cards) (by[groupOf(c)] ||= []).push(c);
  const order = (a, b) => (view.sort === 'cmc' ? (a.cmc || 0) - (b.cmc || 0) : view.sort === 'price' ? (b.price || 0) - (a.price || 0) : 0) || a.name.localeCompare(b.name);
  for (const g of Object.keys(by).sort((a, b) => rank(a) - rank(b) || a.localeCompare(b))) {
    const list = by[g].sort(order);
    box.append(h('div', {class: 'pile'}, h('h4', {}, g, h('span', {}, `${total(list)}${cost(list) ? ' · ' + euro(cost(list)) : ''}`)),
      view.as === 'text'
        ? h('ul', {}, ...list.map(c => h('li', {}, h('span', {class: 'n'}, c.qty), h('button', {class: 'name', onclick: () => showCard(c.name), onmouseenter: e => peek(e, c), onmouseleave: unpeek}, c.name, aiMark(c)),
          h('span', {class: 'dim'}, euro(c.price)))))
        : h('div', {class: 'cards'}, ...list.map(c => face(c)))));
  }
  const pick = (key, label) => h('label', {}, label, h('select', {id: 'view-' + key, onchange: e => { view[key] = e.target.value; localStorage.view = JSON.stringify(view); drawDeck(true); }},
    ...Object.entries(VIEW[key]).map(([v, t]) => h('option', {value: v, selected: view[key] === v}, t))));
  const lack = d.cards.filter(c => c.owned === 0 && !BASIC.test(c.name));
  return h('div', {}, h('div', {class: 'tools'}, pick('as', 'View as'), pick('group', 'Group by'), pick('sort', 'Sort by'), curve(d.cards)),
    h('p', {class: 'small dim'}, `${many(total(d.cards), 'card')}, about ${euro(cost(d.cards)) || 'no price'} on Cardmarket.` +
      (status.collection?.cards ? ` ${lack.length ? many(lack.length, 'card') + ' not in your collection' + (view.as === 'text' ? '.' : ', marked in yellow.') : 'You own all of it.'}` : '')),
    d.ai && h('p', {class: 'small dim'}, ability(d), d.ai.knows < 100 && [' Marked ', h('span', {class: 'weak'}, 'AI'), '.']), box);
}
async function showCard(name) {
  unpeek();
  let c;
  try { c = await api('/card?name=' + encodeURIComponent(name)); } catch (e) { return dialog('', h('h3', {}, name), h('p', {}, e.message), cancel('Close')); }
  const src = image(c.uid);
  dialog('one', h('div', {class: 'detail'}, src && h('img', {src, alt: c.name}), h('div', {}, h('h3', {}, c.name), h('p', {class: 'dim'}, ...symbols(c.mana), ' ', c.type_line),
    h('p', {class: 'rules'}, ...symbols(c.text)), h('p', {}, c.owned ? (c.owners.length === 1 && c.owners[0].user === status.username ? `You own ${c.owned}.` : `In the collection of ${c.owners.map(o => `${o.user === status.username ? 'you' : o.user} (${o.qty})`).join(', ')}.`) : c.owned === 0 ? 'Not in your collection.' : '', c.price ? ` From ${euro(c.price)} on Cardmarket.` : ''),
    c.game_changer && h('p', {}, 'Game Changer'), current && weakHere.has(c.name) && h('p', {}, weakHere.get(c.name)),
    h('p', {class: 'row'}, h('a', {href: 'https://scryfall.com/search?q=' + encodeURIComponent('!"' + c.name + '"'), target: '_blank', rel: 'noreferrer'}, 'Open in Scryfall'), cancel('Close')))));
}
function unpeek() { $('#peek')?.remove(); }
function peek(e, c) {
  unpeek();
  const src = image(c.uid);
  if (!src || !matchMedia('(hover:hover)').matches) return;
  const b = e.target.getBoundingClientRect(), i = h('img', {id: 'peek', alt: '', src});
  i.onerror = unpeek;
  i.style.left = Math.max(8, Math.min(b.right + 12, innerWidth - 260)) + 'px';
  i.style.top = Math.max(8, Math.min(b.top - 120, innerHeight - 350)) + 'px';
  document.body.append(i);
}

// ---------- suggestions
function suggestionList(d) {
  const groups = {open: 'To decide', accepted: 'Accepted', dismissed: 'Dismissed'};
  const act1 = (s, st) => () => act(() => api('/suggestions/' + s.id, 'POST', {status: st}));
  const thumb = (info, name, word) => h('button', {class: 'swap ' + word.toLowerCase(), onclick: () => showCard(name)},
    image(info?.uid) ? h('img', {src: image(info.uid, 'small'), alt: '', loading: 'lazy'}) : h('span', {class: 'noimg'}), h('span', {}, h('small', {}, word), h('b', {}, name)));
  if (!d.suggestions.length) return h('div', {class: 'none-yet'}, h('p', {}, 'No suggestions yet. Tell the agent what you want from this deck, and its ideas appear here.'),
    h('button', {onclick: () => toggleChat(true)}, 'Open the chat'));
  return h('div', {}, ...Object.entries(groups).map(([k, title]) => {
    const list = d.suggestions.filter(s => s.status === k);
    if (!list.length) return null;
    const text = list.filter(s => !s.applied).flatMap(s => [s.add_card && '+1 ' + s.add_card, s.cut_card && '-1 ' + s.cut_card]).filter(Boolean).join('\n');
    return h('section', {class: 'sugs'}, h('h3', {}, `${title} (${list.length})`), k === 'accepted' && text && h('p', {class: 'row small'}, 'Make these changes in Archidekt, then sync.',
      h('button', {class: 'link', onclick: e => copy(text, e.target)}, 'Copy list')),
      ...list.map(s => h('article', {}, h('div', {class: 'pair'}, s.add_card && thumb(s.add, s.add_card, 'Add'), s.cut_card && thumb(s.cut, s.cut_card, 'Cut')),
        h('div', {}, h('p', {}, ...rich(s.reason)), h('p', {class: 'small dim'}, [s.add_card && (s.owned ? `You own ${s.owned}` : [s.owned === 0 && 'Not owned', s.add?.price && 'from ' + euro(s.add.price)].filter(Boolean).join(', ')), s.applied && 'Already in the deck'].filter(Boolean).join(' · ')),
          h('div', {class: 'row'}, k === 'open' ? [h('button', {onclick: act1(s, 'accepted')}, 'Accept'), h('button', {class: 'quiet', onclick: act1(s, 'dismissed')}, 'Dismiss')]
            : h('button', {class: 'link', onclick: act1(s, 'open')}, 'Undo'))))));
  }).filter(Boolean));
}
async function copy(text, b) {
  try { await navigator.clipboard.writeText(text); b.textContent = 'Copied'; }
  catch { dialog('', h('h3', {}, 'Copy this list'), h('pre', {}, text), cancel('Close')); }   // plain http has no clipboard access
}

// ---------- chat
let chatOpen = false, chatDeck = null, chatDrawn = '', chatTimer = 0, chatBusy = false;
function rich(text) {      // **bold** and [[Card]]; everything else stays text
  return text.split(/(\*\*[^*]+\*\*|\[\[[^\[\]]+\]\])/).map(p => p.startsWith('**') && p.length > 4 ? h('b', {}, ...rich(p.slice(2, -2)))
    : p.startsWith('[[') && p.endsWith(']]') ? h('button', {class: 'link', onclick: () => showCard(p.slice(2, -2))}, p.slice(2, -2)) : p);
}
function prose(text) {
  const out = [];
  for (const line of text.split('\n')) {
    const item = line.match(/^\s*(?:[-*]|\d+\.)\s+(.*)/);
    if (item) { if (out.at(-1)?.tagName !== 'UL') out.push(h('ul', {})); out.at(-1).append(h('li', {}, ...rich(item[1]))); }
    else if (line.trim()) out.push(h('p', {}, ...rich(line.replace(/^#+\s*/, ''))));
  }
  return out;
}
function toggleChat(open = !chatOpen) {
  chatOpen = open && !!current;
  document.body.classList.toggle('chatting', chatOpen);
  $('#chat').hidden = !chatOpen;
  if (chatOpen) { chatDrawn = ''; pollChat().then(() => $('#say')?.focus()); } else clearTimeout(chatTimer);
}
function drawChatFrame() {
  const text = h('textarea', {id: 'say', rows: 2, placeholder: 'What do you want from this deck?', 'aria-label': 'Message', onkeydown: e => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && matchMedia('(hover:hover)').matches) { e.preventDefault(); e.target.form.requestSubmit(); } }});
  $('#chat').replaceChildren(h('header', {}, h('h2', {}, 'Deck chat'), h('div', {class: 'row'},
    h('button', {class: 'quiet', onclick: () => ask('Start a new chat? The agent forgets this one, the suggestions stay.', 'New chat', async () => { await api(`/decks/${current}/chat/new`, 'POST'); chatDrawn = ''; await pollChat(); })}, 'New'),
    h('button', {class: 'quiet', onclick: () => toggleChat(false)}, 'Close'))),
    h('label', {class: 'model'}, 'Model', h('select', {id: 'model', onchange: e => api('/chat/model', 'PUT', {model: e.target.value}).catch(() => {})})), h('p', {id: 'usage', class: 'dim small'}),
    h('div', {id: 'log', role: 'log'}), h('form', {onsubmit: async e => {
      e.preventDefault();
      const say = text.value.trim();
      if (chatBusy) return api(`/decks/${current}/chat/stop`, 'POST');
      if (!say) return;
      text.value = '';
      try { await api(`/decks/${current}/chat`, 'POST', {text: say}); } catch (x) { text.value = say; dialog('', h('h3', {}, x.message), cancel('Close')); }
      await pollChat();
    }}, text, h('button', {id: 'send'}, 'Send')));
}
async function pollChat() {
  clearTimeout(chatTimer);
  if (!chatOpen || !current) return;
  const id = current;
  let c;
  try { c = await api(`/decks/${id}/chat`); } catch { chatTimer = setTimeout(pollChat, 5000); return; }
  if (id !== current || !chatOpen) return;
  if (chatDeck !== id || !$('#log')) { chatDeck = id; chatDrawn = ''; drawChatFrame(); }
  const now = JSON.stringify(c), wasBusy = chatBusy;
  chatBusy = c.busy;
  if (now !== chatDrawn) {
    chatDrawn = now;
    $('#model').replaceChildren(...Object.entries(c.models).map(([v, t]) => h('option', {value: v, selected: v === c.model}, t)));
    const used = [['five_hour', '5 hours'], ['seven_day', 'week']].filter(([k]) => c.usage[k]?.utilization != null)
      .map(([k, name]) => `${pct(c.usage[k].utilization)} of the ${name} (resets ${new Date(c.usage[k].resetsAt * 1000).toLocaleString([], {weekday: 'short', hour: '2-digit', minute: '2-digit'})})`);
    $('#usage').textContent = used.length ? 'Claude plan used: ' + used.join(', ') : '';
    const log = $('#log'), atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 80, first = !log.childElementCount;
    const rows = [];
    for (const m of c.messages) {
      if (m.text) rows.push(h('div', {class: 'msg ' + m.role}, ...(m.role === 'user' ? [h('p', {}, m.text)] : prose(m.text))));
      if (m.did.length) rows.push(h('p', {class: 'did'}, [...new Set(m.did)].join(', ')));
    }
    if (c.partial) rows.push(h('div', {class: 'msg assistant'}, ...prose(c.partial)));
    if (c.busy) rows.push(h('p', {class: 'did'}, (c.doing || 'Writing') + '…'));
    if (c.error) rows.push(h('p', {class: 'bad'}, c.error));
    if (!c.enabled) rows.push(h('p', {}, 'The chat needs your Claude account. Run "claude setup-token" on a computer with Claude Code and set CLAUDE_CODE_OAUTH_TOKEN in Portainer.'));
    else if (!rows.length) rows.push(h('p', {class: 'dim'}, 'The agent sees this deck, its playtests and your collection. Tell it what you want: a theme, a power level, a budget, cards that must stay.'));
    log.replaceChildren(...rows);
    if (atEnd || first) log.scrollTop = log.scrollHeight;
    $('#send').textContent = c.busy ? 'Stop' : 'Send';
    $('#send').disabled = !c.enabled;
  }
  if (wasBusy && !c.busy) refresh(false);
  chatTimer = setTimeout(pollChat, c.busy ? 900 : 5000);
}

const TABS = {cards: 'Cards', tests: 'Playtests', suggestions: 'Suggestions'};
let tab = 'cards';
async function drawDeck(force) {
  const id = current, d = await api('/decks/' + id);
  if (id !== current) return;
  weakHere = new Map(d.cards.filter(c => c.weak || c.lacks).map(c => [c.name, c.lacks ? LACKS : WEAK]));
  const open = d.suggestions.filter(s => s.status === 'open').length;
  // Redraw only what changed, so a half-filled form and the scroll position survive polling.
  const still = JSON.stringify([id, tab, d.name, d.problems, d.bracket, d.my_bracket, d.theorycrafted, tab === 'tests' ? [d.ai, status.engine?.ais, status.engine?.ai_details, decks.length] : [d.cards, status.collection?.cards]]);
  const live = JSON.stringify([open, tab === 'tests' ? [d.stats, d.runs, d.versions] : tab === 'suggestions' ? d.suggestions : 0]);
  if (!force && drawn === still + live) return;
  const same = !force && drawn.startsWith(still);
  drawn = still + live;
  const tabs = h('div', {class: 'tabs', role: 'tablist'}, ...Object.entries(TABS).map(([k, t]) => h('button', {role: 'tab', 'aria-selected': String(k === tab), onclick: () => { tab = k; drawDeck(true); }},
    t, k === 'suggestions' && open ? h('span', {class: 'count'}, open) : '')), h('button', {class: 'talk', onclick: () => toggleChat()}, 'Chat'));
  const results = () => h('section', {id: 'results'}, h('h3', {}, 'How it performs'), resultBlock(d.stats));
  const runs = () => h('section', {id: 'runs'}, h('h3', {}, 'Playtests'), runTable(d));
  const versions = () => h('div', {id: 'versions'}, versionTable(d) || '');
  if (same) {
    $('.tabs').replaceWith(tabs);
    if (tab === 'tests') { $('#results').replaceWith(results()); $('#runs').replaceWith(runs()); $('#versions').replaceWith(versions()); }
    if (tab === 'suggestions') $('#body').replaceChildren(suggestionList(d));
    return;
  }
  unpeek();
  const by = d.source === 'text' ? 'Pasted list' : d.owner ? 'by ' + d.owner : '';
  const auto = d.bracket ? `${d.bracket}, ${BRACKET[d.bracket]}` + (d.source === 'archidekt' ? ' (from Archidekt)' : '') : d.estimate ? `${d.estimate}, a guess from ${many(d.game_changers.length, 'Game Changer')}` : 'Not set';
  const bracket = h('label', {class: 'level'}, 'Bracket', h('select', {id: 'my-bracket', onchange: e => act(() => api(`/decks/${d.id}/bracket`, 'PUT', {bracket: +e.target.value || null}))},
    h('option', {value: ''}, auto), ...Object.entries(BRACKET).map(([n, t]) => h('option', {value: n, selected: +n === d.my_bracket}, `${n}, ${t}`))));
  const body = h('div', {id: 'body'});
  if (tab === 'cards') body.append(cardList(d));
  if (tab === 'tests') body.append(h('section', {}, h('h3', {}, 'New playtest'), runForm(d)), results(), runs(), versions());
  if (tab === 'suggestions') body.append(suggestionList(d));
  $('#main').replaceChildren(h('div', {class: 'head'}, art(d), h('div', {}, h('h2', {}, d.name),
    h('p', {}, h('span', {class: 'pips'}, ...d.colors.map(c => h('span', {class: 'pip', style: 'background:' + PIP[c]}))), d.commanders.join(' + ')),
    h('p', {class: 'dim small'}, [by, d.theorycrafted && 'Theorycrafted'].filter(Boolean).join(' · ')), bracket,
    d.problems.length ? h('p', {class: 'bad small'}, d.problems.join('. ')) : '',
    h('p', {class: 'small row'}, d.source === 'archidekt' && h('a', {href: 'https://archidekt.com/decks/' + d.source_id, target: '_blank', rel: 'noreferrer'}, 'Open in Archidekt'),
      d.kind !== 'mine' || d.source === 'text' ? h('button', {class: 'link', onclick: () => ask('Remove ' + d.name + ' from the list?', 'Remove', async () => {
        await api('/decks/' + d.id, 'DELETE'); location.hash = ''; })}, 'Remove') : ''))), tabs, body);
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
  const seat = x => x.name + (x.bracket ? ` (bracket ${x.bracket})` : '');
  const row = g => {
    const res = g.result, live = {waiting: 'Waiting', sent: 'Playing', stopped: 'Stopped', failed: 'Failed'}[g.status];
    const mine = res && !res.timed_out && res.winner === g.hero;
    const end = !res ? live : res.timed_out ? 'Over the time limit' : res.winner === null || res.winner === undefined ? 'Draw' : mine ? 'You won' : g.seats[res.winner].name + ' won';
    const turns = res ? Math.max(...res.seats.map(s => s.own_turns || 0)) : 0;
    return h('li', {}, h('span', {class: 'n dim'}, g.idx + 1), h('div', {}, h('p', {}, h('strong', {class: mine ? 'won' : ''}, end), turns ? h('span', {class: 'dim small'}, ` in turn ${turns}`) : '', res && Misplays.badge(g.play)),
      h('p', {class: 'dim small'}, 'Against ' + g.seats.filter((_, i) => i !== g.hero).map(seat).join(', ')), g.error && h('p', {class: 'bad small'}, g.error)),
      h('div', {class: 'row'}, g.replay && h('a', {href: '#/match/forge:' + g.id, onclick: close}, 'Watch'), g.has_log ? h('button', {class: 'link', onclick: () => showLog(g.id, id)}, 'Log') : ''));
  };
  dialog('log', h('h3', {}, `Playtest from ${when(r.created)}`), Misplays.summary(r.game_list), h('ol', {class: 'games'}, ...r.game_list.map(row)),
    r.game_list.length ? '' : h('p', {class: 'dim'}, r.note || 'The games are being prepared.'), cancel('Close'));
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
  if (Matches.open) return;
  if (page) await page.draw(force);
  else if (current) {
    try { await drawDeck(force); } catch { current = null; location.hash = ''; }
  } else if (force || drawn !== 'empty' + status.username + decks.length) { drawn = 'empty' + status.username + decks.length; drawEmpty(); }
}
function route() {
  const m = location.hash.match(/^#\/deck\/(\d+)$/);
  page = PAGES[location.hash] || null;
  current = m ? +m[1] : null; openRun = null; drawn = ''; chatDrawn = '';
  $('#main').scrollTop = 0; scrollTo(0, 0);
  Matches.route(location.hash);
  if (chatOpen) current ? pollChat() : toggleChat(false);
  refresh(true).then(() => { if ((current || page || Matches.open) && innerWidth <= 760) $('#main').scrollIntoView(); });
}
$('#dialog').addEventListener('close', () => { openRun = null; });
$('#filter').addEventListener('input', drawSide);
$('#sync').addEventListener('click', () => act(() => api('/sync', 'POST')));
$('#add').addEventListener('click', showAdd);
$('#dialog').addEventListener('click', e => { if (e.target === e.currentTarget) close(); });
addEventListener('hashchange', route);
setInterval(() => { if (!document.hidden) refresh(false); }, 4000);
addEventListener('DOMContentLoaded', route);     // after the other scripts have added their pages
