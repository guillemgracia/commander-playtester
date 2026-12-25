'use strict';
// The settings page (#/settings). What the app does with the channels is on the training data page, see videos.js.

// Keys are set in Portainer. The page says which are there, and removes the ones that were typed into the app before that.
function keyRow(c, key, label, hint, llm) {
  const {variable, stack, saved} = c.secrets[key];
  const forget = () => ask(`Remove the saved ${label}?`, 'Remove', async () => { await (llm ? api('/llm', 'PUT', {keys: {[key]: ''}}) : api('/videos/config', 'PUT', {[key]: ''})); await drawSettings(); });
  return h('div', {class: 'key wide'}, h('strong', {}, label), h('span', {class: 'state ' + (stack ? 'verified' : saved ? '' : 'waiting')}, stack ? 'Set in Portainer' : saved ? 'Saved in the app' : 'Not set'),
    h('small', {}, h('code', {}, variable), ' ', ...hint),
    saved && h('small', {}, stack ? 'An older copy is still saved in the app and is not used. ' : `The copy saved in the app still works. Set ${variable} in Portainer, then remove it here. `, h('button', {type: 'button', class: 'link small', onclick: forget}, 'Remove saved copy')));
}
const fromStack = name => 'Set in the stack by ' + name + '.';
const link = (href, text) => h('a', {href, target: '_blank', rel: 'noreferrer'}, text);

// Vendor and model for one task. The vendor's own list is loaded when it is needed, so it is never out of date.
const MODEL_LISTS = {};
function aiPicker(ai, task) {
  const vendor = h('select', {id: 'ai-vendor-' + task.id, disabled: !!task.stack}, (task.standIn ? !task.vendor : task !== ai.tasks[0]) && h('option', {value: '', selected: task.follows || !task.vendor}, task.standIn ? 'Choose a vendor' : 'Same as above'),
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
  if (task.stack) {
    box.replaceChildren(h('label', {}, 'Model', h('input', {id: 'ai-model-' + task.id, value: task.model, disabled: true})));
    note.textContent = fromStack(task.stack);
    return {rows: [h('label', {}, task.label, vendor), box, note], fixed: true};
  }
  vendor.onchange = fill;
  fill();
  return {rows: [h('label', {}, task.label, vendor), box, note], read() {
    if (!vendor.value) return null;
    if (!model?.value.trim()) return undefined;      // chosen together with a new key: the models can be listed only after saving
    return {vendor: vendor.value, model: model.value.trim()};
  }};
}

// The models that take over when the first one reaches its limit, in order.
function standIns(ai) {
  const list = h('ol', {class: 'standins wide'}), add = h('button', {type: 'button', class: 'quiet', onclick: () => { rows.push(row({})); draw(); rows.at(-1).node.querySelector('select').focus(); }}, 'Add a model');
  let made = 0;
  const cost = x => x.model && h('small', {class: x.paid ? 'paid' : 'dim'}, (x.paid ? 'Can cost money. ' : '') + x.cost + (x.ready ? '' : '. Its key is not set') + (x.until ? `. ${x.why}, asked again ${when(x.until)}` : ''));
  const row = x => {
    const p = aiPicker(ai, {id: 'next-' + made++, label: 'Vendor', standIn: true, vendor: x.vendor, model: x.model, stack: x.vendor && ai.next_stack});
    const r = {read: p.read, node: h('li', {}, h('div', {class: 'form'}, ...p.rows), cost(x) || h('small', {class: 'dim'}, 'Its cost is shown after saving.'))};
    const move = by => () => { const i = rows.indexOf(r), to = i + by; if (to < 0 || to >= rows.length) return; rows.splice(i, 1); rows.splice(to, 0, r); draw(); };
    if (!ai.next_stack) r.node.append(h('div', {class: 'row small'}, h('button', {type: 'button', class: 'link', onclick: move(-1)}, 'Up'), h('button', {type: 'button', class: 'link', onclick: move(1)}, 'Down'),
      h('button', {type: 'button', class: 'link', onclick: () => { rows.splice(rows.indexOf(r), 1); draw(); }}, 'Remove')));
    return r;
  };
  const draw = () => list.replaceChildren(...rows.map(r => r.node));
  const rows = ai.next.map(row);
  draw();
  return {fixed: !!ai.next_stack, nodes: [h('h4', {}, 'When its limit is reached'), h('p', {class: 'small wide'}, 'The next model with a key takes over, from top to bottom, and the first one goes on when its limit renews. Only models in this list are used, so nothing is paid for unless you add a paid one.'),
    list, ai.next_stack ? h('p', {class: 'small wide'}, fromStack(ai.next_stack)) : h('div', {class: 'wide'}, add)],
    read: () => rows.map(r => r.read())};
}

async function drawSettings() {
  const [c, ai] = await Promise.all([api('/videos/config'), api('/llm')]);
  if (page !== PAGES['#/settings']) return;
  const said = (name, hint) => (c.stack[name] || hint) && h('small', {}, c.stack[name] ? fromStack(c.stack[name]) : hint);
  const input = (name, label, props = {}, hint) => h('label', {class: name === 'github_repo' && 'wide'}, label, h('input', {id: 'set-' + name, name, value: c[name], disabled: !!c.stack[name], ...props}), said(name, hint));
  const words = (name, label, hint) => h('label', {class: 'wide'}, label, h('textarea', {id: 'set-' + name, name, rows: name === 'title_skip' ? 6 : 2, disabled: !!c.stack[name]}, c[name].join(', ')), said(name, hint));
  const check = (name, label, hint) => h('label', {class: 'check wide'}, h('input', {id: 'set-' + name, name, type: 'checkbox', checked: c[name], disabled: !!c.stack[name]}), h('span', {}, label, said(name, hint)));
  const note = h('p', {class: 'small', role: 'status'}), go = h('button', {}, 'Save settings');
  const pickers = Object.fromEntries(ai.tasks.map(t => [t.id, aiPicker(ai, t)]));
  const others = standIns(ai);
  const address = h('input', {id: 'set-custom_url', value: ai.custom_url, placeholder: 'http://host.docker.internal:11434/v1', autocomplete: 'off', autocapitalize: 'off', disabled: !!ai.custom_url_stack});
  const form = h('form', {onsubmit: async e => {
    e.preventDefault(); go.disabled = true; note.className = 'small'; note.textContent = '';
    const body = {};
    for (const f of form.elements) {
      if (!f.name || f.disabled) continue;
      body[f.name] = f.type === 'checkbox' ? f.checked : f.type === 'number' ? +f.value : f.tagName === 'TEXTAREA' ? f.value.split(f.name === 'channels' ? '\n' : /[,\n]/) : f.value.trim();
    }
    try {
      const tasks = Object.fromEntries(Object.entries(pickers).filter(([, p]) => !p.fixed).map(([k, p]) => [k, p.read()]).filter(([, t]) => t !== undefined));
      const next = others.fixed ? [] : others.read();
      const open = Object.values(pickers).filter(p => !p.fixed).length > Object.keys(tasks).length || next.includes(undefined);
      await api('/videos/config', 'PUT', body);
      await api('/llm', 'PUT', {tasks, ...!others.fixed && {next: next.filter(Boolean)}, ...!ai.custom_url_stack && {custom_url: address.value}});
      for (const k in MODEL_LISTS) delete MODEL_LISTS[k];
      await refresh(true);
      await drawSettings();
      const saved = $('#set-note'); if (saved) saved.textContent = open ? 'Saved, except for an AI vendor without a model: pick the vendor again and choose its model.' : 'Saved';
    } catch (x) { note.className = 'bad small'; note.textContent = x.message; go.disabled = false; }
  }},
    h('section', {}, h('h3', {}, 'YouTube games'), h('p', {class: 'small'}, 'How far each channel is, its videos and their transcripts are in ', h('a', {href: '#/library'}, 'Training data'), '.'), h('div', {class: 'form'},
      h('label', {class: 'wide'}, 'Channels, one per line', h('textarea', {id: 'set-channels', name: 'channels', rows: 5, placeholder: '@handle', disabled: !!c.stack.channels}, c.channels.join('\n')), said('channels', 'An @handle, a channel link or a channel id.')),
      check('daily', 'Work through these channels', 'Lists each channel back to its first video, fetches the transcripts of its likely games from the oldest to today, and then looks for new videos every day. It pauses when the free transcripts run out and goes on when they renew.'),
      input('limit', 'Games the AI reads per day', {type: 'number', min: 1, max: 100, required: true}, 'The limit protects your AI allowance. Transcripts above it wait for the next day. Your own transcripts don\'t count.'),
      words('title_words', 'Words that mark a game', 'A title needs one of them, separated by commas. Videos under 20 minutes are left out.'),
      words('title_skip', 'Words that rule one out', 'Each video left out saves a transcript. A # stands for a number: "command zone #" rules out The Command Zone 47.'))),
    h('section', {}, h('h3', {}, 'Transcript services'), h('div', {class: 'form'},
      h('p', {class: 'small wide'}, 'One key is enough, set in Portainer under the name shown here. With more, the app uses them from top to bottom and moves on when one has no free transcripts left. Don\'t add a payment method to these accounts, so they can\'t charge you.'),
      ...c.services.map(s => keyRow(c, s.key, s.label + ' key', ['Free: ' + s.free + '. ', link(s.site, 'Get a key')])))),
    h('section', {}, h('h3', {}, 'AI models'), h('p', {class: 'small'}, 'What the AI is told is in ', h('a', {href: '#/prompts'}, 'Prompts'), '.'), h('div', {class: 'form'},
      ...ai.gateway ? [h('p', {class: 'wide'}, `Your LLM gateway at ${ai.gateway} reads the transcripts, under the name "${ai.tasks[0].model}" (or "transcripts", its old name). Which model answers, and which one takes over at a limit, is set there. Games that did not pass are rebuilt under the name "reconstruction", or the same one while the gateway has no such rule. The deck chat still uses Claude.`), h('p', {class: 'small wide'}, fromStack('GATEWAY_URL'))] : [
      ...ai.tasks.flatMap(t => pickers[t.id].rows),
      h('small', {class: 'wide ' + (ai.first.paid ? 'paid' : 'dim')}, (ai.first.paid ? 'Can cost money. ' : '') + ai.first.cost + (ai.first.until ? `. ${ai.first.why}, asked again ${when(ai.first.until)}` : '')),
      h('p', {class: 'small dim wide'}, 'Pick a long-context model for transcripts: a game is about 30,000 tokens to read and up to as many to write. The deck chat always uses Claude.'),
      ...others.nodes],
      h('h4', {}, 'Keys'),
      keyRow(ai, 'claude_token', 'Claude plan token', ['Run "claude setup-token" on a computer with Claude Code. The deck chat uses it too.'], true),
      keyRow(ai, 'anthropic_key', 'Or an Anthropic API key', ['Billed per use. The plan token goes first.'], true),
      ...ai.gateway ? [keyRow(ai, 'gateway_key', 'LLM gateway key', ['The key that the gateway has for this app.'], true)] : [...ai.vendors.filter(v => v.site).map(v => keyRow(ai, v.id + '_key', v.label + ' key', [link(v.site, 'Get a key'), '. Its models are listed once it is set.'], true)),
      h('h4', {}, 'Another service, or a model on your PC'),
      h('label', {class: 'wide'}, 'Address', address, h('small', {}, ai.custom_url_stack ? fromStack(ai.custom_url_stack) : 'Any service with an OpenAI-compatible API, such as Ollama or LM Studio. host.docker.internal is the PC this app runs on.')),
      keyRow(ai, 'custom_key', 'Its key, if it has one', [], true)])),
    h('section', {}, h('h3', {}, 'Checks'), h('div', {class: 'form'},
      input('min_plays', 'Fewest plays in a game', {type: 'number', min: 1, max: 500, required: true}),
      input('min_ok', 'Plays that must pass, in %', {type: 'number', min: 0, max: 100, required: true}, 'A game below this waits for your look.'),
      input('parallel', 'Games at the same time', {type: 'number', min: 1, max: 10, required: true}, 'In each stage: AI reading, checking and rebuilding. More is faster until the AI reaches its limit per minute.'),
      input('rebuilds', 'Failed games to rebuild per day', {type: 'number', min: 0, max: 100, required: true}, 'A game that does not pass is read once more, in small parts, and Forge plays the result to find what is missing. It takes about 3 to 8 requests to the AI. 0 leaves it to the "Rebuild it" button.'))),
    h('section', {}, h('h3', {}, 'GitHub'), h('div', {class: 'form'},
      check('github_upload', 'Upload finished games'),
      input('github_repo', 'Repository', {required: true, pattern: '[\\w.\\-]+/[\\w.\\-]+'}), input('github_branch', 'Branch', {required: true}),
      keyRow(c, 'github_token', 'GitHub token', [link('https://github.com/settings/personal-access-tokens/new', 'Create a fine-grained token'), ' for this repository only, with Contents set to read and write.']))),
    h('div', {class: 'save row'}, go, note));
  note.id = 'set-note';
  $('#main').replaceChildren(h('div', {class: 'set'}, h('h2', {}, 'Settings'), h('p', {class: 'dim'}, 'Keys are set in Portainer, as environment variables of the stack. The rest can be changed here, unless docker-compose.yml or Portainer sets it.'),
    ...[...c.problems, ...ai.problems].map(p => h('p', {class: 'bad', role: 'alert'}, p)), h('section', {id: 'users'}), form));
  await drawUsers(true);
}

// Redrawn only on arrival and after a save, so half-typed settings survive.
PAGES['#/settings'] = {draw: () => $('#users') ? drawUsers() : drawSettings()};
const mark = () => { const a = $('#settings'); location.hash === '#/settings' ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'); };
addEventListener('hashchange', mark); mark();
