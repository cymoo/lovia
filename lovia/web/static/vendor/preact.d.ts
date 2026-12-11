// Hand-written types for the part of preact.js (Preact 11) the page calls or
// hands to extensions as `lovia.preact` (js/core/lovia.js) — so checkJs
// reads the module without the package's own typings. TypeScript resolves
// `../../vendor/preact.js` to this file.

export type VNode = { readonly type: unknown; readonly props: object };
export type Child = VNode | string | number | boolean | null | undefined | Child[];
export type Context<T> = { readonly Provider: unknown; readonly Consumer: unknown; readonly __value?: T };

/** An element (`type` a tag name) or a component (`type` a function). */
export function h(type: unknown, props: Record<string, unknown> | null, ...children: unknown[]): VNode;

export function render(vnode: Child, parent: Element): void;

/** `vnode` drawn into `container`, wherever it sits in the tree. */
export function createPortal(vnode: Child, container: Element): VNode;

export const Fragment: unknown;
export function createContext<T>(defaultValue: T): Context<T>;
export function createRef<T = unknown>(): { current: T | null };
