// registry.js — the keyed registries behind window.lovia's register* calls
// (renderers, tool cards, message actions, views, context providers).
//
// A registration stands in for the one under its key until it is disposed.
// Disposing it brings back the one it replaced, whatever order the disposals
// come in: a script that wraps a built-in renderer and later unregisters
// leaves the built-in, not nothing.

/**
 * The one rule every public register* call applies to what it is given: a
 * field it doesn't know is a mistake (a typo such as `snapshop`) and throws;
 * what it keeps is a frozen shallow copy, so the caller can't change it
 * afterwards, nor can whoever reads it back (getRenderer). Accessors are
 * copied as accessors: a `get title()` stays live.
 * @template {object} T
 * @param {string} method The public name, for the error: `registerView`.
 * @param {T} value
 * @param {ReadonlySet<string>} fields The fields `value` may have.
 * @returns {Readonly<T>}
 */
export function frozenCopy(method, value, fields) {
  // Only own fields are copied, so a class instance would lose its methods.
  const proto = value ? Object.getPrototypeOf(value) : Object.prototype;
  if (proto !== Object.prototype && proto !== null) {
    throw new TypeError(`lovia.${method}: expected a plain object, not a class instance`);
  }
  for (const key of Object.keys(value)) {
    if (!fields.has(key)) {
      throw new TypeError(`lovia.${method}: unknown field ${JSON.stringify(key)}`);
    }
  }
  const copy = Object.defineProperties({}, Object.getOwnPropertyDescriptors(value));
  return Object.freeze(/** @type {T} */ (copy));
}

/** @template T */
export class Registry {
  /** @type {Map<string, { value: T }[]>} */
  #stacks = new Map();

  /**
   * Register `value` under `key`, in front of whatever is there.
   * @param {string} key
   * @param {T} value
   * @param {() => void} [changed] Called when disposing this registration
   *   changes the current value under `key` (it was the current one).
   * @returns {() => void} Disposes of it; a second call does nothing.
   */
  add(key, value, changed = () => {}) {
    const entry = { value };
    let stack = this.#stacks.get(key);
    if (!stack) this.#stacks.set(key, (stack = []));
    stack.push(entry);
    return () => {
      const i = stack.indexOf(entry);
      if (i < 0) return;
      stack.splice(i, 1);
      if (!stack.length && this.#stacks.get(key) === stack) this.#stacks.delete(key);
      if (i === stack.length) changed();
    };
  }

  /**
   * @param {string} key
   * @returns {T | undefined} The current value under `key`.
   */
  get(key) {
    return this.#stacks.get(key)?.at(-1)?.value;
  }

  /** @param {string} key */
  has(key) {
    return this.#stacks.has(key);
  }

  get size() {
    return this.#stacks.size;
  }

  /**
   * Each key's current value, keys in the order they were first registered.
   * @returns {Generator<[string, T]>}
   */
  *entries() {
    for (const [key, stack] of this.#stacks) yield [key, /** @type {T} */ (stack.at(-1)?.value)];
  }
}
