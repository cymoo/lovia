// The UI's text in English whatever this machine's locale. i18n.js reads the
// picked language from localStorage as it loads, before the browser's: import
// this first, before any module that imports i18n.js.
Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: { getItem: (/** @type {string} */ k) => (k === 'lovia-lang' ? 'en' : null), setItem() {} },
});
