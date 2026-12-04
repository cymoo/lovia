// Hand-written types for the part of preact-hooks.js (Preact 11's hooks) the
// bundled UI calls, for checkJs. TypeScript resolves `../../vendor/preact-hooks.js`
// to this file.

export type StateUpdater<S> = (value: S | ((prev: S) => S)) => void;
export type Ref<T> = { current: T };
type EffectCallback = () => void | (() => void);

export function useState<S>(initial: S | (() => S)): [S, StateUpdater<S>];
export function useRef<T>(initial: T): Ref<T>;
export function useLayoutEffect(effect: EffectCallback, deps?: readonly unknown[]): void;
export function useMemo<T>(factory: () => T, deps: readonly unknown[]): T;
