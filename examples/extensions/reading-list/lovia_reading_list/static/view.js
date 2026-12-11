// The reading list page: the links the assistant saved with save_for_later.
const { lovia } = window;
const api = '/ext/reading-list/links';

lovia.registerView('reading-list', {
  title: 'Reading list',
  nav: { icon: 'list' },
  async render(el) {
    const draw = async () => {
      const links = await (await lovia.fetch(api)).json();
      if (!links.length) {
        el.textContent = 'Nothing saved yet. Ask the assistant to save a link for later.';
        return;
      }
      const list = document.createElement('ul');
      for (const { url, title } of links) {
        const link = Object.assign(document.createElement('a'), {
          href: url, textContent: title, target: '_blank', rel: 'noopener',
        });
        const remove = Object.assign(document.createElement('button'), { textContent: 'Remove' });
        remove.onclick = async () => {
          await lovia.fetch(`${api}?url=${encodeURIComponent(url)}`, { method: 'DELETE' });
          draw();
        };
        const item = document.createElement('li');
        item.append(link, ' ', remove);
        list.append(item);
      }
      el.replaceChildren(list);
    };
    await draw();
    // A run may have saved one: draw again when it ends.
    return lovia.on('lifecycle', ({ event }) => { if (event === 'run_finished') draw(); });
  },
});
