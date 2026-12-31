// The statements the homepage's editor picture writes (src/home/sqlSamples.ts).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { createSqlSource, fill, KINDS } from '../src/home/sqlSamples.ts';

// A repeatable random source, so a failure can be reproduced.
const seeded = seed => () => (seed = (seed * 48271) % 2147483647) / 2147483647;
const take = (count, random) => {
	const next = createSqlSource(random);
	return Array.from({ length: count }, next);
};

test('10,000 statements in one session are all different', () => {
	for (const random of [seeded(1), seeded(99), Math.random]) {
		assert.equal(new Set(take(10000, random).map(s => s.sql)).size, 10000);
	}
});

test('uniqueness rests on the sequence number, not on chance', () => {
	// Every random choice the same: the statements still differ.
	assert.equal(new Set(take(2000, () => 0).map(s => s.sql)).size, 2000);
	take(3000, seeded(7)).forEach((sample, i) => {
		const tags = [...sample.sql.matchAll(/_(\d+)/g)].map(m => Number(m[1]));
		assert.ok(tags.length > 0 && tags.every(tag => tag === 1001 + i), sample.sql);
	});
});

test('the statements differ in structure, and a kind never follows itself', () => {
	const samples = take(10000, seeded(3));
	assert.deepEqual(new Set(samples.map(s => s.kind)), new Set(KINDS));
	samples.slice(1).forEach((sample, i) => assert.notEqual(sample.kind, samples[i].kind));
	const shapes = new Set(samples.map(s => s.sql.replace(/'[^']*'/g, '?').replace(/\d+/g, '?')));
	assert.ok(shapes.size > 200, String(shapes.size));
	for (const { sql } of samples) {
		assert.ok(sql.endsWith(';') && sql.split(';').length === 2, sql);
		assert.ok(sql.split('\n').length <= 11, sql);
		assert.equal(sql.split('(').length, sql.split(')').length, sql);
	}
});

test('every statement has a captured review, and its names fill the screens', () => {
	const text = readFileSync(new URL('../src/home/appScreens.ts', import.meta.url), 'utf8');
	const screens = JSON.parse(text.slice(text.indexOf('export const SCREENS = ') + 23, text.lastIndexOf(';')));
	for (const sample of take(3000, seeded(5))) {
		const review = screens.reviews[sample.screen];
		assert.ok(review, sample.screen);
		for (const view of [review.review, review.map, review.dashboard, review.history]) {
			assert.doesNotMatch(fill(screens.html[view], sample.names), /zz[a-z]|999999/);
		}
	}
});
