// Hand-written types for the part of preact.js (Preact 11) the bundled UI
// calls — `h`, `Fragment` and `render`, with no JSX — so checkJs reads the module
// without the package's own typings. TypeScript resolves `../vendor/preact.js`
// to this file.

export type VNode = { readonly type: unknown; readonly props: object };
export type Child = VNode | string | number | boolean | null | undefined | Child[];
export type Props = Record<string, unknown> | null;

export const Fragment: (props: { children?: Child }) => Child;

export function h(type: string | typeof Fragment, props: Props, ...children: Child[]): VNode;
/** A function component; it may use preact-hooks.js. */
export function h<P extends object>(type: (props: P) => Child, props: P, ...children: Child[]): VNode;

export function render(vnode: Child, parent: Element): void;
