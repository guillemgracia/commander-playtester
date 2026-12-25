'use strict';
// The prompts page (#/prompts): what the AI is told when it reads a video game, with every version. See prompts.py.
let promptKind = 'synthesis';

function promptResults(r) {
  if (!r) return 'No game read with it yet';
  return `${many(r.games, 'game')} read, ${r.passed} passed. On average ${num(r.plays, 0)} plays, ${num(r.lands, 0)} lands, ${num(r.empty)} turns without a play`;
}

async function drawPrompts(said = '', show = null) {
  const v = await api('/prompts');
  if (page !== PAGES['#/prompts']) return;
  const p = v.prompts.find(x => x.id === promptKind), of = name => p.versions.find(x => x.name === name), title = x => x.name === p.standard ? x.name + ', the standard' : x.name;
  const shown = of(show) || of(p.active);
  const text = h('textarea', {id: 'prompt-text', rows: 24, spellcheck: 'false'}, shown.text), note = h('input', {id: 'prompt-note', maxlength: 300, autocomplete: 'off', placeholder: 'For example: asks for every land'});
  const status = h('p', {role: 'status', class: 'small'}, said), save = h('button', {type: 'button'}, 'Save and use');
  const changed = () => text.value.trim() !== shown.text;
  const leave = fn => () => changed() ? ask('Leave without saving your changes?', 'Leave', fn) : fn();
  const work = (fn, done) => async () => {
    status.className = 'small';
    try { const r = await fn(); await drawPrompts(typeof done === 'function' ? done(r) : done); } catch (e) { status.className = 'bad'; status.textContent = e.message; }
  };
  const use = name => work(() => api('/prompts/' + p.id, 'PUT', {name}), `${name} is used from the next game on.`);
  save.onclick = () => changed() ? work(() => api('/prompts/' + p.id, 'POST', {text: text.value, note: note.value}), r => `Saved. ${r.name} is used from the next game on.`)() : (status.textContent = 'Nothing has changed.');
  const row = x => h('li', {}, h('strong', {}, title(x)), h('span', {class: 'state ' + (x.name === p.active ? 'verified' : 'waiting')}, x.name === p.active ? 'In use' : ''),
    x.note && h('span', {class: 'wide'}, x.note), h('span', {class: 'small dim wide'}, `${when(x.created)} · ${promptResults(x.results)}`),
    h('div', {class: 'row'}, x.name === shown.name ? h('span', {class: 'small dim'}, 'Shown above') : h('button', {type: 'button', class: 'link', onclick: leave(() => { drawPrompts('', x.name); scrollTo(0, 0); $('#main').scrollTop = 0; })}, 'Show'),
      x.name !== p.active && h('button', {type: 'button', class: 'link', onclick: leave(use(x.name))}, 'Use it')));
  $('#main').replaceChildren(h('div', {class: 'set', id: 'prompts'}, h('h2', {}, 'Prompts'),
    h('p', {class: 'dim'}, 'What the AI is told when it reads a video game. A change is used from the next game on, without an update of the app. Every version is kept, and each game remembers which one read it.'),
    h('div', {class: 'row kinds', role: 'group', 'aria-label': 'Prompt'}, ...v.prompts.map(x => h('button', {type: 'button', class: 'quiet', 'aria-pressed': String(x.id === p.id), onclick: leave(() => { promptKind = x.id; drawPrompts(); })}, x.label))),
    h('section', {}, h('h3', {}, p.label), h('p', {}, p.about),
      p.newer && h('p', {class: 'notice'}, `There is a newer standard, ${p.newer}: ${of(p.newer).note}. Yours stays in use until you change it. `, h('button', {type: 'button', class: 'link', onclick: leave(use(p.newer))}, `Use ${p.newer}`)),
      h('label', {for: 'prompt-text'}, shown.name === p.active ? `${title(shown)}, in use` : `${title(shown)}, not in use`), text,
      h('details', {}, h('summary', {}, 'What the app fills in'), h('p', {class: 'small'}, 'Each of these has to be in the prompt once. The app replaces it with the material of the game.'),
        h('ul', {class: 'fields'}, ...Object.entries(p.fields).map(([k, t]) => h('li', {}, h('code', {}, `{{${k}}}`), ' ' + t))),
        h('p', {class: 'small'}, 'The format of the answer is fixed in the app and is sent along with the prompt, so an edit cannot change it.')),
      h('label', {}, 'What you changed (optional)', note),
      h('div', {class: 'row'}, save, shown.name !== p.active && h('button', {type: 'button', class: 'quiet', onclick: leave(use(shown.name))}, `Use ${shown.name}`),
        p.before && p.before !== p.active && of(p.before) && h('button', {type: 'button', class: 'quiet', onclick: leave(use(p.before))}, `Go back to ${p.before}`),
        p.active !== p.standard && p.before !== p.standard && h('button', {type: 'button', class: 'quiet', onclick: leave(use(p.standard))}, `Use the standard, ${p.standard}`)), status),
    h('section', {}, h('h3', {}, 'Versions'), h('p', {class: 'small dim'}, 'The results come from different videos and models, so only a large difference over many games says something about the prompt.'), h('ul', {class: 'videos'}, ...p.versions.map(row)),
      h('p', {class: 'small dim'}, !v.github ? 'New versions from GitHub arrive only with GITHUB_TOKEN set in Portainer.' : v.problem ? `New versions could not be fetched: ${v.problem}.` : v.looked ? `Looked for new versions on GitHub ${when(v.looked)}.` : 'The app looks for new versions on GitHub every 15 minutes.'),
      v.github && h('button', {type: 'button', class: 'quiet', onclick: leave(work(() => api('/prompts/look', 'POST'), r => r.problem ? '' : 'Looked for new versions.'))}, 'Look for new versions'))));
}

// Redrawn only on arrival and after a change, so that half-typed text survives.
PAGES['#/prompts'] = {draw: () => $('#prompts') ? null : drawPrompts()};
