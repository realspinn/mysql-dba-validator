// The seasonal rules, with a clock, window, document and storage supplied by the test.
import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { createSeason, msToNextDay, seasonFor, snowHint } from '../src/shared/season.ts';

const at = (year, month, day, hour = 12, minute = 0) => new Date(year, month - 1, day, hour, minute);
const HOUR = 3600_000;

test('snow from 20 December to 1 January of any year, the greeting on 1 January only', () => {
	const cases = [
		[at(2026, 12, 19), false, null], [at(2026, 12, 20), true, null], [at(2026, 12, 26), true, null],
		[at(2026, 12, 31), true, null], [at(2027, 1, 1), true, 2027], [at(2027, 1, 2), false, null],
		[at(2027, 11, 20), false, null], [at(2027, 12, 19, 23, 59), false, null], [at(2041, 12, 20), true, null],
		[at(2041, 1, 1), true, 2041], [at(2026, 12, 20, 0, 0), true, null], [at(2026, 12, 31, 23, 59), true, null],
	];
	for (const [date, snow, newYear] of cases) assert.deepEqual(seasonFor(date), { snow, newYear }, date.toString());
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

function element() {
	const classes = new Set();
	return {
		children: [], attributes: {}, className: '', parent: null,
		style: { setProperty() { } },
		classList: { toggle: (name, force) => { force ? classes.add(name) : classes.delete(name); }, contains: name => classes.has(name) },
		setAttribute(name, value) { this.attributes[name] = value; },
		append(child) { child.parent = this; this.children.push(child); },
		remove() { this.parent.children.splice(this.parent.children.indexOf(this), 1); this.parent = null; },
	};
}

beforeEach(() => {
	stored = new Map();
	broken = false;
	timers = new Map();
	motion = Object.assign(new Target(), { matches: false });
	narrow = false;
	let ids = 0;
	win = Object.assign(new Target(), {
		matchMedia: query => query.includes('reduced-motion') ? motion : { matches: narrow },
		setTimeout: (fn, ms) => { timers.set(++ids, { fn, ms }); return ids; },
		clearTimeout: id => timers.delete(id),
	});
	doc = Object.assign(new Target(), { hidden: false, body: element(), createElement: element });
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
	assert.deepEqual([...timers.values()].map(t => t.ms), [HOUR + 50]);
});

test('it starts and stops at midnight while the page stays open', () => {
	const { seen } = start(at(2026, 12, 19, 23, 59));
	clock = at(2026, 12, 20, 0, 0);
	tick();
	assert.equal(seen.state.on, true);
	assert.equal(layers().length, 1);
	assert.equal(layers()[0].children.length, 36);
	assert.equal(layers()[0].attributes['aria-hidden'], 'true');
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

test('fewer flakes on a narrow screen', () => {
	narrow = true;
	start(at(2026, 12, 25));
	assert.equal(layers()[0].children.length, 18);
});

test('off is saved, survives a restart and next year, and can be turned on again', () => {
	const first = start(at(2026, 12, 25));
	first.season.toggle();
	assert.equal(first.seen.state.on, false);
	assert.equal(first.seen.state.control, true, 'the button stays while the snow is off');
	assert.equal(layers().length, 0);
	assert.equal(stored.get('mdv-snow'), 'off');
	first.season.destroy();
	const later = start(at(2027, 12, 25));
	assert.equal(later.seen.state.on, false);
	later.season.toggle();
	assert.equal(later.seen.state.on, true);
	assert.equal(layers().length, 1);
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

test('a hidden tab pauses the flakes', () => {
	start(at(2026, 12, 25));
	doc.hidden = true;
	doc.fire('visibilitychange');
	assert.equal(layers()[0].classList.contains('snow-paused'), true);
	doc.hidden = false;
	doc.fire('visibilitychange');
	assert.equal(layers()[0].classList.contains('snow-paused'), false);
});

test('destroy leaves no timer, listener or layer behind', () => {
	const { season } = start(at(2026, 12, 25));
	season.destroy();
	assert.equal(timers.size, 0);
	assert.equal(win.listeners + doc.listeners + motion.listeners, 0);
	assert.equal(layers().length, 0);
});
