// Hand-written types for the part of preact-hooks.js (Preact 11's hooks) the
// page calls or hands to extensions as `lovia.preact`, for checkJs.
// TypeScript resolves `../../vendor/preact-hooks.js` to this file.

import type { Context } from './preact.js';

export type StateUpdater<S> = (value: S | ((prev: S) => S)) => void;
export type Ref<T> = { current: T };
type EffectCallback = () => void | (() => void);

export function useState<S>(initial: S | (() => S)): [S, StateUpdater<S>];
export function useReducer<S, A>(reducer: (state: S, action: A) => S, initial: S): [S, (action: A) => void];
export function useRef<T>(initial: T): Ref<T>;
export function useEffect(effect: EffectCallback, deps?: readonly unknown[]): void;
export function useLayoutEffect(effect: EffectCallback, deps?: readonly unknown[]): void;
export function useMemo<T>(factory: () => T, deps: readonly unknown[]): T;
export function useCallback<F extends (...args: never[]) => unknown>(fn: F, deps: readonly unknown[]): F;
export function useContext<T>(context: Context<T>): T;
export function useId(): string;
