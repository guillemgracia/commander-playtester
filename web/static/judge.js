'use strict';
// The judge's panel next to a match: errors that lead to their step in the replay, and a score. Uses the helpers of app.js.
const Judge = (() => {
  const SCORE = ['Good match', 'Simple mistake', 'Invalid match'];
  const badge = score => score === null || score === undefined ? '' : h('span', {class: 'score s' + score}, `${score} · ${SCORE[score]}`);

  /** `lines` are the step buttons of the replay, `seek` jumps to a step, `turnOf` gives the turn of a step. */
  function mount(id, seats, lines, seek, turnOf) {
    const path = `/matches/${encodeURIComponent(id)}/judge`;
    const button = h('button', {class: 'jopen', 'aria-expanded': 'false', onclick: () => toggle()}, 'Judge');
    const panel = h('section', {class: 'judge', 'aria-label': 'Judge'});
    let alive = true, timer = 0, view = null, failed = '';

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
      if (v.busy) timer = setTimeout(load, 3000);
    }
    async function ask() {
      failed = '';
      view = {...view, busy: true, error: null};
      draw();
      try { await api(path, 'POST'); } catch (e) { failed = e.message; view.busy = false; draw(); return; }
      load();
    }
    function item(x) {
      return h('li', {class: 's' + x.severity}, h('button', {class: 'jstep', onclick: () => seek(x.step)},
        h('span', {}, (x.severity === 2 ? 'Big error' : 'Simple mistake') + (x.sure ? '' : ', not certain, so not counted')), h('strong', {}, x.title),
        h('small', {}, `${x.player}, turn ${turnOf(x.step) || 0}. Show it on the table`)),
        h('p', {}, x.why), x.card && h('button', {class: 'link small', onclick: () => showCard(x.card)}, x.card));
    }
    function draw() {
      const v = view || {}, r = v.review, errors = r?.errors || [], top = panel.scrollTop;
      button.textContent = r ? `Judge: ${r.score}` : 'Judge';
      lines.forEach(l => l.classList.remove('flagged'));
      for (const x of errors) lines[x.step]?.classList.add('flagged');
      const go = text => h('button', {disabled: !!v.busy, onclick: ask}, v.busy ? 'Judging' : text);
      panel.replaceChildren(...[
        h('div', {class: 'jhead'}, h('h3', {}, 'Judge'), h('button', {class: 'quiet', onclick: toggle}, 'Close')),
        failed && h('p', {class: 'bad small', role: 'alert'}, failed), v.error && h('p', {class: 'bad small', role: 'alert'}, v.error),
        v.busy && h('p', {class: 'small', role: 'status'}, 'The judge is reading the whole match. This can take some minutes, and you can leave this page.'),
        r && badge(r.score), r && h('p', {}, r.summary), errors.length > 0 && h('ul', {class: 'jlist'}, ...errors.map(item)),
        view && !r && h('div', {class: 'jask'}, h('p', {}, 'Looks for illegal plays and scores the match: 0 is good, 1 has a simple mistake, 2 has an error that makes it invalid.'),
          go('Judge this match'), h('p', {class: 'dim small'}, `Uses ${v.by || 'the AI from the settings'}` + (v.tokens ? ` and reads about ${v.tokens.toLocaleString()} tokens.` : '.'))),
        r && h('div', {class: 'jask'}, h('p', {class: 'dim small'}, [`Judged ${when(r.created)} with ${r.model}`, r.usage?.input && `${(r.usage.input + r.usage.output).toLocaleString()} tokens`,
          r.dropped && `${many(r.dropped, 'error')} left out for not matching the replay`].filter(Boolean).join('. ') + '. It can be wrong, so check the card.'), go('Judge again')),
      ].filter(Boolean));
      panel.scrollTop = top;
    }
    draw();
    load();
    return {button, panel, stop() { alive = false; clearTimeout(timer); }};
  }
  return {mount, badge};
})();
