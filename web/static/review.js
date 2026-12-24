'use strict';
// The person's own review next to a match: a score, and notes about a step or the whole match. Uses the helpers of app.js.
const Review = (() => {
  const SCORE = ['Good match', 'Simple mistake', 'Invalid match'];
  const KIND = {bad: 'Bad play', missed: 'Missed play', illegal: 'Illegal play', good: 'Good play', other: 'Something else'};

  /** `root` is the finished match view, `at` gives the current step and `seek` jumps to one. */
  function mount(m, root, at, seek) {
    const path = `/matches/${encodeURIComponent(m.id)}/review`, seats = m.replay.seats, frames = m.replay.frames, steps = root.querySelectorAll('.steps button');
    let view = null, editing = null, step = null, dirty = false;
    const open = h('button', {class: 'ropen', 'aria-expanded': 'false', onclick: () => toggle()}, 'My review');
    const score = h('div', {class: 'rscore', role: 'group', 'aria-label': 'Your score'}), list = h('ul', {class: 'rlist'}), note = h('p', {class: 'bad small', role: 'alert'});
    const kind = h('select', {id: 'rv-kind'}, ...Object.entries(KIND).map(([v, t]) => h('option', {value: v}, t)));
    const who = h('select', {id: 'rv-who', onchange: () => { dirty = true; }}, h('option', {value: ''}, 'Nobody in particular'), ...seats.map((n, i) => h('option', {value: i}, n)));
    const text = h('textarea', {id: 'rv-text', rows: 3, maxlength: 5000, placeholder: 'What happened, and why it matters'});
    const better = h('textarea', {id: 'rv-better', rows: 2, maxlength: 5000, placeholder: 'What the player should have done'});
    const whole = h('input', {id: 'rv-whole', type: 'checkbox', onchange: () => about()}), moment = h('p', {class: 'rmoment'}), save = h('button', {}, 'Save note');
    const stop = h('button', {type: 'button', class: 'quiet', onclick: () => fresh()}, 'Cancel');
    const back = h('button', {type: 'button', class: 'quiet', onclick: () => seek(at() - 1)}, 'Step back'), next = h('button', {type: 'button', class: 'quiet', onclick: () => seek(at() + 1)}, 'Step forward');
    const form = h('form', {onsubmit: async e => {
      e.preventDefault(); save.disabled = true;
      const body = {kind: kind.value, text: text.value, better: better.value, seat: who.value === '' ? null : +who.value, step: whole.checked ? null : step};
      if (await send(editing ? `/notes/${editing}` : '/notes', editing ? 'PUT' : 'POST', body)) fresh();
      save.disabled = false;
    }}, h('h4', {}, 'Write a note'), moment, h('div', {class: 'row'}, back, next), h('label', {class: 'check'}, whole, 'About the whole match'),
      h('label', {}, 'What it was', kind), h('label', {}, 'Who', who), h('label', {}, 'What went wrong, or right', text), h('label', {}, 'What would have been better (optional)', better), note, h('div', {class: 'row'}, save, stop));
    const panel = h('section', {class: 'review', 'aria-label': 'My review'}, h('div', {class: 'rhead'}, h('h3', {}, 'My review'), h('button', {class: 'quiet', onclick: () => toggle()}, 'Close')),
      score, form, list);
    root.querySelector('header').append(open);
    root.querySelector('aside').append(panel);

    const judge = () => root.querySelector('.jopen');
    function toggle(on = !root.classList.contains('reviewing')) {
      if (on && judge()?.getAttribute('aria-expanded') === 'true') judge().click();
      root.classList.toggle('reviewing', on);
      open.setAttribute('aria-expanded', String(on));
      if (on) { seek(at()); about(); if (!view) send(''); }
    }
    root.addEventListener('click', e => { if (e.target.closest?.('.jopen') && e.isTrusted) toggle(false); });

    async function send(to, method, body) {
      note.textContent = '';
      try { view = await api(path + to, method, body); draw(); return true; } catch (e) { note.textContent = e.message; return false; }
    }
    /** The form is about the step on the table, until something is written: then it stays with that step. */
    function about() {
      const typed = editing || text.value.trim() || better.value.trim();
      if (!typed || step === null) step = at();
      const f = frames[step];
      if (!typed && !dirty) who.value = whole.checked ? '' : f.seat ?? f.active ?? '';
      moment.replaceChildren(whole.checked ? 'About the whole match' : h('button', {type: 'button', class: 'link', onclick: () => seek(step)}, f.turn ? `Turn ${f.turn}: ${f.text}` : f.text));
      back.disabled = at() === 0; next.disabled = at() === frames.length - 1;
    }
    function fresh() {
      editing = null; dirty = false; text.value = better.value = ''; whole.checked = false; note.textContent = ''; save.textContent = 'Save note';
      about(); draw();
    }
    function edit(n) {
      editing = n.id; step = n.step ?? at(); kind.value = n.kind; who.value = n.seat ?? ''; text.value = n.text; better.value = n.better; whole.checked = n.step === null;
      save.textContent = 'Save changes';
      if (n.step !== null) seek(n.step);
      about(); draw(); text.focus();
    }
    function draw() {
      const v = view || {notes: [], score: null};
      open.textContent = 'My review' + (v.score !== null ? `: ${v.score}` : v.notes.length ? ` (${v.notes.length})` : '');
      score.replaceChildren(...SCORE.map((t, i) => h('button', {type: 'button', 'aria-pressed': String(v.score === i), onclick: () => send('', 'PUT', {score: v.score === i ? null : i})}, h('b', {}, i), t)));
      stop.hidden = !editing;
      steps.forEach(b => b.classList.remove('noted'));
      v.notes.forEach(n => n.step !== null && steps[n.step]?.classList.add('noted'));
      list.replaceChildren(...v.notes.map(n => h('li', {}, h('span', {class: 'small dim'}, [KIND[n.kind], seats[n.seat]].filter(Boolean).join(', ')),
        n.step === null ? h('strong', {}, 'The whole match') : h('button', {class: 'link', onclick: () => seek(n.step)}, n.turn ? `Turn ${n.turn}: ${n.about}` : n.about),
        n.text && h('p', {}, n.text), n.better && h('p', {}, h('b', {}, 'Better: '), n.better),
        h('div', {class: 'row small'}, h('button', {class: 'link', onclick: () => edit(n)}, 'Edit'),
          h('button', {class: 'link', onclick: () => ask('Delete this note?', 'Delete', async () => { if (editing === n.id) fresh(); view = await api(`${path}/notes/${n.id}`, 'DELETE'); draw(); })}, 'Delete')))));
    }
    const now = root.querySelector('.now');
    new MutationObserver(() => { if (root.classList.contains('reviewing')) about(); }).observe(now, {childList: true});
    draw();
    send('');
  }
  return {mount};
})();
