// A reply's Markdown link to `#ask` — `[How do I add auth?](#ask)` — is a
// question the model offers the user: a click sends its text as their next
// message. `#ask!` is the same, marked as the recommended one: a reply's first
// is drawn a step up (styles.css), told apart here. Only inside an assistant's turn; anywhere else it is inert.

/**
 * Send an ask link's text when one inside `root` is clicked (or Enter'd).
 * @param {Element} root
 * @param {(text: string) => void} send
 */
export function bindAskLinks(root, send) {
  root.addEventListener('click', (e) => {
    const a =
      e.target instanceof Element ? e.target.closest('a[href="#ask"], a[href="#ask!"]') : null;
    if (!a) return;
    // Never a jump to `#ask`: the URL keeps its hash.
    e.preventDefault();
    const text = a.textContent?.trim();
    if (text && a.closest('.lv-turn.lv-assistant')) send(text);
  });
}

/**
 * Mark the first `#ask!` among a reply's texts: the one drawn as recommended.
 * Asked of the texts alone, after each is drawn: the steps between them hold
 * most of a long reply, and a `:has()` saying this in styles.css was asked
 * again of all of it on every change.
 * @param {Element | null} bubble
 */
export function markRecommended(bubble) {
  let first = true;
  for (const body of bubble?.children ?? []) {
    if (!body.classList.contains('lv-body')) continue;
    for (const a of body.querySelectorAll('a[href="#ask!"]')) {
      a.classList.toggle('lv-ask-first', first);
      first = false;
    }
  }
}
