// Copying: to the clipboard, and the Copy button on rendered code blocks.
import { t } from '../core/i18n.js';
import { icon } from './icons.js';

/**
 * Copy text to the clipboard, falling back to a hidden textarea + execCommand
 * where the async Clipboard API is unavailable or blocked.
 * @param {string} text
 * @returns {Promise<boolean>} True once copied.
 */
export async function copyToClipboard(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    document.body.removeChild(ta);
    return true;
  }
}

/**
 * Give each rendered code block its language label and a Copy button — the
 * chat's answers and the Files panel's Markdown preview alike (the `.lv-body`
 * styles reserve the room for them). Mermaid sources are diagrams, not code.
 * Decorates markup it did not draw, so it stays plain DOM.
 * @param {ParentNode} container
 */
export function addCodeBlockControls(container) {
  container.querySelectorAll('pre').forEach((pre) => {
    if (pre.querySelector('code.language-mermaid')) return;
    if (pre.querySelector('.lv-btn-copy-code')) return; // already added
    const lang = /(?:^|\s)language-(\S+)/.exec(pre.querySelector('code')?.className || '')?.[1];
    // highlight.js marks a block it couldn't place `language-undefined`.
    if (lang && lang !== 'undefined') {
      const label = document.createElement('span');
      label.className = 'lv-code-lang';
      label.textContent = lang;
      pre.appendChild(label);
    }
    const btn = document.createElement('button');
    btn.className = 'lv-btn-copy-code';
    btn.type = 'button';
    btn.title = t('chat.copyCode');
    btn.innerHTML = `${icon('copy', { size: 12 })} ${t('chat.copyCode')}`;
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      void copyCodeBlock(btn);
    });
    pre.appendChild(btn);
  });
}

/**
 * Copy the code of the block `btn` sits in, and flash "Copied" on it. Takes
 * the button, not a closure, so a cloned block (the Files reader) can call it.
 * @param {Element} btn
 */
export async function copyCodeBlock(btn) {
  const pre = btn.closest('pre');
  if (!pre) return;
  let text = pre.querySelector('code')?.textContent;
  if (!text) {
    // A bare <pre>: strip the UI chrome (copy button, language label) rather
    // than pattern-match its label — which broke in non-English UIs.
    const clone = /** @type {Element} */ (pre.cloneNode(true));
    clone.querySelectorAll('.lv-btn-copy-code, .lv-code-lang').forEach((n) => n.remove());
    text = clone.textContent || '';
  }
  if (!(await copyToClipboard(text.trimEnd()))) return;
  btn.innerHTML = `${icon('check', { size: 12 })} ${t('chat.copied')}`;
  btn.classList.add('lv-copied');
  setTimeout(() => {
    btn.innerHTML = `${icon('copy', { size: 12 })} ${t('chat.copyCode')}`;
    btn.classList.remove('lv-copied');
  }, 2000);
}
