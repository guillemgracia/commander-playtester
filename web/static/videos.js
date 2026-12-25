'use strict';
// The channels on the training data page (#/library): how far each video is, its transcript, pause and stop. Also showUpload(), which other pages may call.
const STEPS = ['Transcript', 'Synthesized', 'Judged'];
let videosDrawn = '';
let servicesOpen = false;
const openLists = new Map();      // the channels whose videos are shown -> how many of them

// How far one video is: the steps it has behind it, the one it is at, and how the judge decided.
function steps(x, v) {
  const at = x.status === 'working' ? (/^(Correcting|Checking)/.test(x.stage) ? 2 : 1) : x.status === 'fetching' ? 0 : -1, done = at >= 0 ? at : x.done;
  const mark = i => x.status === 'failed' && i === done ? ['failed', '✕', 'failed'] : i < done ? ['done', '✓', 'done'] : i === at ? ['at', '●', 'now'] : ['', '○', 'not yet'];
  return h('ol', {class: 'vsteps wide'}, ...STEPS.map((name, i) => { const [cls, sign, said] = mark(i); return h('li', {class: cls}, h('span', {'aria-hidden': 'true'}, sign), i === 0 && x.done > 0 ? h('button', {class: 'link', onclick: () => showTranscript(x)}, name) : name, h('span', {class: 'sr'}, ', ' + said)); }),
    x.passed != null ? h('li', {class: x.passed ? 'pass' : 'nopass'}, x.passed ? 'Pass' : 'No pass') : x.status === 'skipped' ? h('li', {class: 'nopass'}, 'Not used') : null);
}

function videoRow(x, v) {
  const go = action => () => act(() => api(`/videos/${x.id}/${action}`, 'POST')), idle = !['working', 'fetching'].includes(x.status);
  const said = [x.published, x.status === 'working' && x.stage && `${x.stage}, ${x.minutes} min`, x.passed && x.score === 1 && 'simple mistakes', x.note, x.uploaded && 'on GitHub'].filter(Boolean).join(' · ');
  const again = () => x.status === 'verified' ? ask('Read this game again? The current result is replaced.', 'Read again', () => api(`/videos/${x.id}/retry`, 'POST')) : go('retry')();
  return h('li', {class: ['waiting', 'listed'].includes(x.status) && !x.mine ? 'pending' : ''}, x.url ? link(x.url, x.title || x.id) : h('strong', {}, x.title || x.id), ['waiting', 'listed'].includes(x.status) && !x.mine && h('button', {class: 'link small', onclick: go('leave')}, 'Leave out'), steps(x, v), said && h('span', {class: 'small dim wide'}, said),
    idle && (x.mine || !['waiting', 'listed'].includes(x.status)) && h('div', {class: 'row'}, x.status === 'verified' && h('a', {href: '#/match/' + encodeURIComponent('video:' + x.id)}, 'Watch'),
      x.status === 'review' && h('button', {class: 'link', onclick: go('accept')}, 'Use it anyway'),
      x.done > 0 && (x.status === 'failed' || x.passed === 0) && (x.again === 'asked' ? h('span', {class: 'small dim'}, 'Rebuilding comes next') : h('button', {class: 'link', title: 'The AI reads the transcript in parts, then the judge and Forge look for what is missing', onclick: go('again')}, 'Rebuild it')),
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

async function showTranscript(x) {
  let text;
  try { text = (await api(`/videos/${x.id}/transcript`)).text; } catch (e) { return dialog('', h('h3', {}, e.message), cancel('Close')); }
  dialog('', h('h3', {}, x.title || x.id), h('p', {class: 'small dim'}, 'The full transcript, as it was fetched or uploaded. It leaves this PC only to go to the AI that reads it.'),
    h('div', {class: 'transcript', tabindex: 0, 'aria-label': 'Transcript'}, text), h('div', {class: 'row keep'}, cancel('Close')));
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
  const set = state => () => act(() => api('/videos/hold', 'PUT', {state})), off = !v.daily && !v.searching, left = v.channels.reduce((a, x) => a + x.to_fetch, 0), read = v.channels.reduce((a, x) => a + x.to_read, 0);
  const title = v.hold === 'stopped' ? 'Stopped' : v.hold === 'paused' ? 'Paused' : v.fetch_blocked ? 'Waiting for free transcripts' : v.fetching ? 'Fetching transcripts' : v.searching ? 'Listing the channels' : off ? 'Not started' : left ? 'Fetching transcripts' : 'Watching for new videos';
  const fetch = v.hold ? (v.fetching ? `Finishing ${v.fetching}` : 'Nothing is fetched. Everything so far is kept.') : v.fetch_blocked ? `${v.fetch_blocked}. The app tries again by itself, next ${when(v.fetch_until)}.` : v.fetching || (off ? 'Start works through your channels, from their first game to today.' : left ? `${many(left, 'transcript')} to go` : 'All transcripts are here. New videos are looked for every day.');
  // The games in one stage, or why there are none.
  const at = (kind, idle) => { const w = v.work.filter(x => x.kind === kind); return w.length ? h('ul', {class: 'atwork'}, ...w.map(x => h('li', {}, x.title, h('small', {class: 'dim'}, ` ${kind === 'rebuild' ? x.stage + ', ' : ''}${x.minutes} min${x.model ? ', with ' + x.model : ''}`)))) : idle; };
  const waits = (why, until, renews) => why && `Paused: ${why}${renews ? ` until ${when(renews)}, and no fallback answered` : ''}. Tries again ${when(until)}.`, stopped = v.hold === 'stopped' && 'Stopped too';
  const ai = at('read', stopped || waits(v.blocked, v.until, v.renews) || (!read ? 'Nothing to read' : v.waiting_for_tomorrow ? `Goes on tomorrow with ${many(read, 'game')}` : `${many(read, 'game')} to read`));
  const w = v.rebuild_waits, games = w && `${many(w.games, 'game')} ${w.games === 1 ? 'waits' : 'wait'}`;
  const queue = !w ? 'No failed game waits for it' : {later: () => `${games} after a failed try. Next one ${when(w.until)}`, number: () => `${games}. Today's number is reached, so it goes on tomorrow`, off: () => `${games}. Automatic rebuilding is off in Settings`, next: () => `${games}, the next one starts soon`,
    readings: () => `${games}. New transcripts go first while Google's quota is short: the next rebuild starts after ${many(w.readings, 'more reading')}`}[w.why]() + (['number', 'off', 'readings'].includes(w.why) ? '. "Rebuild it" next to a game skips the wait.' : '.');
  const check = at('check', stopped || 'Nothing to check'), again = at('rebuild', stopped || waits(v.again_blocked, v.again_until, v.again_renews) || queue);
  // Google's free quota is counted in requests, so they are shown for each of its days.
  const asked = v.requests.flatMap(d => { const rules = Map.groupBy(d.rows, r => r.rule), sum = (rows, k) => rows.reduce((a, r) => a + r[k], 0);
    return [h('li', {}, h('small', {class: 'dim'}, `Since ${when(d.since)}`)), ...[...rules].map(([rule, rows]) => h('li', {}, `${rule}: `, [...rows.filter(r => r.answered).map(r => `${r.answered} answered by ${r.model}`), sum(rows, 'failed') && `${sum(rows, 'failed')} failed`, sum(rows, 'silent') && `${sum(rows, 'silent')} without an answer`].filter(Boolean).join(', ')))]; });
  return h('div', {class: 'nowbox'}, h('strong', {role: 'status'}, title), h('div', {class: 'row'},
      v.hold || off ? !(off && !v.hold && v.daily_fixed) && h('button', {onclick: set('')}, v.hold === 'paused' ? 'Resume' : 'Start') : h('button', {onclick: set('paused')}, 'Pause'),
      v.hold !== 'stopped' && !(off && !v.hold) && h('button', {class: 'quiet', onclick: set('stopped')}, 'Stop')),
    h('dl', {}, h('dt', {}, 'Transcripts'), h('dd', {}, fetch), h('dt', {}, 'AI reading'), h('dd', {}, ai, h('small', {class: 'dim'}, ` Today: ${v.read_today} of ${v.limit}. `, h('a', {href: '#/prompts'}, 'Prompts'))),
      h('dt', {}, 'Checks'), h('dd', {}, check, h('small', {class: 'dim'}, ' Judge and Forge, without AI')),
      h('dt', {}, 'Rebuilding'), h('dd', {}, again, h('small', {class: 'dim'}, ` Today: ${v.rebuilt_today} of ${v.rebuilds}`)),
      asked.length > 0 && h('dt', {}, 'AI requests'), asked.length > 0 && h('dd', {}, h('ul', {class: 'atwork'}, ...asked), h('small', {class: 'dim'}, "Counted by Google's day. When a model fails inside the gateway and the next one answers, the app only sees the answer, so a quota can be used up sooner than these numbers say."))),
    v.nearly_empty > 0 && h('div', {class: 'row small'}, h('span', {}, `${many(v.nearly_empty, 'game')} came back nearly empty from the AI.`), h('button', {class: 'link', onclick: () => ask(`Read ${many(v.nearly_empty, 'nearly empty game')} again from the start? Choose a better AI model first, or the result may be the same. Their transcripts are here, so none is paid for again.`, 'Read again', () => api('/videos/nearly-empty', 'POST'))}, 'Read again')),
    h('p', {class: 'small dim'}, v.hold === 'paused' ? 'The AI and the judge go on with the transcripts that are here. Stop rests them too.' : v.hold === 'stopped' ? 'It stays stopped, also after an update, until you press Start.' : ''));
}

async function drawVideos() {
  const [v, ...lists] = await Promise.all([api('/videos'), ...[...openLists.keys()].map(async n => [n, await api('/videos/list?channel=' + encodeURIComponent(n))])]);
  const box = $('#videos'), now = JSON.stringify([v, lists]), of = Object.fromEntries(lists);
  if (!box || now === videosDrawn) return;
  videosDrawn = now;
  const resting = v.services.filter(s => s.until).length;
  box.replaceChildren(...[h('h3', {}, 'Channels and transcripts'), v.channels.length > 0 && nowBox(v),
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
      if (location.hash === '#/library') await drawVideos(); else location.hash = '#/library';
    } catch (x) { err.textContent = x.message; go.disabled = false; }
  }}, fileRow, textRow, urlRow, titleRow, listsRow, err, h('div', {class: 'row'}, go, cancel())));
}
