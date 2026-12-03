// Hand-written types for htm.js (htm 3), for checkJs: its one default export,
// bound to a hyperscript function (js/ui/preact-html.js binds Preact's `h`). TypeScript
// resolves `../../vendor/htm.js` to this file.

declare function htm<R>(
  this: (type: any, props: Record<string, any> | null, ...children: any[]) => R,
  strings: TemplateStringsArray,
  ...values: unknown[]
): R | R[];

export default htm;
