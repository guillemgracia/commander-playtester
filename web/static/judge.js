'use strict';
// The judge's panel next to a match: broken rules that lead to their step in the replay, a score, and what was checked. Uses the helpers of app.js.
const Judge = (() => {
  const SCORE = ['Good match', 'Simple mistake', 'Invalid match'];
  const known = score => score !== null && score !== undefined;
  const badge = score => known(score) ? h('span', {class: 'score s' + score}, `${score} · ${SCORE[score]}`) : '';

  /** `lines` are the step buttons of the replay, `seek` jumps to a step, `frames` are its steps. */
  function mount(id, frames, lines, seek) {
    const button = h('button', {class: 'jopen', 'aria-expanded': 'false', onclick: () => toggle()}, 'Judge');
    const panel = h('section', {class: 'judge', 'aria-label': 'Judge'});
    let alive = true;

    function toggle() {
      const on = panel.closest('.mv').classList.toggle('judging');
      button.setAttribute('aria-expanded', String(on));
    }
    function item(x) {
      const step = Math.max(0, frames.findIndex(f => f.play === x.play));
      lines[step]?.classList.add('flagged');
      return h('li', {class: 's' + x.severity}, h('button', {class: 'jstep', onclick: () => seek(step)},
        h('span', {}, x.sure ? (x.severity === 2 ? '2 · Big error' : '1 · Simple mistake') : 'Doubtful in the transcript, so not counted'), h('strong', {}, x.title),
        h('small', {}, `Turn ${frames[step]?.turn || 0}. Show it on the table`)),
        h('p', {}, x.why), x.card && h('button', {class: 'link small', onclick: () => showCard(x.card)}, x.card));
    }
    const count = c => c.checked ? many(c.checked, 'play') + (c.skipped ? `, ${c.skipped} not checked` : '') : c.skipped ? 'Not checked' : 'Nothing to check';
    function draw(...body) {
      panel.replaceChildren(h('div', {class: 'jhead'}, h('h3', {}, 'Judge'), h('button', {class: 'quiet', onclick: toggle}, 'Close')), ...body.flat().filter(Boolean));
    }
    function show(v) {
      if (known(v.score)) button.textContent = `Judge: ${v.score}`;
      if (v.engine) return draw(badge(v.score), h('p', {}, `${v.engine} played this match and only allows legal plays, so there is nothing to check.`));
      draw(known(v.score) ? badge(v.score) : h('p', {}, 'No score: this record holds nothing the rules can be checked on.'),
        known(v.score) && !v.errors.some(x => x.sure) && h('p', {}, 'No broken rule in what could be checked.'),
        v.errors.length > 0 && [h('ul', {class: 'jlist'}, ...v.errors.map(item)),
          h('p', {class: 'dim small'}, 'The mistake can be the player\'s or the transcript\'s.')],
        h('h4', {}, 'Checked'), h('dl', {class: 'jchecks'}, ...v.checks.flatMap(c => [h('dt', {}, c.rule), h('dd', {}, count(c))])),
        h('p', {class: 'dim small'}, 'A play is not checked when a card or a gap in the record could explain it.'),
        h('h4', {}, 'Never checked in a video'), h('p', {class: 'small'}, v.unseen.join('. ') + '.'));
    }
    draw(h('p', {class: 'dim small'}, 'Checking the match'));
    api(`/matches/${encodeURIComponent(id)}/judge`).then(v => alive && show(v), e => alive && draw(h('p', {class: 'bad small', role: 'alert'}, e.message)));
    return {button, panel, stop() { alive = false; }};
  }
  return {mount, badge};
})();
