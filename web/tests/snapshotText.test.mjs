import assert from 'node:assert/strict';
import test from 'node:test';
import { exactDuration, formatDuration, formatSeconds, LOCKS, PERFORMANCE } from '../src/features/diagnostics/snapshotText.ts';

test('duration formatting keeps short units and the not-recorded state', () => {
	assert.equal(formatDuration(null), 'Not recorded');
	assert.equal(formatDuration(undefined), 'Not recorded');
	assert.equal(formatDuration(999), '999 ms');
	assert.equal(formatDuration(1000), '1 s');
	assert.equal(formatSeconds(59), '59 s');
	assert.equal(formatSeconds(60), '1 min 0 s');
	assert.equal(formatSeconds('unknown'), 'Unknown');
});

test('long millisecond durations use hours and days with singular/plural labels', () => {
	assert.equal(formatDuration(3_600_000), '1 hour');
	assert.equal(formatDuration(5_400_000), '1 hour 30 minutes');
	assert.equal(formatDuration(7_200_000), '2 hours');
	assert.equal(formatDuration(86_400_000), '1 day');
	assert.equal(formatDuration(90_000_000), '1 day 1 hour');
});

test('lock wait durations use hours and days while preserving the existing short format', () => {
	assert.equal(formatSeconds(3_600), '1 hour');
	assert.equal(formatSeconds(7_200), '2 hours');
	assert.equal(formatSeconds(5_400), '1 hour 30 minutes');
	assert.equal(formatSeconds(86_400), '1 day');
	assert.equal(formatSeconds(90_000), '1 day 1 hour');
});

test('the exact detail formatter keeps millisecond precision', () => {
	assert.ok(exactDuration(5_400_000).endsWith('.000 ms'));
	assert.equal(exactDuration(null), 'Not recorded');
});

test('snapshot headings and live announcements use singular wording for one item', () => {
	assert.equal(PERFORMANCE.loaded(1), 'Snapshot loaded: 1 statement family.');
	assert.equal(PERFORMANCE.loaded(2), 'Snapshot loaded: 2 statement families.');
	assert.equal(LOCKS.loaded(1), 'Snapshot loaded: 1 lock wait.');
	assert.equal(LOCKS.loaded(2), 'Snapshot loaded: 2 lock waits.');
});
