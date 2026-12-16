// How the page words the public demo's 429 and 503 answers (src/api/http.ts, messages.ts).
import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.window = { location: { origin: 'https://demo.example.com' } };
const { responseMessage } = await import('../src/api/http.ts');
const { RESPONSE_ERROR_MESSAGES } = await import('../src/api/messages.ts');

const say = (data) => responseMessage(data, RESPONSE_ERROR_MESSAGES, 'fallback');

test('a rate-limited answer says how long to wait', () => {
	assert.match(say({ error: 'rate_limited', retry_after_seconds: 4 }), /try again in about 4 seconds\./);
	assert.match(say({ error: 'rate_limited', retry_after_seconds: 1 }), /about 1 second\./);
});

test('a missing or odd wait is not shown', () => {
	for (const wait of [undefined, 0, -3, 1.5, 99999, '5', null]) {
		const text = say({ error: 'rate_limited', retry_after_seconds: wait });
		assert.doesNotMatch(text, /try again in/, String(wait));
		assert.match(text, /Please wait/);
	}
});

test('the busy answer keeps its fixed wording and shows no wait', () => {
	const text = say({ error: 'server_busy', retry_after_seconds: 4 });
	assert.match(text, /demo is busy/);
	assert.doesNotMatch(text, /about 4/);
});

test('the wait is shown for rate limiting only', () => {
	assert.equal(say({ error: 'request_too_large', retry_after_seconds: 4 }), RESPONSE_ERROR_MESSAGES.request_too_large);
});

test('an unknown answer falls back', () => {
	assert.equal(say({ error: 'nope' }), 'fallback');
});
