// Where the consequence map puts objects. Run with `npm test`.
import assert from 'node:assert/strict';
import test from 'node:test';
import { columnsOf, layoutMap, shorten } from '../src/features/consequence/layout.ts';

const node = (id, kind = 'table') => ({ id, kind, label: id });
const edge = (from, to, type) => ({ from, to, type, relation: type, certainty: 'confirmed', evidence: [] });
const map = (ids, edges) => ({ nodes: [node('statement', 'statement'), ...ids.map(id => node(id))], edges });

test('a foreign key puts the referenced table before the changed table and referencing tables after it', () => {
	const columns = columnsOf(map(['parent', 'target', 'child', 'view', 'outer'], [
		edge('statement', 'target', 'change'), edge('target', 'parent', 'foreign_key'),
		edge('child', 'target', 'foreign_key'), edge('target', 'view', 'view'), edge('view', 'outer', 'view'),
	]));
	assert.deepEqual(['parent', 'target', 'child', 'view', 'outer'].map(id => columns.get(id)), [-1, 0, 1, 1, 2]);
});

test('a cycle of foreign keys is placed once and ends', () => {
	const columns = columnsOf(map(['a', 'b'], [edge('statement', 'a', 'change'), edge('a', 'b', 'foreign_key'), edge('b', 'a', 'foreign_key')]));
	assert.deepEqual([columns.get('a'), columns.get('b')], [0, 1]);
});

test('a large group is collapsed, can be opened, and never hides the selected object', () => {
	const ids = Array.from({ length: 12 }, (_, i) => 'c' + String(i).padStart(2, '0'));
	const big = map(['t', ...ids], [edge('statement', 't', 'change'), ...ids.map(id => edge(id, 't', 'foreign_key'))]);
	const closed = layoutMap(big, new Set());
	assert.equal(closed.more[0].hidden, 6);
	assert.ok(layoutMap(big, new Set(), 'c11').placed.has('c11'));
	assert.equal(layoutMap(big, new Set([closed.more[0].key])).placed.size, 13);
});

test('a long name keeps both ends', () => {
	const short = shorten('shop.orders_archive_for_region_north');
	assert.equal(short.length, 22);
	assert.ok(short.startsWith('shop.orders') && short.endsWith('ion_north'));
});
