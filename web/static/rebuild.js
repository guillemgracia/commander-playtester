'use strict';
// A video game that Forge played again from its list of plays: what did not go as the list says and what was guessed. Uses the helpers of app.js.
const Rebuild = (() => {
  /** `frames` are the steps of the replay, `seek` jumps to one, `swap` shows the other version: the list of plays, or the rebuilt game. */
  function mount(m, root, frames, seek, swap) {
    const b = m.rebuild, head = root.querySelector('header');
    if (b.told) { head.append(h('button', {class: 'aopen', onclick: () => swap(false)}, 'Rebuilt game')); return; }
    const button = h('button', {class: 'aopen', 'aria-expanded': 'false', onclick: () => toggle()}, 'Rebuilt');
    const g = b.guesses, c = b.corrections;
    const item = n => {
      const step = frames.findIndex(f => f.play >= n.play);
      return h('li', {class: n.failed ? 's2' : ''}, h('button', {class: 'jstep', disabled: step < 0, onclick: () => seek(step)}, n.failed && h('span', {}, 'Could not be played'), h('strong', {}, n.text),
        h('small', {}, `Turn ${n.turn}. Show it on the table`)), h('p', {}, n.notes.join(' ')));
    };
    const counts = [['Cards put in a hand so they could be played', g.cards_placed], ['Lands added because a spell needed them', g.lands], ['Lands the video did not name', g.unnamed_lands], ['Targets the video did not name', g.targets],
      ['Turns nobody mentioned', g.turns_added], ['Spells cast without paying mana', g.without_mana], ['Life totals set to what the video says', c.life], ['Cards moved to where the video says', c.cards]].filter(([, n]) => n);
    const panel = h('section', {class: 'aipanel', 'aria-label': 'How the game was rebuilt'}, h('div', {class: 'jhead'}, h('h3', {}, 'Rebuilt by Forge'), h('button', {class: 'quiet', onclick: () => toggle()}, 'Close')),
      h('p', {}, `Forge's rules played this game again from the ${many(b.plays, 'play')} read in the video, and filled in the triggers, the stack, combat and mana. ${b.fits} went as the video says.`),
      b.timed_out && h('p', {class: 'bad small'}, 'It ran out of time, so the end is missing.'),
      h('p', {class: 'dim small'}, 'Hands and libraries are guesses: the video never shows them in full.', b.unlisted.length > 0 && ` No decklist was found for ${b.unlisted.join(', ')}, so those decks hold only the cards that were seen, and basic lands.`),
      h('button', {class: 'quiet', onclick: () => swap(true)}, 'Show only the plays from the video'),
      counts.length > 0 && h('h4', {}, 'Filled in or corrected'), counts.length > 0 && h('dl', {class: 'jchecks'}, ...counts.flatMap(([t, n]) => [h('dt', {}, t), h('dd', {}, String(n))])),
      b.remarks.length > 0 && h('h4', {}, 'Where the two games differ'), ...b.remarks.map(t => h('p', {class: 'small'}, t)),
      b.notes.length > 0 && h('h4', {}, 'Plays that needed help'), b.notes.length > 0 && h('ul', {class: 'jlist'}, ...b.notes.map(item)));
    head.append(button);
    root.querySelector('aside').append(panel);

    function toggle(on = !root.classList.contains('playing')) {
      if (on) root.querySelectorAll('.jopen[aria-expanded=true],.ropen[aria-expanded=true]').forEach(x => x.click());
      root.classList.toggle('playing', on);
      button.setAttribute('aria-expanded', String(on));
    }
    root.addEventListener('click', e => { if (e.target.closest?.('.jopen,.ropen') && e.isTrusted) toggle(false); });
  }
  return {mount};
})();
