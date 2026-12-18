// What an MCP server's form asks for, as the fields the card draws: the flat
// schema MCP allows (strings, numbers, booleans, one or several of a list),
// and nothing else. No DOM here, so it is testable in node (tests/web/js).

/**
 * @typedef {{ value: string, label: string }} Choice
 * @typedef {object} Field
 * @property {string} name The property's name: the key its value is sent under.
 * @property {string} label
 * @property {string} description
 * @property {boolean} required
 * @property {'text' | 'number' | 'boolean' | 'choice' | 'choices'} kind
 * @property {string} [inputType] `text`: the input's type (email, url, date, …).
 * @property {boolean} [integer] `number`: whole numbers only.
 * @property {number} [min] Least value, length or number of picks.
 * @property {number} [max]
 * @property {Choice[]} [options] `choice` and `choices`.
 * @property {string | number | boolean | string[]} [value] What it starts with.
 */

const INPUT_TYPES = { email: 'email', uri: 'url', date: 'date', 'date-time': 'datetime-local' };

const isObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);
const numberOr = (v) => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);

/**
 * The choices a schema lists: `enum` (with the older `enumNames` beside it),
 * or `oneOf` / `anyOf` of `{const, title}`. Null when it lists none.
 * @returns {Choice[] | null}
 */
function choicesOf(spec) {
  if (Array.isArray(spec.enum)) {
    if (!spec.enum.length || spec.enum.some((v) => typeof v !== 'string')) return null;
    const names = Array.isArray(spec.enumNames) ? spec.enumNames : [];
    return spec.enum.map((value, i) => ({
      value,
      label: typeof names[i] === 'string' ? names[i] : value,
    }));
  }
  const titled = spec.oneOf ?? spec.anyOf;
  if (!Array.isArray(titled) || !titled.length) return null;
  if (titled.some((o) => !isObject(o) || typeof o.const !== 'string')) return null;
  return titled.map((o) => ({
    value: o.const,
    label: typeof o.title === 'string' ? o.title : o.const,
  }));
}

/**
 * `spec` without its "or null": an optional field as pydantic and others
 * write it (`anyOf: [{…}, {type: 'null'}]`, `type: ['string', 'null']`) is
 * the field itself, which the form may leave empty anyway.
 */
function withoutNull(spec) {
  if (Array.isArray(spec.type)) {
    const types = spec.type.filter((t) => t !== 'null');
    return types.length === 1 ? { ...spec, type: types[0] } : spec;
  }
  const { anyOf, ...rest } = spec;
  if (!Array.isArray(anyOf) || anyOf.length !== 2) return spec;
  const real = anyOf.filter((o) => !(isObject(o) && o.type === 'null'));
  return real.length === 1 && isObject(real[0]) && !('const' in real[0])
    ? { ...rest, ...real[0] }
    : spec;
}

/** @returns {Partial<Field> | null} Null: not a kind the form can hold. */
function kindOf(spec) {
  const type = spec.type;
  if (type === 'boolean') {
    return { kind: 'boolean', value: spec.default === true };
  }
  if (type === 'number' || type === 'integer') {
    return {
      kind: 'number',
      integer: type === 'integer',
      min: numberOr(spec.minimum),
      max: numberOr(spec.maximum),
      value: numberOr(spec.default),
    };
  }
  if (type === 'array') {
    const options = isObject(spec.items) ? choicesOf(spec.items) : null;
    if (!options) return null;
    const known = new Set(options.map((o) => o.value));
    return {
      kind: 'choices',
      options,
      min: numberOr(spec.minItems),
      max: numberOr(spec.maxItems),
      value: Array.isArray(spec.default) ? spec.default.filter((v) => known.has(v)) : [],
    };
  }
  if (type !== 'string' && type !== undefined) return null;
  const options = choicesOf(spec);
  if (options) {
    const picked = options.some((o) => o.value === spec.default) ? spec.default : undefined;
    return { kind: 'choice', options, value: picked };
  }
  // A list it names but the form cannot read is not a free-text box.
  if (type !== 'string' || 'enum' in spec || 'oneOf' in spec || 'anyOf' in spec) return null;
  return {
    kind: 'text',
    inputType: INPUT_TYPES[spec.format] ?? 'text',
    min: numberOr(spec.minLength),
    max: numberOr(spec.maxLength),
    value: typeof spec.default === 'string' ? spec.default : undefined,
  };
}

/**
 * The fields of a form's schema, in its order; `[]` when it asks only for a
 * yes or no. Null when the schema holds anything the form cannot draw: half
 * a form would send the server an answer its user never saw whole.
 * @param {any} schema The request's `requestedSchema`.
 * @returns {Field[] | null}
 */
export function schemaFields(schema) {
  if (schema == null) return [];
  if (!isObject(schema) || (schema.type !== undefined && schema.type !== 'object')) return null;
  const properties = schema.properties ?? {};
  if (!isObject(properties)) return null;
  const required = new Set(Array.isArray(schema.required) ? schema.required : []);
  const fields = [];
  for (const [name, written] of Object.entries(properties)) {
    if (!isObject(written)) return null;
    const spec = withoutNull(written);
    const kind = kindOf(spec);
    if (!kind) return null;
    fields.push(
      /** @type {Field} */ ({
        name,
        label: typeof spec.title === 'string' && spec.title.trim() ? spec.title : name,
        description: typeof spec.description === 'string' ? spec.description : '',
        required: required.has(name),
        ...kind,
      }),
    );
  }
  return fields;
}

/**
 * A `date-time` value as its input shows it (local time, to the minute), and
 * back as the timestamp a server reads. Empty when it is no date.
 * @param {string} iso
 */
export function toLocalInput(iso) {
  const at = new Date(iso);
  if (Number.isNaN(at.getTime())) return '';
  const pad = (n) => String(n).padStart(2, '0');
  return (
    `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())}` +
    `T${pad(at.getHours())}:${pad(at.getMinutes())}`
  );
}

/**
 * What a field sends for what its control holds, or `undefined` to leave it
 * out: an optional box left empty is not an empty string.
 * @param {Field} field
 * @param {string | boolean | string[]} raw The control's value: its text, its
 *   tick, or the values picked.
 * @returns {string | number | boolean | string[] | undefined}
 */
export function fieldValue(field, raw) {
  if (field.kind === 'boolean') return raw === true;
  if (field.kind === 'choices') {
    const picked = Array.isArray(raw) ? raw : [];
    return picked.length || field.required ? picked : undefined;
  }
  const text = typeof raw === 'string' ? raw : '';
  if (text === '') return undefined;
  if (field.kind === 'number') {
    const n = Number(text);
    return Number.isFinite(n) ? n : undefined;
  }
  if (field.inputType === 'datetime-local') {
    const at = new Date(text);
    return Number.isNaN(at.getTime()) ? text : at.toISOString();
  }
  return text;
}
