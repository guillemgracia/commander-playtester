'use strict';
// The Matches tab and the table that plays a match back. Uses the helpers of app.js.
const Matches = (() => {
  const SOURCE = {forge: 'Forge playtest', video: 'Video', mage: 'mage-bench'};
  const ZONE = {library: 'Library', graveyard: 'Graveyard', exile: 'Exile', command: 'Command zone', hand: 'Hand', battlefield: 'Battlefield', stack: 'Stack'};
  const PHASE = {UNTAP: 'Untap', UPKEEP: 'Upkeep', DRAW: 'Draw', MAIN1: 'First main phase', MAIN2: 'Second main phase', COMBAT: 'Combat', COMBAT_BEGIN: 'Combat', COMBAT_DECLARE_ATTACKERS: 'Attackers', COMBAT_DECLARE_BLOCKERS: 'Blockers',
    COMBAT_FIRST_STRIKE_DAMAGE: 'First strike damage', COMBAT_DAMAGE: 'Combat damage', COMBAT_END: 'End of combat', END: 'End step', END_OF_TURN: 'End step', END_TURN: 'End step', CLEANUP: 'Cleanup'};
  const SPEEDS = [0.5, 1, 2, 4, 8, 16];
  const W = 104, H = 146, QW = 1330, QH = 760, MID = 200, SIDE = 250;    // table units
  const self = {open: false, route};
  let q = '', source = '', play = '', offset = 0, asked = 0, player = null;

  function route(hash) {
    const m = hash.match(/^#\/match\/(.+)$/);
    player?.stop(); player = null;
    self.open = hash === '#/matches' || !!m;
    document.body.classList.toggle('watching', !!m);
    $('#matches').setAttribute('aria-current', String(self.open));
    if (m) watch(decodeURIComponent(m[1])); else if (self.open) list();
  }

  // ---------- the list
  async function list() {
    const mine = ++asked, main = $('#main');
    let r;
    try { r = await api(`/matches?limit=40&offset=${offset}&source=${source}${play && '&play=' + play}&q=${encodeURIComponent(q)}`); }
    catch (e) { if (mine === asked && self.open && !player) main.replaceChildren(h('p', {class: 'bad'}, e.message)); return; }
    if (mine !== asked || !self.open || player) return;
    if (!$('#mlist')) {
      const search = h('input', {id: 'mq', type: 'search', placeholder: 'Find a player, deck, commander or channel', 'aria-label': 'Find a match', value: q});
      search.addEventListener('input', () => { q = search.value; offset = 0; clearTimeout(list.wait); list.wait = setTimeout(list, 250); });
      main.replaceChildren(h('div', {class: 'mhead'}, h('h2', {}, 'Matches'),
        typeof showUpload === 'function' && h('button', {onclick: () => showUpload()}, 'Add a transcript')),
        h('div', {class: 'mtools'}, search, h('select', {id: 'msource', 'aria-label': 'Source', onchange: e => { source = e.target.value; offset = 0; list(); }}),
          h('select', {'aria-label': 'How the AI played your deck', onchange: e => { play = e.target.value; offset = 0; list(); }}, h('option', {value: ''}, 'Any AI play'), ...Misplays.LEVEL.map((t, i) => h('option', {value: i, selected: play === String(i)}, t)).reverse())), h('div', {id: 'mlist'}));
    }
    const all = Object.values(r.counts).reduce((a, b) => a + b, 0);
    $('#msource').replaceChildren(h('option', {value: ''}, `All sources (${all})`), ...Object.entries(SOURCE).map(([k, t]) => h('option', {value: k, selected: k === source}, `${t} (${r.counts[k] || 0})`)));
    $('#mlist').replaceChildren(r.matches.length ? h('ul', {class: 'mrows'}, ...r.matches.map(row)) : h('p', {class: 'dim'}, all ? 'No match fits your search.' : 'No matches yet.'),
      r.total > 40 && h('div', {class: 'row'}, h('button', {class: 'quiet', disabled: !offset, onclick: () => { offset -= 40; list(); }}, 'Newer'),
        h('span', {class: 'dim small'}, `${offset + 1} to ${Math.min(offset + 40, r.total)} of ${r.total}`), h('button', {class: 'quiet', disabled: offset + 40 >= r.total, onclick: () => { offset += 40; list(); }}, 'Older')) || '');
  }
  const dated = m => m.created ? when(m.created) : m.date ? new Date(m.date + 'T12:00').toLocaleDateString([], {day: 'numeric', month: 'short', year: 'numeric'}) : '';
  function row(m) {
    return h('li', {}, h('a', {href: '#/match/' + encodeURIComponent(m.id)},
      h('span', {class: 'mmeta'}, [SOURCE[m.source], m.channel, dated(m), m.turns && many(m.turns, 'turn')].filter(Boolean).join(' · '), Misplays.badge(m.play) || Judge.badge(m.score)), m.title && h('strong', {}, m.title),
      h('span', {class: 'mplayers'}, ...m.players.map(p => h('span', {class: p.name === m.winner ? 'won' : ''}, h('b', {}, p.name), h('small', {}, p.commander.join(' + ') || ' '),
        p.name === m.winner && h('em', {}, 'Winner')))), !m.winner && h('small', {class: 'dim'}, m.finished ? 'No winner recorded' : 'Stopped before the end')));
  }

  // ---------- the table
  async function watch(id, told) {
    const mine = ++asked;
    player?.stop(); player = null;
    $('#main').replaceChildren(h('p', {class: 'dim'}, 'Setting up the table…'));
    let m;
    try { m = await api('/matches/' + encodeURIComponent(id) + (told ? '?told=true' : '')); }
    catch (e) { if (mine === asked) $('#main').replaceChildren(h('p', {class: 'bad'}, e.message), h('a', {href: '#/matches'}, 'All matches')); return; }
    if (mine === asked) player = table(m);
  }

  /** The whole table after each frame. Frames hold only changes, so unchanged zones are shared. */
  function unroll(r) {
    const states = [], facts = {};
    let zones = {stack: []}, players = {};
    r.seats.forEach((_, i) => { players[i] = {}; for (const z in ZONE) if (z !== 'stack') zones[i + '/' + z] = []; });
    r.frames.forEach((f, n) => {
      f.text ||= 'The table changes';
      for (const id in f.cards || {}) (facts[id] ||= []).push([n, f.cards[id]]);
      zones = {...zones, ...f.zones};
      if (f.players && Object.keys(f.players).length) { players = {...players}; for (const i in f.players) players[i] = {...players[i], ...f.players[i]}; }
      states.push({zones, players, frame: f});
    });
    return {states, factsAt: (id, n) => { let hit; for (const [k, c] of facts[id] || []) if (k <= n || !hit) hit = c; return hit; }};
  }

  function table(m) {
    const r = m.replay, seats = r.seats, count = seats.length, {states, factsAt} = unroll(r), last = states.length - 1;
    const cols = Math.max(1, Math.ceil(count / 2)), size = {w: cols * QW + (cols - 1) * 40, h: 2 * QH + MID};
    // clockwise from the bottom left, as people sit
    const spots = [[0, 1], ...Array.from({length: cols}, (_, c) => [c, 0]), ...Array.from({length: cols - 1}, (_, c) => [cols - 1 - c, 1])];
    const home = i => ({x: spots[i][0] * (QW + 40), y: spots[i][1] ? QH + MID : 0, top: !spots[i][1], left: spots[i][0] < cols / 2});
    const lacks = z => r.unknown.includes(z);
    let alive = true, wide = 0, at = 0, playing = false, timer = 0, speed = +localStorage.speed || 1, hidden = localStorage.hidden !== 'no', uids = {}, view = {x: 0, y: 0, k: 1};
    let follow = localStorage.follow ? localStorage.follow === 'yes' : innerWidth < 800, moved = false;
    const els = new Map();

    // ----- fixed parts
    const world = h('div', {class: 'world', style: `width:${size.w}px;height:${size.h}px`}), stage = h('div', {class: 'stage', tabindex: 0, role: 'group', 'aria-label': 'Table. Drag to move, scroll or pinch to zoom.'}, world);
    const stackLabel = h('span', {class: 'zlabel', style: `left:${size.w / 2 - 60}px;top:${QH + 2}px;width:120px`}, 'Stack');
    world.append(stackLabel);
    const parts = seats.map((name, i) => {
      const o = home(i), px = pileAt(i), life = h('b', {}), info = h('span', {}), box = h('div', {class: 'seat', style: `left:${o.x}px;top:${o.y}px;width:${QW}px;height:${QH}px`});
      const bar = h('div', {class: 'sbar', style: o.top ? 'top:0' : 'bottom:0'}, life, h('div', {}, h('strong', {}, name), h('small', {}, (m.players[i]?.commander || []).join(' + '))), info);
      const labels = {};
      box.append(bar);
      for (const z of ['library', 'graveyard', 'exile', 'command']) {
        const p = px[z];
        labels[z] = h('button', {class: 'zlabel', style: `left:${p.x - o.x - 58}px;top:${p.y - o.y + H / 2 + 2}px;width:116px`, onclick: () => showZone(i, z)});
        box.append(h('span', {class: 'slot', style: `left:${p.x - o.x - W / 2}px;top:${p.y - o.y - H / 2}px;width:${W}px;height:${H}px`}), labels[z]);
      }
      labels.hand = h('button', {class: 'zlabel hand', style: `${o.left ? 'left' : 'right'}:${SIDE + 8}px;top:${rowY(i, 3) - o.y - H / 2 - 22}px`, onclick: () => showZone(i, 'hand')});
      box.append(labels.hand);
      world.append(box);
      return {box, life, info, labels};
    });

    // ----- where things go; all points are card centres
    function rowY(i, n) {       // 0 creatures, nearest the middle; 1 other permanents; 2 lands; 3 hand
      const o = home(i), from = 84 + n * 158 + (n === 3 ? 26 : 0);
      return o.top ? o.y + QH - from : o.y + from;
    }
    function pileAt(i) {
      const o = home(i), x = o.left ? o.x + 66 : o.x + QW - SIDE + 66, a = rowY(i, 0) + (o.top ? -30 : 10), b = rowY(i, 1) + (o.top ? -46 : 36);
      return {library: {x, y: a}, graveyard: {x: x + 122, y: a}, exile: {x: x + 122, y: b}, command: {x, y: b}};
    }
    function layout(s, n) {
      const out = new Map(), put = (e, x, y, z, extra) => out.set(e.id, {x, y, z, e, ...extra});
      const line = (list, i, y, z, extra) => {
        const o = home(i), room = QW - SIDE - 24, left = o.left ? o.x + SIDE + 8 : o.x + 16, wide = list.map(e => e.tapped ? H : W), gap = 10;
        const sum = wide.reduce((a, b) => a + b + gap, -gap), squeeze = sum > room ? (room - wide.at(-1)) / (sum - wide.at(-1)) : 1;
        let x = left + Math.max(0, (room - sum) / 2);
        list.forEach((e, k) => { put(e, x + wide[k] / 2, y, z + k, typeof extra === 'function' ? extra(e) : extra); x += (wide[k] + gap) * squeeze; });
      };
      seats.forEach((_, i) => {
        const field = s.zones[i + '/battlefield'], piles = pileAt(i), rows = [[], [], []];
        for (const e of field) {
          if (e.attached_to && [0, 1, 2, 3, 4, 5].some(k => k < count && s.zones[k + '/battlefield'].some(x => x.id === e.attached_to))) continue;
          const type = factsAt(e.id, n)?.type || '';
          rows[/Creature/.test(type) || e.pt ? 0 : /Land/.test(type) ? 2 : 1].push(e);
        }
        rows.forEach((list, k) => line(list, i, rowY(i, k), 100));
        line(s.zones[i + '/hand'], i, rowY(i, 3), 100, e => ({back: !hidden || !factsAt(e.id, n)?.name}));
        for (const z of ['library', 'graveyard', 'exile']) {
          const pile = s.zones[i + '/' + z], order = z === 'library' ? [...pile].reverse() : pile;    // top card last
          order.forEach((e, k) => put(e, piles[z].x, piles[z].y, 10 + k, {gone: k < order.length - 2, back: z === 'library' ? !hidden : e.face_down && !hidden}));
        }
        s.zones[i + '/command'].forEach((e, k) => put(e, piles.command.x + k * 24, piles.command.y, 10 + k));
      });
      seats.forEach((_, i) => {       // attachments peek out from behind what they are on
        const hosts = {};
        for (const e of s.zones[i + '/battlefield']) {
          const host = !out.has(e.id) && out.get(e.attached_to);
          if (host) { const k = hosts[e.attached_to] = (hosts[e.attached_to] || 0) + 1; put(e, host.x + k * 14, host.y - k * 22, host.z - k * .1); }
          else if (!out.has(e.id)) put(e, home(i).x + QW / 2, rowY(i, 1), 90);
        }
      });
      const st = s.zones.stack, step = Math.min(W + 24, (size.w - 300) / Math.max(1, st.length));
      st.forEach((e, k) => put(e, size.w / 2 + (k - (st.length - 1) / 2) * step, QH + MID / 2 + 8, 1000 + k, {big: true}));
      return out;
    }

    // ----- drawing
    function paint(c, id, e, back) {
      const src = e.source || id, f = factsAt(src, at) || {name: '', type: ''}, uid = !back && f.name && !f.token && uids[f.name];
      const key = [back, f.name, uid, f.type].join('|');
      if (c.key !== key) {
        c.key = key;
        const words = () => h('span', {class: 'words'}, h('b', {}, f.name || 'Unknown card'), h('small', {}, (f.token ? 'Token · ' : '') + (f.type || '')));
        if (back || !f.name) c.face.replaceChildren(h('span', {class: 'back'}));
        else if (uid) { const i = h('img', {src: image(uid), alt: f.name, draggable: 'false'}); i.onerror = () => i.replaceWith(words()); c.face.replaceChildren(i); }
        else c.face.replaceChildren(words());
        c.el.setAttribute('aria-label', back || !f.name ? 'Hidden card' : f.name);
      }
      const n = Object.entries(e.counters || {}).map(([k, v]) => `${v} ${k}`);
      const tags = [e.source && 'Ability', e.attacking !== undefined && (seats[e.attacking] ? 'Attacks ' + seats[e.attacking] : 'Attacks'),
        e.blocking && 'Blocks ' + (factsAt(e.blocking, at)?.name || ''), ...n, e.damage && `${e.damage} damage`, f.copy && 'Copy'].filter(Boolean);
      const sig = tags.join('|') + '#' + (e.pt || '');
      if (c.sig !== sig) { c.sig = sig; c.marks.replaceChildren(...tags.map(t => h('i', {}, t)), ...(e.pt ? [h('b', {}, e.pt)] : [])); }
    }
    function draw(jump) {
      const s = states[at], f = s.frame, spots = layout(s, at), focus = new Set((f.focus || []).map(String));
      world.classList.toggle('jump', !!jump);
      world.style.setProperty('--move', Math.min(450, 600 / speed) + 'ms');
      for (const [id, p] of spots) {
        let c = els.get(id);
        if (p.gone) { if (c) c.el.style.visibility = 'hidden'; if (c) place(c, p); continue; }
        if (!c) {
          const face = h('span', {class: 'face'}), marks = h('span', {class: 'marks'});
          c = {el: h('button', {class: 'tc', tabindex: -1, onclick: () => { const name = factsAt(p.e.source || id, at)?.name; if (!moved && name && !els.get(id)?.back) showCard(name); }}, face, marks), face, marks};
          els.set(id, c);
          place(c, p);
          world.append(c.el);
        }
        c.el.style.visibility = ''; c.back = p.back;
        paint(c, id, p.e, p.back);
        c.el.classList.toggle('focus', focus.has(id)); c.el.classList.toggle('attacking', p.e.attacking !== undefined);
        place(c, p, focus.has(id));
      }
      for (const [id, c] of els) if (!spots.has(id)) { c.el.remove(); els.delete(id); }
      seats.forEach((_, i) => {
        const p = s.players[i], {box, life, info, labels} = parts[i], num = z => s.zones[i + '/' + z].length;
        box.classList.toggle('active', f.active === i); box.classList.toggle('lost', !!p.lost);
        life.textContent = p.life ?? '?';
        info.replaceChildren(...[p.lost && 'Out of the game', p.poison && `${p.poison} poison`, ...Object.entries(p.commander_damage || {}).filter(([, v]) => v).map(([k, v]) => `${v} from ${k}`)].filter(Boolean).map(t => h('i', {}, t)));
        for (const z in labels) {
          const known = num(z) || (!lacks(z) ? 0 : z === 'library' ? p.library_size : z === 'hand' ? p.hand_size : undefined);
          labels[z].textContent = (z === 'command' ? 'Command' : ZONE[z]) + (known === undefined ? ' unknown' : ' ' + known);
        }
        box.querySelector('.slot').classList.toggle('full', !num('library') && p.library_size > 0);
      });
      stackLabel.hidden = !s.zones.stack.length;
      slider.value = at;
      slider.setAttribute('aria-valuetext', f.text);
      const phase = PHASE[f.phase] || (f.phase || '').replace(/_/g, ' ').toLowerCase();
      now.replaceChildren(h('span', {class: 'dim'}, [f.turn ? `Turn ${f.turn}` : 'Start', f.active !== null && f.active !== undefined && seats[f.active], phase].filter(Boolean).join(' · ')), h('strong', {}, f.text));
      const why = reason(at);
      whyLine.hidden = !why;
      if (why) whyLine.replaceChildren(h('b', {}, 'Why? '), why.why.text);
      let star;
      for (let n = at; n >= 0 && n > at - 40 && !star; n--) star = (states[n].frame.focus || []).map(id => factsAt(states[n].zones.stack.find(e => e.id === String(id))?.source || id, n)).find(c => c?.name);
      const src = star && !star.token && image(uids[star.name]);
      if (src) { if (big.getAttribute('src') !== src) big.src = src; big.alt = star.name; }
      big.hidden = !src;
      const line = lines[at];
      if (marked !== line) { marked?.removeAttribute('aria-current'); (marked = line).setAttribute('aria-current', 'step'); const b = log; b.scrollTop = line.offsetTop - b.clientHeight / 2; }
      if (follow && wide) followTo(f);
      play.textContent = playing ? 'Pause' : at === last ? 'Replay' : 'Play';
    }
    function place(c, p, up) {
      c.el.style.transform = `translate(${p.x - W / 2}px,${p.y - H / 2}px) rotate(${p.e.tapped ? 90 : 0}deg) scale(${p.big ? 1.18 : 1})`;
      c.el.style.zIndex = up ? 2000 : Math.round(p.z * 10);
    }

    // ----- moving through the match
    function go(n, jump) { at = Math.max(0, Math.min(last, n)); draw(jump); }
    function tick() { clearTimeout(timer); if (playing) timer = setTimeout(() => { if (at >= last) { run(false); return; } go(at + 1); tick(); }, 1000 / speed); }
    function run(on) { playing = on; if (on && at === last) go(0, true); draw(); tick(); }
    function seek(n) { go(n, true); tick(); }

    // ----- zoom
    const apply = smooth => { world.classList.toggle('glide', !!smooth); world.style.transform = `translate(${view.x}px,${view.y}px) scale(${view.k})`; };
    const fitK = () => Math.min(stage.clientWidth / size.w, stage.clientHeight / size.h);
    function show(x, y, w, hh, smooth = true) {
      const k = Math.min(stage.clientWidth / w, stage.clientHeight / hh);
      view = {k, x: (stage.clientWidth - w * k) / 2 - x * k, y: (stage.clientHeight - hh * k) / 2 - y * k};
      apply(smooth);
    }
    const whole = smooth => show(-20, -20, size.w + 40, size.h + 40, smooth), seat = i => { const o = home(i); show(o.x - 10, o.y - 10, QW + 20, QH + 20); };
    function followTo(f) {
      if (f.kind === 'end') whole(true);
      else if (states[at].zones.stack.length) show(size.w / 2 - 330, QH - 60, 660, MID + 120);
      else if (f.seat !== null && f.seat !== undefined) seat(f.seat);
    }
    function zoom(by, cx = stage.clientWidth / 2, cy = stage.clientHeight / 2, smooth) {
      const k = Math.max(fitK() * .7, Math.min(4, view.k * by)), f = k / view.k;
      view = {k, x: cx - (cx - view.x) * f, y: cy - (cy - view.y) * f};
      apply(smooth);
    }
    const setFollow = on => { follow = on; localStorage.follow = on ? 'yes' : 'no'; followBox.checked = on; };
    stage.addEventListener('wheel', e => { e.preventDefault(); setFollow(false); const b = stage.getBoundingClientRect(); zoom(Math.exp(-e.deltaY * (e.deltaMode ? .05 : .0016)), e.clientX - b.left, e.clientY - b.top); }, {passive: false});
    const touches = new Map();
    let start = null;
    stage.addEventListener('pointerdown', e => { if (e.button) return; touches.set(e.pointerId, [e.clientX, e.clientY]); if (touches.size === 1) { start = [e.clientX, e.clientY]; moved = false; } });
    addEventListener('pointermove', drag); addEventListener('pointerup', drop); addEventListener('pointercancel', drop);
    function drag(e) {
      const was = touches.get(e.pointerId);
      if (!was) return;
      const b = stage.getBoundingClientRect(), other = [...touches].find(([id]) => id !== e.pointerId)?.[1];
      if (!moved && !other && Math.hypot(e.clientX - start[0], e.clientY - start[1]) < 6) return;
      if (!moved) { moved = true; setFollow(false); }
      if (other) {
        const d0 = Math.hypot(was[0] - other[0], was[1] - other[1]), d1 = Math.hypot(e.clientX - other[0], e.clientY - other[1]);
        view.x += (e.clientX - was[0]) / 2; view.y += (e.clientY - was[1]) / 2;
        zoom(d1 / (d0 || 1), (e.clientX + other[0]) / 2 - b.left, (e.clientY + other[1]) / 2 - b.top);
      } else { view.x += e.clientX - was[0]; view.y += e.clientY - was[1]; apply(); }
      touches.set(e.pointerId, [e.clientX, e.clientY]);
    }
    function drop(e) { touches.delete(e.pointerId); }
    stage.addEventListener('dblclick', e => { const b = stage.getBoundingClientRect(); setFollow(false); zoom(2, e.clientX - b.left, e.clientY - b.top, true); });
    function keys(e) {
      if (/INPUT|SELECT|TEXTAREA/.test(e.target.tagName) && e.target !== slider || $('#dialog').open) return;
      const act = {' ': () => run(!playing), ArrowRight: () => seek(at + 1), ArrowLeft: () => seek(at - 1), '+': () => zoom(1.4, undefined, undefined, true), '-': () => zoom(1 / 1.4, undefined, undefined, true), 0: () => whole(true)}[e.key];
      if (act && !(e.key === ' ' && e.target.tagName === 'BUTTON' && !e.target.classList.contains('tc'))) { e.preventDefault(); act(); }
    }
    addEventListener('keydown', keys);

    // ----- the AI's reason for a step; it stays up while that card or ability resolves
    function reason(n) {
      const f = states[n].frame;
      if (f.why) return f;
      if (f.kind !== 'resolve') return null;
      for (let k = n - 1; k >= 0 && k > n - 60 && states[k].frame.turn === f.turn; k--) {
        const g = states[k].frame;
        if (g.kind !== 'cast' && g.kind !== 'ability') continue;
        const from = (g.focus || []).map(id => states[k].zones.stack.find(e => e.id === String(id))?.source || String(id));
        if (from.some(id => (f.focus || []).map(String).includes(id))) return g.why ? g : null;
      }
      return null;
    }
    function showWhy() {
      const f = reason(at);
      if (!f) return;
      if (playing) run(false);
      const {text, points = [], others = []} = f.why;
      dialog('', h('h3', {tabindex: -1, autofocus: true, class: 'whyhead'}, f.text), h('p', {}, text), points.length > 0 && h('ul', {class: 'whys'}, ...points.map(p => h('li', {}, p))),
        others.length > 0 && h('h4', {}, 'What it did not do'), others.length > 0 && h('dl', {class: 'whys'}, ...others.map(o => h('div', {}, h('dt', {}, o.name), h('dd', {}, o.why)))),
        h('p', {class: 'dim small'}, 'These are the values the AI worked with when it decided, put into words by fixed rules. Points only compare options within one decision.'), cancel('Close'));
    }

    // ----- lists behind the piles
    function showZone(i, z) {
      if (moved) return;
      const pile = states[at].zones[i + '/' + z], order = z === 'library' || z === 'hand' ? pile : [...pile].reverse(), secret = (z === 'hand' || z === 'library') && !hidden;
      dialog('log', h('h3', {}, `${seats[i]}: ${ZONE[z].toLowerCase()}`), lacks(z) && !pile.length ? h('p', {class: 'dim'}, 'This match does not record these cards.')
        : secret ? h('p', {class: 'dim'}, 'Turn on "Show hidden cards" to see them.') : h('ol', {class: 'zcards'}, ...order.map((e, k) => {
          const f = factsAt(e.id, at), src = f?.name && !f.token && image(uids[f.name], 'small'), name = e.face_down && !hidden ? '' : f?.name;
          return h('li', {}, h('button', {disabled: !name, onclick: () => showCard(name)}, src && name ? h('img', {src, alt: '', loading: 'lazy'}) : h('span', {class: 'noimg'}), h('span', {}, name || 'Unknown card', k === 0 && z !== 'hand' && z !== 'command' ? ' (top)' : '')));
        })), !order.length && !lacks(z) && h('p', {class: 'dim'}, 'Empty.'), cancel('Close'));
    }

    // ----- controls
    const slider = h('input', {type: 'range', min: 0, max: last, value: 0, 'aria-label': 'Position in the match', oninput: e => seek(+e.target.value)});
    const play = h('button', {class: 'play', onclick: () => run(!playing)}, 'Play'), now = h('div', {class: 'now', role: 'status'}), whyLine = h('button', {class: 'why', hidden: true, title: 'Show the full reason', onclick: showWhy}), big = h('img', {class: 'bigcard', hidden: true, alt: ''});
    big.onerror = () => { big.hidden = true; };
    const pace = h('select', {'aria-label': 'Speed', onchange: e => { speed = localStorage.speed = +e.target.value; tick(); }}, ...SPEEDS.map(x => h('option', {value: x, selected: x === speed}, `${x}× speed`)));
    const tick2 = (label, on, fn) => { const box = h('input', {type: 'checkbox', checked: on, onchange: e => fn(e.target.checked)}); return [h('label', {class: 'check'}, box, label), box]; };
    const [followRow, followBox] = tick2('Follow the action', follow, on => { setFollow(on); if (on) followTo(states[at].frame); else whole(true); });
    const [hideRow] = tick2('Show hidden cards', hidden, on => { hidden = on; localStorage.hidden = on ? 'yes' : 'no'; draw(true); });
    const lines = states.map((s, n) => h('button', {class: s.frame.kind === 'turn' ? 'turn' : '', onclick: () => seek(n)}, s.frame.text)), log = h('div', {class: 'steps', 'aria-label': 'Every step'}, ...lines);
    let marked = null;
    const verdict = Judge.mount(m.id, r.frames, lines, n => { run(false); seek(n); });
    const root = h('div', {class: 'mv'}, h('header', {}, h('a', {href: '#/matches'}, 'All matches'), h('strong', {}, m.title || seats.join(', ')),
      m.url && /^https:\/\//.test(m.url) && h('a', {href: m.url, target: '_blank', rel: 'noreferrer'}, 'Source'), verdict.button),
      stage, h('aside', {}, big, log, verdict.panel),
      h('div', {class: 'zooms'}, h('button', {onclick: () => { setFollow(false); whole(true); }}, 'Whole table'), ...seats.map((n, i) => h('button', {title: n, onclick: () => { setFollow(false); seat(i); }}, n)),
        h('button', {'aria-label': 'Zoom out', onclick: () => { setFollow(false); zoom(1 / 1.4, undefined, undefined, true); }}, '−'), h('button', {'aria-label': 'Zoom in', onclick: () => { setFollow(false); zoom(1.4, undefined, undefined, true); }}, '+')),
      h('div', {class: 'controls'}, now, r.frames.some(f => f.why) && h('div', {class: 'whybox'}, whyLine), slider, h('div', {class: 'row'}, h('button', {class: 'quiet', 'aria-label': 'One step back', onclick: () => seek(at - 1)}, 'Back'), play,
        h('button', {class: 'quiet', 'aria-label': 'One step forward', onclick: () => seek(at + 1)}, 'Next'), pace, hideRow, followRow,
        root0().requestFullscreen && h('button', {class: 'quiet', onclick: () => document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen()}, 'Full screen'))));
    function root0() { return document.documentElement; }
    $('#main').replaceChildren(root);
    const resize = new ResizeObserver(() => { if (stage.clientWidth !== wide) { wide = stage.clientWidth; follow ? followTo(states[at].frame) : whole(); } else apply(); });
    resize.observe(stage);
    draw(true); whole();
    const played = m.source === 'forge' && Misplays.mount(m, root, lines, n => { run(false); seek(n); });
    if (m.rebuild) Rebuild.mount(m, root, r.frames, n => { run(false); seek(n); }, told => watch(m.id, told));
    if (!m.rebuild?.told) Review.mount(m, root, () => at, n => { run(false); seek(n); });

    // ----- pictures: the server looks up new names in the background
    (async () => {
      const names = [...new Set(r.frames.flatMap(f => Object.values(f.cards || {})).filter(c => c.name && !c.token).map(c => c.name))];
      let still = 0;
      while (names.length && still < 6 && alive) {
        const left = names.filter(n => !(n in uids));
        if (!left.length) return;
        try {
          const got = (await api('/pictures', 'POST', {names: left})).uids;
          still = Object.keys(got).length ? 0 : still + 1;
          Object.assign(uids, got);
          if (alive) draw(true);
        } catch { still++; }
        await new Promise(ok => setTimeout(ok, 3000));
      }
    })();
    return {stop() { alive = playing = false; verdict.stop(); played && played.stop(); clearTimeout(timer); resize.disconnect(); removeEventListener('pointermove', drag); removeEventListener('pointerup', drop); removeEventListener('pointercancel', drop); removeEventListener('keydown', keys); }};
  }
  return self;
})();
