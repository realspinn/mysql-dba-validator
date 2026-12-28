// The seasonal rules, with a clock, window, document and storage supplied by the test.
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { createSeason, msToNextDay, seasonFor, snowHint } from '../src/shared/season.ts';
import { createSnowfall } from '../src/shared/snowfall.ts';

const at = (year, month, day, hour = 12, minute = 0) => new Date(year, month - 1, day, hour, minute);
const HOUR = 3600_000;

test('snow from 20 December to 1 January of any year, the greeting on 1 January only', () => {
	const cases = [
		[at(2026, 12, 19), false, null], [at(2026, 12, 20), true, null], [at(2026, 12, 26), true, null],
		[at(2026, 12, 31), true, null], [at(2027, 1, 1), true, 2027], [at(2027, 1, 2), false, null],
		[at(2027, 11, 20), false, null], [at(2027, 12, 19, 23, 59), false, null], [at(2041, 12, 20), true, null],
		[at(2041, 1, 1), true, 2041], [at(2026, 12, 20, 0, 0), true, null], [at(2026, 12, 31, 23, 59), true, null],
	];
	for (const [date, snow, newYear] of cases) {
		const season = seasonFor(date);
		assert.deepEqual([season.snow, season.newYear], [snow, newYear], date.toString());
	}
});

test('the boundaries to the second, and 1 January belongs to the season before it', () => {
	const second = (year, month, day, h, m, s) => new Date(year, month - 1, day, h, m, s);
	assert.equal(seasonFor(second(2026, 12, 19, 23, 59, 59)).cycle, null);
	assert.equal(seasonFor(second(2026, 12, 20, 0, 0, 0)).cycle, 2026);
	assert.equal(seasonFor(second(2026, 12, 31, 23, 59, 59)).cycle, 2026);
	assert.equal(seasonFor(second(2027, 1, 1, 23, 59, 59)).cycle, 2026);
	assert.equal(seasonFor(second(2027, 1, 2, 0, 0, 0)).cycle, null);
	assert.equal(seasonFor(second(2027, 12, 20, 0, 0, 0)).cycle, 2027);
});

test('the date is the viewer\'s own, whatever their time zone and whatever UTC says', () => {
	const before = process.env.TZ;
	try {
		for (const zone of ['UTC', 'Pacific/Kiritimati', 'Pacific/Pago_Pago', 'Africa/Lagos', 'America/New_York', 'Asia/Kolkata']) {
			process.env.TZ = zone;
			assert.equal(seasonFor(at(2026, 12, 20, 0, 5)).snow, true, zone);
			assert.equal(seasonFor(at(2027, 1, 1, 23, 55)).snow, true, zone);
			assert.equal(seasonFor(at(2026, 12, 19, 23, 55)).snow, false, zone);
			assert.equal(seasonFor(at(2027, 1, 2, 0, 5)).snow, false, zone);
		}
		// 19 December in UTC is already the 20th in Kiritimati, and still the 19th in Pago Pago.
		const instant = new Date(Date.UTC(2026, 11, 19, 12));
		process.env.TZ = 'Pacific/Kiritimati';
		assert.equal(seasonFor(instant).snow, true);
		process.env.TZ = 'Pacific/Pago_Pago';
		assert.equal(seasonFor(instant).snow, false);
		// A 23 hour day still ends at local midnight.
		process.env.TZ = 'America/New_York';
		assert.equal(msToNextDay(at(2027, 3, 14, 0, 0)), 23 * HOUR);
		assert.equal(msToNextDay(at(2027, 11, 7, 0, 0)), 25 * HOUR);
	} finally {
		if (before === undefined) delete process.env.TZ; else process.env.TZ = before;
	}
});

// ---- the controller

let clock, stored, broken, timers, win, doc, motion, narrow;

class Target extends EventTarget {
	listeners = 0;
	addEventListener(type, fn) { this.listeners++; super.addEventListener(type, fn); }
	removeEventListener(type, fn) { this.listeners--; super.removeEventListener(type, fn); }
	fire(type) { this.dispatchEvent(new Event(type)); }
}

const context = () => ({ setTransform() { }, clearRect() { }, drawImage() { this.drawn++; }, fillRect() { }, drawn: 0,
	createRadialGradient: () => ({ addColorStop() { } }) });

function element(tag = 'div') {
	return {
		tag, children: [], attributes: {}, className: '', parent: null,
		setAttribute(name, value) { this.attributes[name] = value; },
		getAttribute(name) { return this.attributes[name] ?? null; },
		getContext() { return this.context ??= context(); },
		append(child) { child.parent = this; this.children.push(child); },
		remove() { this.parent?.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; },
	};
}

let frames, observers;

beforeEach(() => {
	stored = new Map();
	broken = false;
	timers = new Map();
	motion = Object.assign(new Target(), { matches: false });
	narrow = false;
	let ids = 0;
	frames = new Map();
	observers = 0;
	globalThis.MutationObserver = class { observe() { observers++; } disconnect() { observers--; } };
	win = Object.assign(new Target(), {
		innerWidth: 1440, innerHeight: 900, devicePixelRatio: 1,
		requestAnimationFrame: fn => { frames.set(++ids, fn); return ids; },
		cancelAnimationFrame: id => frames.delete(id),
		matchMedia: query => query.includes('reduced-motion') ? motion : { matches: narrow },
		setTimeout: (fn, ms) => { timers.set(++ids, { fn, ms }); return ids; },
		clearTimeout: id => timers.delete(id),
	});
	doc = Object.assign(new Target(), { hidden: false, body: element(), documentElement: element(), createElement: element });
	globalThis.window = win;
	globalThis.document = doc;
	globalThis.localStorage = {
		getItem: key => { if (broken) throw new Error('blocked'); return stored.get(key) ?? null; },
		setItem: (key, value) => { if (broken) throw new Error('blocked'); stored.set(key, value); },
	};
});

function start(date) {
	clock = date;
	const seen = {};
	const season = createSeason(state => { seen.state = state; }, () => clock);
	return { season, seen };
}
const layers = () => doc.body.children.filter(child => child.className === 'snow');
const tick = () => { assert.equal(timers.size, 1, 'exactly one timer'); [...timers.values()][0].fn(); };

test('out of season there is no layer, button or greeting, only the wait for midnight', () => {
	const { seen } = start(at(2026, 12, 19, 23, 0));
	assert.deepEqual(seen.state, { control: false, on: false, reduced: false, greeting: false });
	assert.equal(layers().length, 0);
	assert.equal(frames.size, 0);
	assert.deepEqual([...timers.values()].map(t => t.ms), [HOUR + 50]);
});

test('it starts and stops at midnight while the page stays open', () => {
	const { seen } = start(at(2026, 12, 19, 23, 59));
	clock = at(2026, 12, 20, 0, 0);
	tick();
	assert.equal(seen.state.on, true);
	assert.equal(layers().length, 1);
	assert.equal(layers()[0].tag, 'canvas');
	assert.equal(layers()[0].attributes['aria-hidden'], 'true');
	assert.equal(frames.size, 1, 'one loop for all the flakes');
	clock = at(2027, 1, 2, 0, 0);
	tick();
	assert.equal(seen.state.control, false);
	assert.equal(layers().length, 0);
});

test('a late timer is covered by looking at the page again', () => {
	for (const [target, type] of [[doc, 'visibilitychange'], [win, 'focus'], [win, 'pageshow']]) {
		const { season } = start(at(2026, 12, 19));
		clock = at(2026, 12, 20);
		target.fire(type);
		assert.equal(layers().length, 1, type);
		season.destroy();
	}
});

// One animation frame, as the browser would run it.
const animate = time => { const [[id, fn]] = [...frames]; frames.delete(id); fn(time); };
const drawnIn = (canvas, time) => { const before = canvas.context.drawn; animate(time); return canvas.context.drawn - before; };

test('the number of flakes follows the size of the window', () => {
	start(at(2026, 12, 25));
	assert.equal(drawnIn(layers()[0], 40), 100);
	win.innerWidth = 390;
	win.innerHeight = 844;
	win.fire('resize');
	assert.equal(drawnIn(layers()[0], 80), 25);
});

test('off holds for that season, across a restart, and not into the next one', () => {
	const first = start(at(2026, 12, 25));
	first.season.toggle();
	assert.equal(first.seen.state.on, false);
	assert.equal(first.seen.state.control, true, 'the button stays while the snow is off');
	assert.equal(layers().length, 0);
	assert.equal(stored.get('mdv-snow'), 'off:2026');
	first.season.destroy();
	const reloaded = start(at(2027, 1, 1));
	assert.equal(reloaded.seen.state.on, false, '1 January is still the same season');
	reloaded.season.destroy();
	const next = start(at(2027, 12, 20, 0, 0));
	assert.equal(next.seen.state.on, true, 'the next season starts by itself');
	next.season.toggle();
	next.season.toggle();
	assert.equal(next.seen.state.on, true);
	assert.equal(stored.get('mdv-snow'), 'on:2027');
});

test('the value saved by the first release counts for the 2026 season only', () => {
	stored.set('mdv-snow', 'off');
	assert.equal(start(at(2026, 12, 28)).seen.state.on, false);
	assert.equal(start(at(2027, 12, 28)).seen.state.on, true);
});

test('a page left open from one season into the next starts snowing again', () => {
	broken = true;
	const { season, seen } = start(at(2026, 12, 31));
	season.toggle();
	assert.equal(seen.state.on, false);
	clock = at(2027, 12, 20, 0, 0);
	tick();
	assert.equal(seen.state.on, true);
});

test('blocked storage: snow by default, and both buttons still work for this page', () => {
	broken = true;
	const { season, seen } = start(at(2027, 1, 1));
	assert.equal(seen.state.on, true);
	season.toggle();
	assert.equal(seen.state.on, false);
	season.toggle();
	assert.equal(seen.state.on, true);
	season.dismissGreeting();
	assert.equal(seen.state.greeting, false);
});

test('storage that reads but refuses writes does not leave the button stuck', () => {
	stored.set('mdv-snow', 'on');
	localStorage.setItem = () => { throw new Error('full'); };
	const { season, seen } = start(at(2026, 12, 25));
	season.toggle();
	assert.equal(seen.state.on, false);
});

test('reduced motion wins, also when it changes, and leaves the saved choice alone', () => {
	const { season, seen } = start(at(2027, 1, 1));
	assert.equal(layers().length, 1);
	motion.matches = true;
	motion.fire('change');
	assert.deepEqual(seen.state, { control: true, on: false, reduced: true, greeting: true });
	assert.equal(layers().length, 0);
	assert.equal(frames.size, 0);
	season.toggle();
	assert.equal(layers().length, 0);
	assert.equal(stored.size, 0);
	assert.match(snowHint(seen.state), /reduced motion/);
	motion.matches = false;
	motion.fire('change');
	assert.equal(layers().length, 1);
});

test('the greeting does not depend on the snow and is dismissed for that year only', () => {
	const { season, seen } = start(at(2027, 1, 1));
	season.toggle();
	assert.equal(seen.state.greeting, true);
	season.dismissGreeting();
	assert.equal(seen.state.greeting, false);
	assert.equal(stored.get('mdv-newyear-dismissed'), '2027');
	season.destroy();
	assert.equal(start(at(2027, 1, 1, 18)).seen.state.greeting, false);
	assert.equal(start(at(2028, 1, 1)).seen.state.greeting, true);
});

test('a hidden tab runs no frames, and coming back starts one loop again', () => {
	start(at(2026, 12, 25));
	doc.hidden = true;
	doc.fire('visibilitychange');
	assert.equal(frames.size, 0);
	doc.hidden = false;
	doc.fire('visibilitychange');
	win.fire('focus');
	assert.equal(frames.size, 1);
});

test('the snow moves by the time passed and never jumps after a stall', () => {
	const snow = createSnowfall(() => .5);
	const canvas = layers()[0];
	const seen = [];
	canvas.context.drawImage = (_, x, y) => seen.push(y);
	const yAfter = time => { seen.length = 0; animate(time); return seen[0]; };
	const start_ = yAfter(1000);
	assert.equal(yAfter(1016), undefined, 'a frame that comes too soon draws nothing');
	const shortStep = yAfter(1033) - start_;
	const longStall = yAfter(61016) - start_ - shortStep;
	assert.ok(shortStep > 0 && shortStep < 3, String(shortStep));
	assert.ok(longStall < 5, String(longStall));
	snow.destroy();
});

test('destroy leaves no timer, frame, listener, observer or canvas behind', () => {
	const { season } = start(at(2026, 12, 25));
	season.destroy();
	assert.equal(timers.size, 0);
	assert.equal(frames.size, 0);
	assert.equal(observers, 0);
	assert.equal(win.listeners + doc.listeners + motion.listeners, 0);
	assert.equal(layers().length, 0);
});
