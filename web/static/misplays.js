'use strict';
// How well the AI played: a mark in the lists, and a panel next to a match with the signs behind it. Uses the helpers of app.js.
const Misplays = (() => {
  const LEVEL = ['No AI mistake found', 'AI made mistakes', 'AI probably lost it'];
  const REASON = {waiting: 'This match is still being read. Look again in a minute.', 'no record': 'The AI\'s choices in this match were not recorded, so there is nothing to check.',
    'old record': 'This match was recorded by an older engine, which mixed in plays the AI only imagined. It can\'t be checked.'};
  const known = level => level !== null && level !== undefined;
  const badge = level => known(level) ? h('span', {class: 'aiplay a' + level}, LEVEL[level]) : '';

  /** One line for a playtest: how many of its losses look like the AI's fault. */
  function summary(games) {
    const lost = games.filter(g => g.result && !g.result.timed_out && g.result.winner !== g.hero && known(g.result.winner) && known(g.play));
    if (!lost.length) return '';
    const n = i => lost.filter(g => g.play === i).length;
    return h('p', {class: 'aisum'}, `Of ${lost.length} ${lost.length === 1 ? 'loss' : 'losses'} checked, the AI's play probably cost ${n(2)}. In ${n(1)} it made mistakes that may not have decided the game, and in ${n(0)} no mistake was found.`);
  }

  /** `lines` are the step buttons of the replay, `seek` jumps to a step. */
  function mount(m, root, lines, seek) {
    const mine = m.players.findIndex(p => p.yours);
    const button = h('button', {class: 'aopen', 'aria-expanded': 'false', onclick: () => toggle()}, 'AI play');
    const panel = h('section', {class: 'aipanel', 'aria-label': 'How the AI played'});
    let alive = true;
    root.querySelector('header').append(button);
    root.querySelector('aside').append(panel);

    function toggle(on = !root.classList.contains('playing')) {
      if (on) root.querySelectorAll('.jopen[aria-expanded=true],.ropen[aria-expanded=true]').forEach(b => b.click());
      root.classList.toggle('playing', on);
      button.setAttribute('aria-expanded', String(on));
    }
    root.addEventListener('click', e => { if (e.target.closest?.('.jopen,.ropen') && e.isTrusted) toggle(false); });

    const item = x => h('li', {}, h('button', {class: 'jstep', disabled: !known(x.step), onclick: () => seek(x.step)}, h('strong', {}, x.text), h('small', {}, `Turn ${x.turn}. Show it on the table`)));
    function seat(s) {
      const p = m.players[s.seat], own = s.seat === mine;
      return h('section', {}, h('h4', {}, own ? `Your deck: ${p.name}` : p.name), badge(s.level),
        s.signs.length > 0 && h('ul', {class: 'jlist'}, ...s.signs.map(item)),
        own && h('dl', {class: 'jchecks'}, ...s.checks.flatMap(c => [h('dt', {}, c.sign), h('dd', {}, (c.checked ? `${c.checked} checked` : 'None came up') + (c.unclear ? `, ${c.unclear} the record can't settle` : ''))])));
    }
    function draw(...body) { panel.replaceChildren(h('div', {class: 'jhead'}, h('h3', {}, 'How the AI played'), h('button', {class: 'quiet', onclick: () => toggle()}, 'Close')), ...body.flat().filter(Boolean)); }
    draw(h('p', {class: 'dim small'}, 'Loading'));
    api(`/library/played/${encodeURIComponent(m.id)}`).then(v => {
      if (!alive) return;
      if (!v.seats.length) return draw(h('p', {}, REASON[v.reason]));
      const own = v.seats.find(s => s.seat === mine);
      if (own) button.classList.add('a' + own.level);
      for (const x of own?.signs || []) if (known(x.step)) lines[x.step]?.classList.add('misplayed');
      draw([own, ...v.seats.filter(s => s !== own)].filter(Boolean).map(seat),
        h('p', {class: 'dim small'}, 'Fixed rules look for four kinds of mistake, so this is a likely reason and not proof. Bad attacks, targets and mulligans are not checked. The judge is separate: it only asks whether plays were legal.'));
    }, e => alive && draw(h('p', {class: 'bad small', role: 'alert'}, e.message)));
    return {stop() { alive = false; }};
  }
  return {mount, badge, summary, LEVEL};
})();
