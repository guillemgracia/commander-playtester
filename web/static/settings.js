'use strict';
// The settings page (#/settings), its list of video games, and showUpload(), which other pages may call.
const VIDEO = {aside: 'Left out', listed: 'Fetching next', waiting: 'Waiting for the AI', working: 'Reading', verified: 'Ready', review: 'Needs your look', skipped: 'Left out', failed: 'Failed'};
let videosDrawn = '';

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
  const vendor = h('select', {id: 'ai-vendor-' + task.id, disabled: !!task.stack}, task !== ai.tasks[0] && h('option', {value: '', selected: task.follows}, 'Same as above'),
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

async function drawSettings() {
  const [c, ai] = await Promise.all([api('/videos/config'), api('/llm')]);
  if (page !== PAGES['#/settings']) return;
  const said = (name, hint) => (c.stack[name] || hint) && h('small', {}, c.stack[name] ? fromStack(c.stack[name]) : hint);
  const input = (name, label, props = {}, hint) => h('label', {class: name === 'github_repo' && 'wide'}, label, h('input', {id: 'set-' + name, name, value: c[name], disabled: !!c.stack[name], ...props}), said(name, hint));
  const words = (name, label, hint) => h('label', {class: 'wide'}, label, h('textarea', {id: 'set-' + name, name, rows: name === 'title_skip' ? 6 : 2, disabled: !!c.stack[name]}, c[name].join(', ')), said(name, hint));
  const check = (name, label, hint) => h('label', {class: 'check wide'}, h('input', {id: 'set-' + name, name, type: 'checkbox', checked: c[name], disabled: !!c.stack[name]}), h('span', {}, label, said(name, hint)));
  const note = h('p', {class: 'small', role: 'status'}), go = h('button', {}, 'Save settings');
  const pickers = Object.fromEntries(ai.tasks.map(t => [t.id, aiPicker(ai, t)]));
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
      const open = Object.values(pickers).filter(p => !p.fixed).length > Object.keys(tasks).length;
      await api('/videos/config', 'PUT', body);
      await api('/llm', 'PUT', {tasks, ...!ai.custom_url_stack && {custom_url: address.value}});
      for (const k in MODEL_LISTS) delete MODEL_LISTS[k];
      await refresh(true);
      await drawSettings();
      const saved = $('#set-note'); if (saved) saved.textContent = open ? 'Saved. The AI model is unchanged: pick the vendor again and choose its model.' : 'Saved';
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
      ...ai.tasks.flatMap(t => pickers[t.id].rows),
      h('p', {class: 'small dim wide'}, 'Pick a long-context model for transcripts: a game is about 30,000 tokens to read and up to as many to write. The deck chat always uses Claude.'),
      h('h4', {}, 'Keys'),
      keyRow(ai, 'claude_token', 'Claude plan token', ['Run "claude setup-token" on a computer with Claude Code. The deck chat uses it too.'], true),
      keyRow(ai, 'anthropic_key', 'Or an Anthropic API key', ['Billed per use. The plan token goes first.'], true),
      ...ai.vendors.filter(v => v.site).map(v => keyRow(ai, v.id + '_key', v.label + ' key', [link(v.site, 'Get a key'), '. Its models are listed once it is set.'], true)),
      h('h4', {}, 'Another service, or a model on your PC'),
      h('label', {class: 'wide'}, 'Address', address, h('small', {}, ai.custom_url_stack ? fromStack(ai.custom_url_stack) : 'Any service with an OpenAI-compatible API, such as Ollama or LM Studio. host.docker.internal is the PC this app runs on.')),
      keyRow(ai, 'custom_key', 'Its key, if it has one', [], true))),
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

// What the app did with each channel, and what comes next.
function channelRow(x, v) {
  const state = x.error ? x.error : !x.videos ? (x.busy || v.daily ? 'Not listed yet' : 'Not started') : !x.listed ? `Listing its videos, ${x.videos.toLocaleString()} so far` : null;
  const got = x.likely - x.to_fetch, current = x.listed && !x.error && !x.to_fetch && x.checked && Date.now() / 1000 - x.checked < 129600;
  return h('li', {}, h('strong', {}, x.name), h('span', {class: 'state ' + (x.error ? 'failed' : current ? 'verified' : 'waiting')}, current ? 'Up to date' : x.listed && x.likely ? Math.floor(100 * got / x.likely) + '%' : ''),
    x.listed && x.likely > 0 && h('div', {class: 'bar wide'}, h('progress', {max: x.likely, value: got, 'aria-label': 'Transcripts fetched from ' + x.name}), h('span', {class: 'small'}, `${got.toLocaleString()} of ${many(x.likely, 'likely game')} fetched`)),
    h('span', {class: x.error ? 'small bad' : 'small dim'}, state || [`${many(x.videos, 'video')}`, `${many(x.games, 'game')} ready`, `${x.to_read.toLocaleString()} for the AI to read`, x.checked && 'looked at ' + when(x.checked)].filter(Boolean).join(' · ')),
    x.videos > 0 && h('span', {class: 'small dim wide'}, [`${x.aside.toLocaleString()} left out by title or length`, `${x.skipped.toLocaleString()} without a game or transcript`, `${x.failed.toLocaleString()} failed`, x.review && `${x.review.toLocaleString()} need your look`].filter(Boolean).join(' · ')),
    x.listed && x.first && h('span', {class: 'small dim wide'}, 'Starts with: ' + x.first),
    x.videos > 0 && h('div', {class: 'row'}, h('button', {class: 'link', onclick: () => showTitles(x.name)}, 'Check the titles')));
}

// What is left at each transcript service that has a key.
function serviceRow(s) {
  const c = s.credits, money = n => c.dollars ? '$' + n.toFixed(2) : n.toLocaleString();
  const left = c ? `${money(c.left)}${c.of ? ' of ' + money(c.of) : ''}${c.dollars ? '' : ' credits'} left${c.renews ? ', renews ' + new Date(c.renews).toLocaleDateString([], {day: 'numeric', month: 'short'}) : ''} (${when(c.at)})` : 'Credits left not known';
  return h('li', {}, h('strong', {}, s.label), h('span', {class: 'state ' + (s.until ? 'failed' : 'verified')}, s.until ? 'Paused' : 'In use'),
    h('span', {class: 'small dim wide'}, s.until ? `${s.why}. Asked again ${when(s.until)}. ${c ? left : ''}` : left));
}

async function showTitles(channel) {
  const path = '/videos/titles?channel=' + encodeURIComponent(channel);
  let rows;
  try { rows = await api(path); } catch (e) { return dialog('', h('h3', {}, e.message), cancel('Close')); }
  const lists = [['Likely games, oldest first', rows.filter(r => r.status !== 'aside')], ['Left out', rows.filter(r => r.status === 'aside')]];
  const box = h('div', {}), PAGE = 100;
  const draw = (at, shown) => {
    const [, list] = lists[at];
    box.replaceChildren(h('div', {class: 'row', role: 'group'}, ...lists.map(([name, l], i) => h('button', {class: 'link', 'aria-pressed': String(i === at), onclick: () => draw(i, PAGE)}, `${name} (${l.length.toLocaleString()})`))),
      h('ul', {class: 'videos titles'}, ...list.slice(0, shown).map(r => {
        const move = ['listed', 'aside'].includes(r.status) && h('button', {class: 'link small', onclick: async () => {
          const wanted = r.status === 'aside';
          move.disabled = true;
          try { await api(`/videos/${r.id}/${wanted ? 'pick' : 'leave'}`, 'POST'); r.status = wanted ? 'listed' : 'aside'; move.textContent = wanted ? 'Leave out' : 'Read it'; } catch (e) { move.textContent = e.message; }
          move.disabled = false;
        }}, r.status === 'aside' ? 'Read it' : 'Leave out');
        return h('li', {}, link(r.url, r.title || r.id), move || h('span', {class: 'state ' + r.status}, VIDEO[r.status]));
      })), list.length > shown && h('button', {class: 'quiet', onclick: () => draw(at, shown + PAGE)}, 'Show more'));
  };
  draw(0, PAGE);
  dialog('', h('h3', {}, 'Videos of ' + channel), h('p', {class: 'small dim'}, 'Chosen by the words in Settings and by length. Videos you move here stay where you put them.'), box, h('div', {class: 'row keep'}, cancel('Close')));
}

async function drawVideos() {
  const v = await api('/videos'), box = $('#videos'), now = JSON.stringify(v);
  if (!box || now === videosDrawn) return;
  videosDrawn = now;
  const go = (x, action) => () => act(async () => { await api(`/videos/${x.id}/${action}`, 'POST'); });
  const row = x => h('li', {}, h('strong', {}, x.title || x.id), h('span', {class: 'state ' + x.status}, x.status === 'working' ? `${v.stage}, ${v.minutes} min` : VIDEO[x.status]),
    h('span', {class: 'small dim'}, [x.channel, x.published, x.note, x.uploaded && 'On GitHub'].filter(Boolean).join(' · ')),
    x.status !== 'working' && h('div', {class: 'row'}, x.url && link(x.url, 'Video'),
      x.status === 'review' && h('button', {class: 'link', onclick: go(x, 'accept')}, 'Use it anyway'),
      !['waiting', 'listed'].includes(x.status) && h('button', {class: 'link', onclick: x.status === 'verified' ? () => ask('Read this game again? The current result is replaced.', 'Read again', () => api(`/videos/${x.id}/retry`, 'POST')) : go(x, 'retry')}, 'Read again'),
      h('button', {class: 'link', onclick: () => ask(`Remove ${x.title || x.id} from this app?`, 'Remove', () => api('/videos/' + x.id, 'DELETE'))}, 'Remove')));
  box.replaceChildren(...[h('h3', {}, 'Video games'),
    h('div', {class: 'row'}, h('button', {class: 'quiet', onclick: showUpload}, 'Add a transcript'),
      v.channels.length > 0 && h('button', {class: 'quiet', disabled: v.searching, onclick: () => act(() => api('/videos/search', 'POST'))}, v.searching ? 'Listing the channels' : v.channels.every(x => x.listed) ? 'Look for new videos' : 'List the channels')),
    v.fetch_blocked && h('p', {class: 'bad'}, 'Transcripts are paused: ' + v.fetch_blocked + `. The app tries again by itself, next ${when(v.fetch_until)}.`),
    v.blocked && h('p', {class: 'bad'}, `Reading is paused: ${v.blocked}. The app tries again ${when(v.until)}.`), v.upload_error && h('p', {class: 'bad'}, 'Upload to GitHub: ' + v.upload_error),
    h('p', {class: 'small dim'}, v.daily ? `The channels are worked through by themselves. As soon as a transcript arrives, the AI reduces it to the game and the judge checks it, up to ${v.limit} games a day. Read today: ${v.read_today}.${v.waiting_for_tomorrow && v.channels.some(x => x.to_read) ? ' The rest goes on tomorrow.' : ''}` : 'The channels are off: turn on "Work through these channels" below to fetch their transcripts.'),
    v.channels.length > 0 && h('ul', {class: 'videos'}, ...v.channels.map(x => channelRow(x, v))),
    v.services.length > 0 && h('ul', {class: 'videos'}, ...v.services.map(serviceRow)),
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
PAGES['#/settings'] = {draw: () => $('#videos') ? Promise.all([drawUsers(), drawVideos()]) : drawSettings()};
const mark = () => { const a = $('#settings'); location.hash === '#/settings' ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'); };
addEventListener('hashchange', mark); mark();
