'use strict';
// The settings page (#/settings), its list of video games, and showUpload(), which other pages may call.
const VIDEO = {waiting: 'Waiting', working: 'Reading', verified: 'Ready', review: 'Needs your look', skipped: 'Left out', failed: 'Failed'};
let videosDrawn = '';

function secretField(c, key, label, hint, llm) {
  const from = c.secrets[key];
  const input = h('input', {id: 'set-' + key, name: key, 'data-llm': !!llm, type: 'password', autocomplete: 'off', placeholder: from === 'settings' ? 'Saved' : from === 'stack' ? 'Set in Portainer' : 'Not set'});
  const clear = from === 'settings' && h('button', {type: 'button', class: 'link small', onclick: () => ask(`Remove the saved ${label}?`, 'Remove', async () => { await (llm ? api('/llm', 'PUT', {keys: {[key]: ''}}) : api('/videos/config', 'PUT', {[key]: ''})); await drawSettings(); })}, 'Remove');
  return h('div', {class: 'wide'}, h('label', {}, label, input, h('small', {}, ...hint)), clear);
}
const link = (href, text) => h('a', {href, target: '_blank', rel: 'noreferrer'}, text);

// Vendor and model for one task. The vendor's own list is loaded when it is needed, so it is never out of date.
const MODEL_LISTS = {};
function aiPicker(ai, task) {
  const vendor = h('select', {id: 'ai-vendor-' + task.id}, task !== ai.tasks[0] && h('option', {value: '', selected: task.follows}, 'Same as above'),
    ...ai.vendors.map(v => h('option', {value: v.id, selected: !task.follows && v.id === task.vendor}, v.label + (v.ready ? '' : ' (not set up)'))));
  const box = h('div', {}), note = h('p', {class: 'small wide', role: 'status'});
  let model = null;
  const fill = async () => {
    const id = vendor.value, keep = id === task.vendor && !task.follows ? task.model : '';
    model = null; note.textContent = '';
    if (!id) return box.replaceChildren();
    model = h('select', {id: 'ai-model-' + task.id}, h('option', {value: keep}, keep || 'Loading the models'));
    box.replaceChildren(h('label', {}, 'Model', model));
    let list;
    try { list = await (MODEL_LISTS[id] ||= api(`/llm/${id}/models`)); }
    catch (e) {
      delete MODEL_LISTS[id];
      if (vendor.value !== id) return;
      note.textContent = e.message + '. You can also type the model\'s name.';
      model = h('input', {id: 'ai-model-' + task.id, value: keep, autocomplete: 'off', autocapitalize: 'off'});
      return box.replaceChildren(h('label', {}, 'Model', model));
    }
    if (vendor.value !== id) return;
    const now = model.value;
    model.replaceChildren(!now && h('option', {value: ''}, 'Choose a model') || '', ...now && !list.some(m => m.id === now) ? [h('option', {value: now, selected: true}, now)] : [],
      ...list.map(m => h('option', {value: m.id, selected: m.id === now}, m.label)));
  };
  vendor.onchange = fill;
  fill();
  return {rows: [h('label', {}, task.label, vendor), box, note], read() {
    if (!vendor.value) return null;
    if (!model?.value.trim()) return undefined;      // chosen together with a new key: the models can be listed only after saving
    return {vendor: vendor.value, model: model.value.trim()};
  }};
}

async function drawSettings() {
  const [c, ai] = await Promise.all([api('/videos/config'), api('/llm')]);
  if (page !== PAGES['#/settings']) return;
  const input = (name, label, props = {}, hint) => h('label', {class: name === 'github_repo' && 'wide'}, label, h('input', {id: 'set-' + name, name, value: c[name], ...props}), hint && h('small', {}, hint));
  const check = (name, label) => h('label', {class: 'check wide'}, h('input', {id: 'set-' + name, name, type: 'checkbox', checked: c[name]}), label);
  const select = (name, label, options, hint) => h('label', {class: 'wide'}, label, h('select', {id: 'set-' + name, name}, ...options.map(([v, t]) => h('option', {value: v, selected: v === c[name]}, t))), hint && h('small', {}, hint));
  const note = h('p', {class: 'small', role: 'status'}), go = h('button', {}, 'Save settings');
  const user = h('input', {id: 'set-username', value: status.username || '', autocomplete: 'off'});
  const pickers = Object.fromEntries(ai.tasks.map(t => [t.id, aiPicker(ai, t)]));
  const address = h('input', {id: 'set-custom_url', value: ai.custom_url, placeholder: 'http://host.docker.internal:11434/v1', autocomplete: 'off', autocapitalize: 'off'});
  const form = h('form', {onsubmit: async e => {
    e.preventDefault(); go.disabled = true; note.className = 'small'; note.textContent = '';
    const body = {}, keys = {};
    for (const f of form.elements) {
      if (!f.name || (f.type === 'password' && !f.value)) continue;
      if ('llm' in f.dataset) { keys[f.name] = f.value; continue; }
      body[f.name] = f.type === 'checkbox' ? f.checked : f.type === 'number' ? +f.value : f.name === 'channels' ? f.value.split('\n') : f.value.trim();
    }
    try {
      const tasks = Object.fromEntries(Object.entries(pickers).map(([k, p]) => [k, p.read()]).filter(([, t]) => t !== undefined));
      const open = Object.keys(pickers).length > Object.keys(tasks).length;
      await api('/videos/config', 'PUT', body);
      await api('/llm', 'PUT', {keys, tasks, custom_url: address.value});
      for (const k in MODEL_LISTS) delete MODEL_LISTS[k];
      if (user.value.trim() && user.value.trim() !== status.username) await api('/settings', 'PUT', {username: user.value.trim()});
      await refresh(true);
      await drawSettings();
      const said = $('#set-note'); if (said) said.textContent = open ? 'Saved. The AI model is unchanged: pick the vendor again and choose its model.' : 'Saved';
    } catch (x) { note.className = 'bad small'; note.textContent = x.message; go.disabled = false; }
  }},
    h('section', {}, h('h3', {}, 'YouTube games'), h('div', {class: 'form'},
      h('label', {class: 'wide'}, 'Channels, one per line', h('textarea', {id: 'set-channels', name: 'channels', rows: 5, placeholder: '@handle'}, c.channels.join('\n')), h('small', {}, 'An @handle, a channel link or a channel id.')),
      input('limit', 'New videos per search', {type: 'number', min: 1, max: 100, required: true}, 'Each one uses transcript credits and the AI below.'),
      check('daily', 'Search for new videos every day'))),
    h('section', {}, h('h3', {}, 'Transcript services'), h('div', {class: 'form'},
      h('p', {class: 'small wide'}, 'One key is enough. With more, the app uses them from top to bottom and moves on when one has no free transcripts left. Don\'t add a payment method to these accounts, so they can\'t charge you.'),
      ...c.services.map(s => secretField(c, s.key, s.label + ' key', ['Free: ' + s.free + '. ', link(s.site, 'Get a key')])))),
    h('section', {}, h('h3', {}, 'AI models'), h('div', {class: 'form'},
      ...ai.tasks.flatMap(t => pickers[t.id].rows),
      h('p', {class: 'small dim wide'}, 'Pick a long-context model for transcripts: a game is about 30,000 tokens to read and up to as many to write. The deck chat always uses Claude.'),
      h('h4', {}, 'Keys'),
      secretField(ai, 'claude_token', 'Claude plan token', ['Run "claude setup-token" on a computer with Claude Code. The deck chat uses it too.'], true),
      secretField(ai, 'anthropic_key', 'Or an Anthropic API key', ['Billed per use. The plan token goes first.'], true),
      ...ai.vendors.filter(v => v.site).map(v => secretField(ai, v.id + '_key', v.label + ' key', [link(v.site, 'Get a key'), '. Save it to see its models.'], true)),
      h('h4', {}, 'Another service, or a model on your PC'),
      h('label', {class: 'wide'}, 'Address', address, h('small', {}, 'Any service with an OpenAI-compatible API, such as Ollama or LM Studio. host.docker.internal is the PC this app runs on.')),
      secretField(ai, 'custom_key', 'Its key, if it has one', [], true))),
    h('section', {}, h('h3', {}, 'Checks'), h('div', {class: 'form'},
      input('min_plays', 'Fewest plays in a game', {type: 'number', min: 1, max: 500, required: true}),
      input('min_ok', 'Plays that must pass, in %', {type: 'number', min: 0, max: 100, required: true}, 'A game below this waits for your look.'))),
    h('section', {}, h('h3', {}, 'GitHub'), h('div', {class: 'form'},
      check('github_upload', 'Upload finished games'),
      input('github_repo', 'Repository', {required: true, pattern: '[\\w.\\-]+/[\\w.\\-]+'}), input('github_branch', 'Branch', {required: true}),
      secretField(c, 'github_token', 'GitHub token', [link('https://github.com/settings/personal-access-tokens/new', 'Create a fine-grained token'), ' for this repository only, with Contents set to read and write.']))),
    h('section', {}, h('h3', {}, 'Archidekt'), h('div', {class: 'form'}, h('label', {}, 'Username', user))),
    h('div', {class: 'save row'}, go, note));
  note.id = 'set-note';
  $('#main').replaceChildren(h('div', {class: 'set'}, h('h2', {}, 'Settings'), h('section', {id: 'videos'}), form));
  videosDrawn = '';
  await drawVideos();
}

async function drawVideos() {
  const v = await api('/videos'), box = $('#videos'), now = JSON.stringify(v);
  if (!box || now === videosDrawn) return;
  videosDrawn = now;
  const busy = v.videos.filter(x => ['waiting', 'working'].includes(x.status)).length;
  const go = (x, action) => () => act(async () => { await api(`/videos/${x.id}/${action}`, 'POST'); });
  const row = x => h('li', {}, h('strong', {}, x.title || x.id), h('span', {class: 'state ' + x.status}, VIDEO[x.status]),
    h('span', {class: 'small dim'}, [x.channel, x.published, x.note, x.uploaded && 'On GitHub'].filter(Boolean).join(' · ')),
    x.status !== 'working' && h('div', {class: 'row'}, x.url && link(x.url, 'Video'),
      x.status === 'review' && h('button', {class: 'link', onclick: go(x, 'accept')}, 'Use it anyway'),
      x.status !== 'waiting' && h('button', {class: 'link', onclick: x.status === 'verified' ? () => ask('Read this game again? The current result is replaced.', 'Read again', () => api(`/videos/${x.id}/retry`, 'POST')) : go(x, 'retry')}, 'Read again'),
      h('button', {class: 'link', onclick: () => ask(`Remove ${x.title || x.id} from this app?`, 'Remove', () => api('/videos/' + x.id, 'DELETE'))}, 'Remove')));
  box.replaceChildren(...[h('h3', {}, 'Video games'),
    h('div', {class: 'row'}, h('button', {disabled: v.searching, onclick: () => act(() => api('/videos/search', 'POST'))}, v.searching ? 'Searching' : 'Search for new videos'),
      h('button', {class: 'quiet', onclick: showUpload}, 'Add a transcript')),
    v.blocked && h('p', {class: 'bad'}, v.blocked + (busy ? `. ${many(busy, 'video')} waiting.` : '')), v.upload_error && h('p', {class: 'bad'}, 'Upload to GitHub: ' + v.upload_error),
    !v.blocked && v.spent.length > 0 && h('p', {class: 'small dim'}, `Skipped for now: ${v.spent.join(', ')}.`), v.note && h('p', {class: 'small dim'}, v.note),
    v.videos.length ? h('ul', {class: 'videos'}, ...v.videos.map(row)) : h('p', {class: 'dim'}, 'Games from your channels and transcripts appear here.')].filter(Boolean));
}

function showUpload() {
  const field = (id, label, tag, props, hint) => { const e = h(tag, {id: 'up-' + id, ...props}); return [e, h('label', {}, label, e, hint && h('small', {class: 'dim'}, hint))]; };
  const [file, fileRow] = field('file', 'Transcript file (.txt, .srt, .vtt or .docx)', 'input', {type: 'file', accept: '.txt,.srt,.vtt,.docx'});
  const [text, textRow] = field('text', 'Or paste it', 'textarea', {rows: 5});
  const [url, urlRow] = field('link', 'YouTube link', 'input', {type: 'text', inputmode: 'url'}, 'With only a link, the app fetches the transcript.');
  const [title, titleRow] = field('title', 'Title', 'input', {});
  const [lists, listsRow] = field('decks', 'Archidekt links of the decks', 'textarea', {rows: 3}, 'Or paste the video\'s description. With the lists, the cards are checked much better.');
  const err = h('p', {class: 'bad', role: 'alert'}), go = h('button', {}, 'Add');
  dialog('', h('h3', {}, 'Add a transcript'), h('form', {onsubmit: async e => {
    e.preventDefault(); go.disabled = true; err.textContent = '';
    try {
      const f = file.files[0], body = {link: url.value, title: title.value, decks: lists.value, text: text.value};
      if (f) {
        if (f.size > 20e6) throw Error('That file is too large');
        body.filename = f.name;
        body.file = await new Promise((yes, no) => { const r = new FileReader(); r.onload = () => yes(r.result.split(',')[1] || ''); r.onerror = () => no(Error('The file could not be read')); r.readAsDataURL(f); });
      }
      await api('/videos', 'POST', body);
      close();
      if (location.hash === '#/settings') await drawVideos(); else location.hash = '#/settings';
    } catch (x) { err.textContent = x.message; go.disabled = false; }
  }}, fileRow, textRow, urlRow, titleRow, listsRow, err, h('div', {class: 'row'}, go, cancel())));
}

// Redrawn only on arrival and after a save, so half-typed settings survive.
PAGES['#/settings'] = {draw: () => $('.set') ? drawVideos() : drawSettings()};
const mark = () => { const a = $('#settings'); location.hash === '#/settings' ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'); };
addEventListener('hashchange', mark); mark();
