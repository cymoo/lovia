// A reply's Markdown link to `#ask` — `[How do I add auth?](#ask)` — is a
// question the model offers the user: a click sends its text as their next
// message. `#ask!` is the same, marked as the recommended one (styles.css
// draws it filled). Only inside an assistant's turn; anywhere else it is inert.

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
