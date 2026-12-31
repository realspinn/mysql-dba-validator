// The homepage draws the application from captured screens (src/home/appScreens.ts).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { screensSource } from '../scripts/screens-source.mjs';

test('the captured screens belong to the application as it is now', () => {
	const captured = readFileSync(new URL('../src/home/appScreens.ts', import.meta.url), 'utf8')
		.match(/^export const SOURCE = '(\w+)';/m)?.[1];
	assert.equal(captured, screensSource(),
		'The application changed since the homepage captured its screens. In web/, run: npm run capture (then commit).');
});
