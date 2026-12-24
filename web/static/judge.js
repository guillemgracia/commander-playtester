'use strict';
// The judge's panel next to a match: findings that lead to their step in the replay. Uses the helpers of app.js.
const Judge = (() => {
  const KIND = {illegal: 'Looks illegal', missed: 'Missed action', unclear: 'Worth a look'};
  const NONE = {forge: 'No missed land, unused mana or empty search found.', video: 'No turn with two lands found. Hands are unknown, so missed lands can\'t be checked.',
    mage: 'This recording leaves out too much for automatic checks.'};

  /** `lines` are the step buttons of the replay, `seek` jumps to a step, `turnOf` gives the turn of a step. */
  function mount(id, seats, lines, seek, turnOf) {
    const path = `/matches/${encodeURIComponent(id)}/judge`;
    const button = h('button', {class: 'jopen', 'aria-expanded': 'false', onclick: () => toggle()}, 'Judge');
    const panel = h('section', {class: 'judge', 'aria-label': 'Judge'});
    let alive = true, timer = 0, player = '', view = null, looks = 0, failed = '';

    function toggle() {
      const on = panel.closest('.mv').classList.toggle('judging');
      button.setAttribute('aria-expanded', String(on));
    }
    async function load() {
      clearTimeout(timer);
      let v;
      try { v = await api(path); } catch (e) { if (alive) { failed = e.message; draw(); } return; }
      if (!alive) return;
      failed = '';
      view = v.busy ? {...view, busy: true, error: null} : v;
      draw();
      // card texts that are new to the app arrive in the background, and sharpen the automatic checks
      if (v.busy) timer = setTimeout(load, 3000);
      else if (v.missing && !v.review && looks++ < 8) timer = setTimeout(load, 5000);
    }
    async function ask() {
      failed = '';
      view = {...view, busy: true, error: null};
      draw();
      try { await api(path, 'POST'); } catch (e) { failed = e.message; view.busy = false; draw(); return; }
      load();
    }
    function finding(f) {
      return h('li', {class: f.kind}, h('button', {class: 'jstep', onclick: () => seek(f.step)},
        h('span', {}, KIND[f.kind] + (f.sure ? '' : ', not certain')), h('strong', {}, f.title), h('small', {}, `Turn ${turnOf(f.step) || 0}. Show it on the table`)),
        h('p', {}, f.why), f.card && h('button', {class: 'link small', onclick: () => showCard(f.card)}, f.card));
    }
    function draw() {
      const v = view || {}, r = v.review, cleared = r?.cleared || {};
      const mine = x => !player || x.player === player, checks = (v.checks || []).filter(c => !cleared[c.id]);
      const all = [...(r?.findings || []), ...checks], n = all.length;
      button.textContent = n ? `Judge (${n})` : 'Judge';
      lines.forEach(l => l.classList.remove('flagged'));
      for (const f of all) lines[f.step]?.classList.add('flagged');
      const top = panel.scrollTop, list = xs => h('ul', {class: 'jlist'}, ...xs.map(finding));
      const group = (title, xs, none) => [h('h4', {}, title), xs.length ? list(xs) : h('p', {class: 'dim small'}, player ? `Nothing for ${player}.` : none)];
      const dismissed = (v.checks || []).filter(c => cleared[c.id] && mine(c));
      const go = text => h('button', {disabled: !!v.busy, onclick: ask}, v.busy ? 'Reviewing' : text);
      panel.replaceChildren(...[
        h('div', {class: 'jhead'}, h('h3', {}, 'Judge'), h('button', {class: 'quiet', onclick: toggle}, 'Close')),
        failed && h('p', {class: 'bad small', role: 'alert'}, failed), v.error && h('p', {class: 'bad small', role: 'alert'}, v.error),
        v.busy && h('p', {class: 'small', role: 'status'}, 'The judge is reading the whole match. This can take some minutes, and you can leave this page.'),
        !view && !failed && h('p', {class: 'dim small'}, 'Checking the match'),
        r && h('p', {}, r.summary),
        n > 0 && h('select', {'aria-label': 'Player', onchange: e => { player = e.target.value; draw(); }}, h('option', {value: ''}, 'All players'),
          ...seats.map(s => h('option', {value: s, selected: s === player}, `${s} (${all.filter(f => f.player === s).length})`))),
        ...(r ? group('Review', r.findings.filter(mine), 'The judge found nothing wrong.') : []),
        ...(view && (checks.length || !r) ? group('Automatic checks', checks.filter(mine), NONE[view.source]) : []),
        dismissed.length > 0 && h('details', {}, h('summary', {}, `${many(dismissed.length, 'check')} the judge set aside`),
          h('ul', {class: 'jlist'}, ...dismissed.map(c => h('li', {}, h('button', {class: 'jstep', onclick: () => seek(c.step)}, h('strong', {}, c.title)), h('p', {}, cleared[c.id]))))),
        view && !r && h('div', {class: 'jask'}, go('Full review by AI'), h('p', {class: 'dim small'},
          `Reads every step with the card texts, using ${v.by || 'the AI from the settings'}` + (v.tokens ? `, about ${v.tokens.toLocaleString()} tokens.` : '.'))),
        r && h('div', {class: 'jask'}, h('p', {class: 'dim small'}, [`Reviewed ${when(r.created)} with ${r.model}`, r.usage?.input && `${(r.usage.input + r.usage.output).toLocaleString()} tokens`,
          r.dropped && `${many(r.dropped, 'finding')} left out for not matching the replay`].filter(Boolean).join('. ') + '. It can be wrong, so check the card.'), go('Review again')),
      ].filter(Boolean));
      panel.scrollTop = top;
    }
    draw();
    load();
    return {button, panel, stop() { alive = false; clearTimeout(timer); }};
  }
  return {mount};
})();
