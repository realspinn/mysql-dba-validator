// Stored preferences, the error history and the connection form's checks.
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { clearHistory, MAX_ENTRIES, readHistory, recordError } from '../src/shared/errorHistory.ts';
import { clearPreferences, DEFAULT_PREFERENCES, parsePreferences, readPreferences, savePreferences } from '../src/shared/preferences.ts';
import { checkForm, destinationChanged, emptyForm, formOf } from '../src/features/settings/connectionForm.ts';

const store = new Map();
globalThis.localStorage = {
	getItem: key => store.get(key) ?? null,
	setItem: (key, value) => { store.set(key, String(value)); },
	removeItem: key => { store.delete(key); },
};
beforeEach(() => store.clear());

test('preferences survive a reload and reset to the defaults', () => {
	savePreferences({ ...DEFAULT_PREFERENCES, startView: 'review', checkUpdates: false });
	assert.equal(readPreferences().startView, 'review');
	assert.equal(readPreferences().checkUpdates, false);
	store.set('mdv-theme', 'dark');
	clearPreferences();
	assert.deepEqual(readPreferences(), DEFAULT_PREFERENCES);
	assert.equal(store.get('mdv-theme'), 'dark'); // only its own key
});

test('unknown names and wrong kinds in storage are ignored', () => {
	for (const text of [null, 'nonsense', '5', 'null']) assert.deepEqual(parsePreferences(text), DEFAULT_PREFERENCES);
	const parsed = parsePreferences(JSON.stringify({ startView: 'locks', confirmClear: 'yes', riskThreshold: 90 }));
	assert.deepEqual(parsed, DEFAULT_PREFERENCES);
});

test('the error history holds codes only, newest first, and a limited number', () => {
	recordError('connector', 409, 'saved_login_unavailable');
	recordError('application', null, null);
	recordError('connector', 500, "Access denied for 'analyst'@'10.0.0.1'");
	assert.deepEqual(readHistory().map(e => e.code), ['unclassified', 'no_response', 'saved_login_unavailable']);
	assert.ok(!store.get('mdv-error-history').includes('analyst'));
	for (let i = 0; i < MAX_ENTRIES + 5; i++) recordError('application', 400, 'x');
	assert.equal(readHistory().length, MAX_ENTRIES);
	clearHistory();
	assert.deepEqual(readHistory(), []);
});

test('fields added to the stored history by hand never come back out', () => {
	store.set('mdv-error-history', JSON.stringify([
		{ at: '2026-12-29T10:00:00Z', area: 'connector', status: 500, code: 'auth_failed', password: 'secret' },
		{ at: 'yesterday', area: 'connector', status: 500, code: 'auth_failed' },
	]));
	assert.deepEqual(readHistory(), [{ at: '2026-12-29T10:00:00Z', area: 'connector', status: 500, code: 'auth_failed' }]);
});

const saved = {
	target_id: 'ui-1', display_name: 'Reporting', host: 'db.example.test', port: 3306, trust: 'system',
	environment: 'Test', username: 'analyst', database: '', connect_timeout: 3, saved_login: 'none',
};

test('a form is refused until it is complete', () => {
	assert.deepEqual(Object.keys(checkForm(emptyForm(), null)).sort(), ['host', 'name']);
	const form = { ...formOf(saved), host: 'db:3306', port: '70000', timeout: '2', trust: 'bundle', remember: true };
	assert.deepEqual(Object.keys(checkForm(form, null)).sort(), ['caFile', 'host', 'password', 'port', 'timeout']);
	assert.deepEqual(checkForm(formOf(saved), saved), {});
});

test('a new username or destination needs the password again', () => {
	const kept = { ...saved, saved_login: 'saved' };
	const form = { ...formOf(kept), remember: true };
	assert.deepEqual(checkForm(form, kept), {});
	for (const change of [{ username: 'other' }, { port: '3307' }])
		assert.deepEqual(Object.keys(checkForm({ ...form, ...change }, kept)), ['password']);
});

test('only host, port or trust make a new destination', () => {
	const form = formOf(saved);
	assert.equal(destinationChanged({ ...form, name: 'Other', database: 'x', host: 'DB.example.test' }, saved), false);
	for (const change of [{ port: '3307' }, { host: 'other.example.test' }, { trust: 'bundle' }])
		assert.equal(destinationChanged({ ...form, ...change }, saved), true);
});
