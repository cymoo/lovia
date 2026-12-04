// Hand-written types for the part of preact.js (Preact 11) the bundled UI
// calls — `h` (through js/ui/preact-html.js's templates), `render` and
// `createPortal` — so checkJs
// reads the module without the package's own typings. TypeScript resolves
// `../../vendor/preact.js` to this file.

export type VNode = { readonly type: unknown; readonly props: object };
export type Child = VNode | string | number | boolean | null | undefined | Child[];

/** An element (`type` a tag name) or a component (`type` a function). */
export function h(type: unknown, props: Record<string, unknown> | null, ...children: unknown[]): VNode;

export function render(vnode: Child, parent: Element): void;

/** `vnode` drawn into `container`, wherever it sits in the tree. */
export function createPortal(vnode: Child, container: Element): VNode;
