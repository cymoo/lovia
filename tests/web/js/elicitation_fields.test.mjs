import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  fieldValue,
  schemaFields,
  toLocalInput,
} from '../../../lovia/web/static/js/chat/elicitation-fields.js';

const form = (properties, required = []) => ({ type: 'object', properties, required });
const only = (spec, required = false) => {
  const fields = schemaFields(form({ x: spec }, required ? ['x'] : []));
  return fields && fields[0];
};

test('a form with nothing to fill in is a yes or no', () => {
  assert.deepEqual(schemaFields(null), []);
  assert.deepEqual(schemaFields({ type: 'object', properties: {} }), []);
  assert.deepEqual(schemaFields({ type: 'object' }), []);
});

test('fields keep the schema order, with titles, notes and what is required', () => {
  const fields = schemaFields(
    form(
      {
        version: { type: 'string', title: 'Version', description: 'As detected', default: '1.4.2' },
        path: { type: 'string' },
      },
      ['version'],
    ),
  );
  assert.deepEqual(fields, [
    {
      name: 'version',
      label: 'Version',
      description: 'As detected',
      required: true,
      kind: 'text',
      inputType: 'text',
      min: undefined,
      max: undefined,
      value: '1.4.2',
    },
    {
      name: 'path',
      label: 'path',
      description: '',
      required: false,
      kind: 'text',
      inputType: 'text',
      min: undefined,
      max: undefined,
      value: undefined,
    },
  ]);
});

test('a string takes its format as the input type, and its length limits', () => {
  assert.equal(only({ type: 'string', format: 'email' }).inputType, 'email');
  assert.equal(only({ type: 'string', format: 'uri' }).inputType, 'url');
  assert.equal(only({ type: 'string', format: 'date' }).inputType, 'date');
  assert.equal(only({ type: 'string', format: 'date-time' }).inputType, 'datetime-local');
  assert.equal(only({ type: 'string', format: 'hostname' }).inputType, 'text');
  const bounded = only({ type: 'string', minLength: 2, maxLength: 8 });
  assert.deepEqual([bounded.min, bounded.max], [2, 8]);
});

test('numbers, whole or not, with their range', () => {
  const n = only({ type: 'number', minimum: 0, maximum: 1, default: 0.5 });
  assert.deepEqual(
    [n.kind, n.integer, n.min, n.max, n.value],
    ['number', false, 0, 1, 0.5],
  );
  assert.equal(only({ type: 'integer' }).integer, true);
  assert.equal(only({ type: 'integer', default: 'three' }).value, undefined);
});

test('a boolean is a tick, off unless it defaults to on', () => {
  assert.deepEqual([only({ type: 'boolean' }).kind, only({ type: 'boolean' }).value], ['boolean', false]);
  assert.equal(only({ type: 'boolean', default: true }).value, true);
});

test('one of a list, in each way a schema writes it', () => {
  const plain = only({ type: 'string', enum: ['a', 'b'], default: 'b' });
  assert.equal(plain.kind, 'choice');
  assert.deepEqual(plain.options, [
    { value: 'a', label: 'a' },
    { value: 'b', label: 'b' },
  ]);
  assert.equal(plain.value, 'b');
  const titled = only({
    type: 'string',
    oneOf: [{ const: 's', title: 'Staging' }, { const: 'p' }],
    default: 'gone',
  });
  assert.deepEqual(titled.options, [
    { value: 's', label: 'Staging' },
    { value: 'p', label: 'p' },
  ]);
  assert.equal(titled.value, undefined); // a default it does not list
  const legacy = only({ type: 'string', enum: ['s', 'p'], enumNames: ['Staging'] });
  assert.deepEqual(legacy.options.map((o) => o.label), ['Staging', 'p']);
});

test('several of a list', () => {
  const plain = only({
    type: 'array',
    items: { type: 'string', enum: ['u', 'i', 'e'] },
    default: ['u', 'nope'],
    minItems: 1,
    maxItems: 2,
  });
  assert.deepEqual(
    [plain.kind, plain.value, plain.min, plain.max],
    ['choices', ['u'], 1, 2],
  );
  const titled = only({ type: 'array', items: { anyOf: [{ const: 'u', title: 'Unit' }] } });
  assert.deepEqual(titled.options, [{ value: 'u', label: 'Unit' }]);
  assert.deepEqual(titled.value, []);
});

test('an optional field written as "or null" is the field itself', () => {
  // pydantic's `str | None = None`, with the title beside the anyOf.
  const optional = only({
    anyOf: [{ type: 'string', maxLength: 9 }, { type: 'null' }],
    default: null,
    title: 'Note',
  });
  assert.deepEqual(
    [optional.kind, optional.label, optional.max, optional.value],
    ['text', 'Note', 9, undefined],
  );
  assert.equal(only({ type: ['integer', 'null'] }).kind, 'number');
  const list = only({
    anyOf: [{ type: 'array', items: { type: 'string', enum: ['a'] } }, { type: 'null' }],
  });
  assert.equal(list.kind, 'choices');
});

test('anything else is no form at all, not half of one', () => {
  const ok = { type: 'string' };
  for (const bad of [
    { type: 'object', properties: {} },
    { type: 'array', items: { type: 'string' } },
    { type: 'array', items: { type: 'number', enum: [1] } },
    { type: 'string', enum: [] },
    { type: 'string', enum: [1, 2] },
    { type: 'string', oneOf: [{ title: 'no const' }] },
    { type: 'null' },
    { type: ['string', 'number'] },
    { anyOf: [{ type: 'string' }, { type: 'number' }] },
    {},
    'string',
  ]) {
    assert.equal(schemaFields(form({ ok, bad })), null, JSON.stringify(bad));
  }
  assert.equal(schemaFields({ type: 'array' }), null);
  assert.equal(schemaFields('form'), null);
  assert.equal(schemaFields({ type: 'object', properties: [] }), null);
});

test('what a field sends: empty boxes are left out, numbers are numbers', () => {
  const text = only({ type: 'string' });
  assert.equal(fieldValue(text, 'v1'), 'v1');
  assert.equal(fieldValue(text, ''), undefined);
  const number = only({ type: 'number' });
  assert.equal(fieldValue(number, '1.5'), 1.5);
  assert.equal(fieldValue(number, ''), undefined);
  const tick = only({ type: 'boolean' });
  assert.equal(fieldValue(tick, false), false); // a tick left off is an answer
  assert.equal(fieldValue(tick, true), true);
  const one = only({ type: 'string', enum: ['a'] });
  assert.equal(fieldValue(one, 'a'), 'a');
  assert.equal(fieldValue(one, ''), undefined);
  const many = { type: 'array', items: { type: 'string', enum: ['a', 'b'] } };
  assert.deepEqual(fieldValue(only(many), ['a', 'b']), ['a', 'b']);
  assert.equal(fieldValue(only(many), []), undefined);
  assert.deepEqual(fieldValue(only(many, true), []), []);
});

test('a date-time goes out as a timestamp and comes back as local time', () => {
  const when = only({ type: 'string', format: 'date-time' });
  const local = toLocalInput('2026-12-18T10:30:00Z');
  assert.match(local, /^\d{4}-\d\d-\d\dT\d\d:\d\d$/);
  assert.equal(fieldValue(when, local), '2026-12-18T10:30:00.000Z');
  assert.equal(toLocalInput('soon'), '');
  assert.equal(fieldValue(only({ type: 'string', format: 'date' }), '2026-12-18'), '2026-12-18');
});
