'use strict';
// The Archidekt section of the settings page: whose decks and collections the app reads.
let usersDrawn = '';

async function drawUsers(fresh) {
  const users = await api('/archidekt/users'), box = $('#users'), now = JSON.stringify([users, status.sync?.running]);
  if (!box) return;
  if (fresh || !$('#userlist')) {
    const name = h('input', {id: 'new-user', autocomplete: 'off', required: true}), err = h('p', {class: 'bad small', role: 'alert'}), go = h('button', {}, 'Add user');
    box.replaceChildren(h('h3', {}, 'Archidekt'), h('p', {class: 'small dim', style: 'margin-bottom:12px'}, 'Decks and collections are read every day. They must be public.'),
      h('ul', {id: 'userlist', class: 'users'}), h('form', {class: 'adduser', onsubmit: async e => {
        e.preventDefault(); go.disabled = true; err.textContent = '';
        try { const u = await api('/archidekt/users', 'POST', {username: name.value}); name.value = ''; await refresh(true); if (!u.me) await pickDecks(u.name); }
        catch (x) { err.textContent = x.message; }
        go.disabled = false;
      }}, h('label', {}, 'Archidekt username or profile link', name), go), err);
    usersDrawn = '';
  }
  if (now === usersDrawn) return;
  usersDrawn = now;
  const path = u => '/archidekt/users/' + encodeURIComponent(u.name);
  const state = u => !u.collection ? 'Collection not used' : u.reading ? `Reading the collection, ${u.reading.done.toLocaleString()} of ${(u.reading.total || 0).toLocaleString()} entries`
    : u.collected ? `Collection: ${u.cards.toLocaleString()} cards, read ${when(u.collected)}` : u.collection_error ? '' : 'Collection waiting to be read';
  $('#userlist').replaceChildren(...users.map(u => h('li', {}, h('div', {}, h('strong', {}, u.name), u.me && h('span', {class: 'tag'}, 'You')),
    h('p', {class: 'small dim'}, [status.sync?.running ? 'Reading decks' : many(u.decks, 'deck'), state(u)].filter(Boolean).join(' · ')),
    u.error && h('p', {class: 'bad small'}, 'Decks: ' + u.error), u.collection_error && !u.reading && h('p', {class: 'bad small'}, 'Collection: ' + u.collection_error),
    h('div', {class: 'row'}, h('label', {class: 'check'}, h('input', {type: 'checkbox', checked: u.collection, onchange: e => act(() => api(path(u), 'PUT', {collection: e.target.checked}))}), 'Use collection'),
      h('button', {type: 'button', class: 'link', onclick: () => pickDecks(u.name)}, 'Choose decks'),
      u.collection && !u.reading && h('button', {type: 'button', class: 'link', onclick: () => act(() => api(path(u) + '/collection', 'POST'))}, 'Read collection now'),
      h('button', {type: 'button', class: 'link', onclick: () => ask(`Remove ${u.name}, with their decks and collection, from this app?`, 'Remove', () => api(path(u), 'DELETE'))}, 'Remove')))));
}

async function pickDecks(name) {
  const path = '/archidekt/users/' + encodeURIComponent(name);
  dialog('', h('h3', {}, 'Decks of ' + name), h('p', {class: 'dim'}, 'Asking Archidekt'), cancel());
  let d;
  try { d = await api(path + '/decks'); } catch (e) { return dialog('', h('h3', {}, e.message), cancel('Close')); }
  if (!$('#dialog').open) return;
  const boxes = d.decks.map(x => h('input', {type: 'checkbox', value: x.id, checked: x.picked}));
  const follow = h('input', {type: 'checkbox', checked: d.follow}), all = on => () => { for (const b of boxes) b.checked = on; };
  const err = h('p', {class: 'bad small', role: 'alert'}), go = h('button', {}, 'Save');
  dialog('', h('h3', {}, 'Decks of ' + name), h('form', {onsubmit: async e => {
    e.preventDefault(); go.disabled = true;
    try { await api(path, 'PUT', {picks: boxes.filter(b => b.checked).map(b => b.value), follow: follow.checked}); close(); await refresh(true); }
    catch (x) { err.textContent = x.message; go.disabled = false; }
  }}, d.decks.length ? h('div', {class: 'row'}, h('button', {type: 'button', class: 'link', onclick: all(true)}, 'Select all'), h('button', {type: 'button', class: 'link', onclick: all(false)}, 'Select none'))
      : h('p', {class: 'dim'}, 'This user has no public Commander decks.'),
    h('ul', {class: 'picks'}, ...d.decks.map((x, i) => h('li', {}, h('label', {class: 'check'}, boxes[i], h('span', {}, x.name, (x.theorycrafted || x.unlisted) && h('small', {class: 'dim'}, x.unlisted ? ' Unlisted' : ' Theorycrafted')))))),
    h('label', {class: 'check'}, follow, 'Add new decks automatically'), err, h('div', {class: 'row keep'}, go, cancel())));
}
