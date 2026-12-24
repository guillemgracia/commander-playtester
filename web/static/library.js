'use strict';
// The training data page (#/library): what the matches database holds, and a button to download it. Uses the helpers of app.js.
PAGES['#/library'] = {draw: async () => {
  const SOURCE = {forge: 'Forge playtests', video: 'Video games', mage: 'mage-bench'}, SCORE = ['Good', 'Simple mistake', 'Invalid'];
  const r = await api('/library'), n = x => x.toLocaleString('en');
  if (page !== PAGES['#/library']) return;
  const fact = (k, v) => h('div', {}, h('dt', {}, k), h('dd', {}, v));
  const sum = k => r.sources.reduce((a, s) => a + s[k], 0), judged = Object.keys(r.scores).length > 0, usable = Object.values(r.splits).reduce((a, b) => a + b, 0);
  const cells = row => h('tr', {}, ...row.map(x => h('td', {}, x)));
  const size = r.bytes < 1e6 ? 'Under 1 MB' : n(Math.round(r.bytes / 1e6)) + ' MB';
  $('#main').replaceChildren(h('div', {class: 'set'}, h('h2', {}, 'Training data'),
    h('p', {style: 'margin:12px 0 20px'}, 'Every finished match, with its decks, brackets, result, judge score and plays, in one file for training your own AI. New matches are added by themselves, and stay here when you delete a playtest.'),
    r.error && h('p', {class: 'bad'}, 'Some matches could not be added: ' + r.error),
    h('div', {class: 'row'}, h('button', {onclick: () => { location.href = '/api/library/matches.db'; }}, 'Download the database'), h('span', {class: 'dim small'}, size)),
    r.sources.length ? h('div', {class: 'scroll', style: 'margin-top:20px'}, h('table', {}, h('thead', {}, h('tr', {}, ...['Source', 'Matches', 'With plays', 'Plays', 'Judged'].map(t => h('th', {}, t)))),
      h('tbody', {}, ...r.sources.map(s => cells([SOURCE[s.source] || s.source, n(s.matches), n(s.recorded), n(s.steps), n(s.judged)]))))) : h('p', {class: 'dim'}, 'No matches yet.'),
    h('dl', {class: 'facts'},
      fact('Ready to train on', n(usable)), fact('Used to learn', n(r.splits.train || 0)), fact('Kept for checking', n(r.splits.validation || 0)), fact('Kept for the final test', n(r.splits.test || 0)),
      fact('Deck versions', n(r.decks)), fact('Over the time limit', n(r.timed_out)), ...(r.doubtful ? [fact('Look-ahead in doubt', n(r.doubtful))] : []), fact('Reviewed by you', n(r.reviewed)), fact('Your notes', n(r.notes)), ...(judged ? SCORE.map((t, i) => fact('Scored: ' + t.toLowerCase(), n(r.scores[i] || 0))) : [])),
    h('p', {class: 'dim small', style: 'margin-top:20px'}, 'Ready to train on leaves out games that were cut off, games played twice, games without their plays, and matches scored as invalid. They stay in the file with their score, so you can also study what went wrong. Your own score goes before the judge\'s, and matches without a score are included.'),
    r.doubtful > 0 && h('p', {class: 'dim small'}, 'Look-ahead in doubt: matches played before the look-ahead AI was fixed. Forge\'s standard AI may have made many of its plays. They are tagged and stay in the file.')));
}};
(() => {
  const mark = () => { const a = $('#library'); location.hash === '#/library' ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'); };
  addEventListener('hashchange', mark); mark();
})();
