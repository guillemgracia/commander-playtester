'use strict';
// The settings page (#/settings), its list of video games, and showUpload(), which other pages may call.
const STEPS = ['Transcript', 'Synthesized', 'Judged'];
let videosDrawn = '';
let servicesOpen = false;
const openLists = new Map();      // the channels whose videos are shown -> how many of them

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
    h('section', {}, h('h3', {}, 'YouTube games'), h('div', {class: 'form'},
      h('label', {class: 'wide'}, 'Channels, one per line', h('textarea', {id: 'set-channels', name: 'channels', rows: 5, placeholder: '@handle', disabled: !!c.stack.channels}, c.channels.join('\n')), said('channels', 'An @handle, a channel link or a channel id.')),
      check('daily', 'Work through these channels', 'Lists each channel back to its first video, fetches the transcripts of its likely games from the oldest to today, and then looks for new videos every day. It pauses when the free transcripts run out and goes on when they renew.'),
      input('limit', 'Games the AI reads per day', {type: 'number', min: 1, max: 100, required: true}, 'The limit protects your AI allowance. Transcripts above it wait for the next day. Your own transcripts don\'t count.'),
      words('title_words', 'Words that mark a game', 'A title needs one of them, separated by commas. Videos under 20 minutes are left out.'),
      words('title_skip', 'Words that rule one out', 'Each video left out saves a transcript. A # stands for a number: "command zone #" rules out The Command Zone 47.'))),
    h('section', {}, h('h3', {}, 'Transcript services'), h('div', {class: 'form'},
      h('p', {class: 'small wide'}, 'One key is enough, set in Portainer under the name shown here. With more, the app uses them from top to bottom and moves on when one has no free transcripts left. Don\'t add a payment method to these accounts, so they can\'t charge you.'),
      ...c.services.map(s => keyRow(c, s.key, s.label + ' key', ['Free: ' + s.free + '. ', link(s.site, 'Get a key')])))),
    h('section', {}, h('h3', {}, 'AI models'), h('div', {class: 'form'},
      ...ai.gateway ? [h('p', {class: 'wide'}, `Your LLM gateway at ${ai.gateway} reads the transcripts, under the name "${ai.tasks[0].model}". Which model answers, and which one takes over at a limit, is set there. The deck chat still uses Claude.`), h('p', {class: 'small wide'}, fromStack('GATEWAY_URL'))] : [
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
      input('rounds', 'Times the judge sends a game back', {type: 'number', min: 0, max: 5, required: true}, 'The judge checks each game from a video and tells the AI what breaks the rules or seems to be missing. Each time costs about one more reading. 0 turns it off.'))),
    h('section', {}, h('h3', {}, 'GitHub'), h('div', {class: 'form'},
      check('github_upload', 'Upload finished games'),
      input('github_repo', 'Repository', {required: true, pattern: '[\\w.\\-]+/[\\w.\\-]+'}), input('github_branch', 'Branch', {required: true}),
      keyRow(c, 'github_token', 'GitHub token', [link('https://github.com/settings/personal-access-tokens/new', 'Create a fine-grained token'), ' for this repository only, with Contents set to read and write.']))),
    h('div', {class: 'save row'}, go, note));
  note.id = 'set-note';
  $('#main').replaceChildren(h('div', {class: 'set'}, h('h2', {}, 'Settings'), h('p', {class: 'dim'}, 'Keys are set in Portainer, as environment variables of the stack. The rest can be changed here, unless docker-compose.yml or Portainer sets it.'),
    ...[...c.problems, ...ai.problems].map(p => h('p', {class: 'bad', role: 'alert'}, p)), h('section', {id: 'users'}), h('section', {id: 'videos'}), form));
  videosDrawn = '';
  await Promise.all([drawUsers(true), drawVideos()]);
}

// How far one video is: the steps it has behind it, the one it is at, and how the judge decided.
function steps(x, v) {
  const at = x.status === 'working' ? (v.stage?.startsWith('Correcting') ? 2 : 1) : x.status === 'fetching' ? 0 : -1, done = at >= 0 ? at : x.done;
  const mark = i => x.status === 'failed' && i === done ? ['failed', '✕', 'failed'] : i < done ? ['done', '✓', 'done'] : i === at ? ['at', '●', 'now'] : ['', '○', 'not yet'];
  return h('ol', {class: 'vsteps wide'}, ...STEPS.map((name, i) => { const [cls, sign, said] = mark(i); return h('li', {class: cls}, h('span', {'aria-hidden': 'true'}, sign), name, h('span', {class: 'sr'}, ', ' + said)); }),
    x.passed != null ? h('li', {class: x.passed ? 'pass' : 'nopass'}, x.passed ? 'Pass' : 'No pass') : x.status === 'skipped' ? h('li', {class: 'nopass'}, 'Not used') : null);
}

function videoRow(x, v) {
  const go = action => () => act(() => api(`/videos/${x.id}/${action}`, 'POST')), idle = !['working', 'fetching'].includes(x.status);
  const said = [x.published, x.status === 'working' && `${v.stage}, ${v.minutes} min`, x.passed && x.score === 1 && 'simple mistakes', x.note, x.uploaded && 'on GitHub'].filter(Boolean).join(' · ');
  const again = () => x.status === 'verified' ? ask('Read this game again? The current result is replaced.', 'Read again', () => api(`/videos/${x.id}/retry`, 'POST')) : go('retry')();
  return h('li', {class: ['waiting', 'listed'].includes(x.status) && !x.mine ? 'pending' : ''}, x.url ? link(x.url, x.title || x.id) : h('strong', {}, x.title || x.id), ['waiting', 'listed'].includes(x.status) && !x.mine && h('button', {class: 'link small', onclick: go('leave')}, 'Leave out'), steps(x, v), said && h('span', {class: 'small dim wide'}, said),
    idle && (x.mine || !['waiting', 'listed'].includes(x.status)) && h('div', {class: 'row'}, x.status === 'verified' && h('a', {href: '#/match/' + encodeURIComponent('video:' + x.id)}, 'Watch'),
      x.status === 'review' && h('button', {class: 'link', onclick: go('accept')}, 'Use it anyway'),
      !['waiting', 'listed'].includes(x.status) && h('button', {class: 'link', onclick: again}, x.done || x.status !== 'failed' ? 'Read again' : 'Try again'),
      x.mine && h('button', {class: 'link', onclick: () => ask(`Remove ${x.title || x.id} from this app?`, 'Remove', () => api('/videos/' + x.id, 'DELETE'))}, 'Remove')));
}

// A submenu with the videos of a channel, or with the ones the person added. Its videos are asked for when it is open.
function submenu(name, summary, list, v) {
  const shown = openLists.get(name), all = list || [];
  const toggle = () => { shown ? openLists.delete(name) : openLists.set(name, 25); videosDrawn = ''; drawVideos(); };
  return [h('button', {class: 'fold wide', 'aria-expanded': String(!!shown), onclick: toggle}, summary),
    shown && h('ul', {class: 'videos sub wide'}, ...all.slice(0, shown).map(x => videoRow({...x, mine: !name}, v))),
    shown && all.length > shown && h('button', {class: 'quiet wide', onclick: () => { openLists.set(name, shown + 50); videosDrawn = ''; drawVideos(); }}, `Show more (${(all.length - shown).toLocaleString()} left)`)];
}

// What the app did with each channel, and what comes next.
function channelRow(x, v, list) {
  const state = x.error ? x.error : !x.videos ? (x.busy || v.daily ? 'Not listed yet' : 'Not started') : !x.listed ? `Listing its videos, ${x.videos.toLocaleString()} so far` : null;
  const got = x.likely - x.to_fetch, current = x.listed && !x.error && !x.to_fetch && x.checked && Date.now() / 1000 - x.checked < 129600;
  const parts = [['pass', 'pass', x.passed], ['nopass', 'no pass', x.not_passed], ['read', 'for the AI', x.to_read], ['nogame', 'no game', x.skipped], ['nogame', 'failed', x.failed], ['left', 'to fetch', x.to_fetch]].filter(p => p[2]);
  return h('li', {}, h('strong', {}, x.name), h('span', {class: 'state ' + (x.error ? 'failed' : current ? 'verified' : 'waiting')}, current ? 'Up to date' : x.listed && x.likely ? Math.floor(100 * got / x.likely) + '%' : ''),
    state && h('span', {class: x.error ? 'small bad wide' : 'small dim wide'}, state),
    x.likely > 0 && h('span', {class: 'small dim wide'}, `${got.toLocaleString()} of ${x.likely.toLocaleString()} transcripts fetched`),
    x.likely > 0 && h('div', {class: 'split wide', role: 'img', 'aria-label': parts.map(([, t, n]) => `${n} ${t}`).join(', ')}, ...parts.map(([c, t, n]) => h('i', {class: c, style: `flex-grow:${n}`, title: `${n.toLocaleString()} ${t}`}))),
    x.likely > 0 && h('div', {class: 'key-row wide small'}, ...parts.map(([c, t, n]) => h('span', {}, h('i', {class: c}), h('b', {}, n.toLocaleString()), ' ' + t))),
    ...(x.likely - x.skipped > 0 ? submenu(x.name, many(x.likely - x.skipped, 'video'), list, v) : []),
    x.videos > 0 && h('div', {class: 'row small'}, x.checked && h('span', {class: 'dim'}, 'Looked at ' + when(x.checked)),
      x.aside + x.skipped > 0 && h('button', {class: 'link', onclick: () => showLeftOut(x.name)}, `Left out (${(x.aside + x.skipped).toLocaleString()})`)));
}

// What is left at each transcript service that has a key.
function serviceRow(s) {
  const c = s.credits, money = n => c.dollars ? '$' + n.toFixed(2) : n.toLocaleString();
  const left = c ? `${money(c.left)}${c.of ? ' of ' + money(c.of) : ''}${c.dollars ? '' : ' credits'} left${c.renews ? ', renews ' + new Date(c.renews).toLocaleDateString([], {day: 'numeric', month: 'short'}) : ''} (${when(c.at)})` : 'Credits left not known';
  return h('li', {}, h('strong', {}, s.label), h('span', {class: 'state ' + (s.until ? 'failed' : 'verified')}, s.until ? 'Paused' : 'In use'),
    h('span', {class: 'small dim wide'}, s.until ? `${s.why}. Asked again ${when(s.until)}. ${c ? left : ''}` : left));
}

async function showLeftOut(channel) {
  let rows;
  try { rows = await api('/videos/left-out?channel=' + encodeURIComponent(channel)); } catch (e) { return dialog('', h('h3', {}, e.message), cancel('Close')); }
  const box = h('div', {}), find = h('input', {type: 'search', placeholder: 'Find a title', 'aria-label': 'Find a title'}), PAGE = 100;
  const draw = shown => {
    const q = find.value.trim().toLowerCase(), list = rows.filter(r => r.title.toLowerCase().includes(q));
    box.replaceChildren(h('ul', {class: 'videos titles'}, ...list.slice(0, shown).map(r => {
      const read = h('button', {class: 'link small', onclick: async () => {
        read.disabled = true;
        try { await api(`/videos/${r.id}/${r.status === 'aside' ? 'pick' : 'retry'}`, 'POST'); read.textContent = 'Will be read'; } catch (e) { read.textContent = e.message; read.disabled = false; }
      }}, 'Read it');
      return h('li', {}, link(r.url, r.title || r.id), read, h('span', {class: 'small dim wide'}, [r.seconds && Math.round(r.seconds / 60) + ' min', r.status === 'skipped' && r.note].filter(Boolean).join(' · ')));
    })), !list.length && h('p', {class: 'dim'}, 'No title fits.') || '', list.length > shown && h('button', {class: 'quiet', onclick: () => draw(shown + PAGE)}, 'Show more') || '');
  };
  find.oninput = () => draw(PAGE);
  draw(PAGE);
  dialog('', h('h3', {}, 'Left out of ' + channel), h('p', {class: 'small dim'}, 'By the words in Settings, by length, or because there was no Commander game or transcript.'), find, box, h('div', {class: 'row keep'}, cancel('Close')));
}

// What happens now, with the buttons to pause, stop and go on.
function nowBox(v) {
  const set = state => () => act(async () => { await api('/videos/hold', 'PUT', {state}); const daily = $('#set-daily'); if (!state && daily && !daily.disabled) daily.checked = true; }), off = !v.daily && !v.searching, left = v.channels.reduce((a, x) => a + x.to_fetch, 0), read = v.channels.reduce((a, x) => a + x.to_read, 0);
  const title = v.hold === 'stopped' ? 'Stopped' : v.hold === 'paused' ? 'Paused' : v.fetch_blocked ? 'Waiting for free transcripts' : v.fetching ? 'Fetching transcripts' : v.searching ? 'Listing the channels' : off ? 'Not started' : left ? 'Fetching transcripts' : 'Watching for new videos';
  const fetch = v.hold ? (v.fetching ? `Finishing ${v.fetching}` : 'Nothing is fetched. Everything so far is kept.') : v.fetch_blocked ? `${v.fetch_blocked}. The app tries again by itself, next ${when(v.fetch_until)}.` : v.fetching || (off ? 'Start works through your channels, from their first game to today.' : left ? `${many(left, 'transcript')} to go` : 'All transcripts are here. New videos are looked for every day.');
  const ai = v.reading ? `${v.stage}: ${v.reading.title || v.reading.id}, ${v.minutes} min${v.model ? ', with ' + v.model : ''}` : v.hold === 'stopped' ? 'Stopped too' : v.blocked ? `Paused: ${v.blocked}. Tries again ${when(v.until)}.` : !read ? 'Nothing to read' : v.waiting_for_tomorrow ? `Goes on tomorrow with ${many(read, 'game')}` : `${many(read, 'game')} to read`;
  return h('div', {class: 'nowbox'}, h('strong', {role: 'status'}, title), h('div', {class: 'row'},
      v.hold || off ? !(off && !v.hold && v.daily_fixed) && h('button', {onclick: set('')}, v.hold === 'paused' ? 'Resume' : 'Start') : h('button', {onclick: set('paused')}, 'Pause'),
      v.hold !== 'stopped' && !(off && !v.hold) && h('button', {class: 'quiet', onclick: set('stopped')}, 'Stop')),
    h('dl', {}, h('dt', {}, 'Transcripts'), h('dd', {}, fetch), h('dt', {}, 'AI'), h('dd', {}, ai, h('small', {class: 'dim'}, ` Read today: ${v.read_today} of ${v.limit}`))),
    h('p', {class: 'small dim'}, v.hold === 'paused' ? 'The AI and the judge go on with the transcripts that are here. Stop rests them too.' : v.hold === 'stopped' ? 'It stays stopped, also after an update, until you press Start.' : ''));
}

async function drawVideos() {
  const [v, ...lists] = await Promise.all([api('/videos'), ...[...openLists.keys()].map(async n => [n, await api('/videos/list?channel=' + encodeURIComponent(n))])]);
  const box = $('#videos'), now = JSON.stringify([v, lists]), of = Object.fromEntries(lists);
  if (!box || now === videosDrawn) return;
  videosDrawn = now;
  const resting = v.services.filter(s => s.until).length;
  box.replaceChildren(...[h('h3', {}, 'Video games'), v.channels.length > 0 && nowBox(v),
    v.upload_error && h('p', {class: 'bad'}, 'Upload to GitHub: ' + v.upload_error),
    h('div', {class: 'row'}, h('button', {class: 'quiet', onclick: showUpload}, 'Add a transcript'),
      v.channels.length > 0 && !v.hold && h('button', {class: 'quiet', disabled: v.searching, onclick: () => act(() => api('/videos/search', 'POST'))}, v.searching ? 'Listing the channels' : v.channels.every(x => x.listed) ? 'Look for new videos' : 'List the channels')),
    h('ul', {class: 'videos'}, ...v.channels.map(x => channelRow(x, v, of[x.name])),
      v.own > 0 && h('li', {}, h('strong', {class: 'wide'}, 'Added by you'), ...submenu('', many(v.own, 'video'), of[''], v)),
      v.services.length > 0 && h('li', {}, h('strong', {class: 'wide'}, 'Transcript services'), h('button', {class: 'fold wide', 'aria-expanded': String(servicesOpen), onclick: () => { servicesOpen = !servicesOpen; videosDrawn = ''; drawVideos(); }}, `${v.services.length - resting} in use, ${resting} paused`),
        servicesOpen && h('ul', {class: 'videos sub wide'}, ...v.services.map(serviceRow))))].filter(Boolean));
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
PAGES['#/settings'] = {draw: () => $('#videos') ? Promise.all([drawUsers(), drawVideos()]) : drawSettings()};
const mark = () => { const a = $('#settings'); location.hash === '#/settings' ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'); };
addEventListener('hashchange', mark); mark();
