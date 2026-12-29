// The animated background (styles/ambient.css): what it may animate, and that text stays
// readable on the strongest tint each colour can reach.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const read = name => readFileSync(new URL('../src/styles/' + name, import.meta.url), 'utf8');
const ambient = read('ambient.css');
const tokens = read('tokens.css');

test('the background animates opacity only, and stops for reduced motion and pause', () => {
	const frames = ambient.match(/@keyframes wash \{([\s\S]*?)\n\}/)[1];
	assert.deepEqual([...frames.matchAll(/([a-z-]+):/g)].map(m => m[1]), ['opacity', 'opacity']);
	const moving = ambient.match(/@media \(prefers-reduced-motion: no-preference\) \{[\s\S]*?\n\}/)[0];
	assert.equal(ambient.split('animation').length, moving.split('animation').length, 'no animation outside the query');
	assert.match(moving, /\.ambient-paused \.glow \{ animation-play-state: paused; \}/);
});

test('no surface blurs what is behind it, which would be redone on every frame', () => {
	for (const file of ['ambient.css', 'shell.css', 'consequence.css', 'diagnostics.css']) {
		assert.doesNotMatch(read(file), /backdrop-filter/, file);
	}
});

const hex = value => [1, 3, 5].map(i => parseInt(value.slice(i, i + 2), 16));
const luminance = rgb => rgb.map(v => v / 255).map(v => (v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4))
	.reduce((sum, v, i) => sum + v * [.2126, .7152, .0722][i], 0);
const contrast = (a, b) => {
	const [high, low] = [luminance(a), luminance(b)].sort((x, y) => y - x);
	return (high + .05) / (low + .05);
};
const over = (base, [r, g, b, a]) => base.map((v, i) => [r, g, b][i] * a + v * (1 - a));

for (const theme of ['dark', 'light']) {
	test(`${theme}: page text keeps 4.5:1 on the strongest tint of each colour`, () => {
		const block = tokens.match(new RegExp(`:root\\[data-theme="${theme}"\\] \\{([\\s\\S]*?)\\n\\}`))[1];
		const token = name => block.match(new RegExp(`--${name}: ([^;]+);`))[1];
		for (const glow of ['glow-a', 'glow-b', 'glow-c']) {
			const wash = token(glow).match(/[\d.]+/g).map(Number);
			// The flat 40% tint under one corner's radial gradient (.ambient .glow).
			const peak = over(over(hex(token('bg')), [...wash.slice(0, 3), wash[3] * .4]), wash);
			for (const text of ['text', 'text-2', 'text-3', 'accent-text']) {
				const ratio = contrast(hex(token(text)), peak);
				assert.ok(ratio >= 4.5, `${text} on ${glow}: ${ratio.toFixed(2)}`);
			}
		}
	});
}
