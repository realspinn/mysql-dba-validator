// The seasonal touch, shared by the workspace and the homepage: falling snow on 25
// December and 1 January, and a New Year greeting on 1 January, by the viewer's own
// calendar. It stores two words (snow off, and the year whose greeting was dismissed),
// makes no requests and runs no animation loop: the flakes are CSS animations.
import { readStored, writeStored } from './storage.ts';

const SNOW_KEY = 'mdv-snow';
const GREETING_KEY = 'mdv-newyear-dismissed';

// Local getters only: toISOString() would give the UTC date, which is the wrong day for
// part of every day away from Greenwich.
export function seasonFor(date: Date): { snow: boolean; newYear: number | null } {
	const month = date.getMonth();
	const day = date.getDate();
	const newYear = month === 0 && day === 1;
	return { snow: newYear || (month === 11 && day === 25), newYear: newYear ? date.getFullYear() : null };
}

// Built from calendar parts, so a 23 or 25 hour day (summer time) still ends at midnight.
export const msToNextDay = (now: Date) =>
	new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1).getTime() - now.getTime();

export interface SeasonState {
	control: boolean;   // in season: the snowfall button is offered
	on: boolean;        // snow is falling (or would be, in a visible tab)
	reduced: boolean;   // the system asks for reduced motion, which always wins
	greeting: boolean;  // show "Happy New Year"
}

export interface Season {
	toggle: () => void;
	dismissGreeting: () => void;
	destroy: () => void;
}

export function createSeason(onChange: (state: SeasonState) => void, now: () => Date = () => new Date()): Season {
	const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
	// Set only when storage refuses a write, so both buttons still work on this page.
	let unsavedSnow: string | null = null;
	let unsavedYear: string | null = null;
	let layer: HTMLElement | null = null;
	let timer = 0;

	const enabled = () => (unsavedSnow ?? readStored(SNOW_KEY)) !== 'off';
	const save = (key: string, value: string) => {
		writeStored(key, value);
		return readStored(key) === value ? null : value;
	};

	const update = () => {
		const date = now();
		const season = seasonFor(date);
		const reduced = motion.matches;
		const on = season.snow && !reduced && enabled();
		if (on && !layer) {
			layer = snowLayer(window.matchMedia('(max-width: 700px)').matches ? 18 : 36);
			document.body.append(layer);
		} else if (!on && layer) {
			layer.remove();
			layer = null;
		}
		layer?.classList.toggle('snow-paused', document.hidden);
		onChange({
			control: season.snow, on, reduced,
			greeting: season.newYear !== null && (unsavedYear ?? readStored(GREETING_KEY)) !== String(season.newYear),
		});
		window.clearTimeout(timer);
		timer = window.setTimeout(update, msToNextDay(date) + 50);
	};

	// Timers run late after sleep or in a background tab, so the date is also read again
	// whenever the page is looked at.
	document.addEventListener('visibilitychange', update);
	window.addEventListener('focus', update);
	window.addEventListener('pageshow', update);
	motion.addEventListener('change', update);
	update();

	return {
		toggle() {
			if (motion.matches) return;  // the saved choice is left as it was
			unsavedSnow = save(SNOW_KEY, enabled() ? 'off' : 'on');
			update();
		},
		dismissGreeting() {
			const year = seasonFor(now()).newYear;
			if (year !== null) unsavedYear = save(GREETING_KEY, String(year));
			update();
		},
		destroy() {
			window.clearTimeout(timer);
			document.removeEventListener('visibilitychange', update);
			window.removeEventListener('focus', update);
			window.removeEventListener('pageshow', update);
			motion.removeEventListener('change', update);
			layer?.remove();
			layer = null;
		},
	};
}

// What the snowfall button says on hover; its name stays "Snowfall".
export const snowHint = (state: SeasonState) => state.reduced
	? 'Snowfall is off because your system asks for reduced motion'
	: state.on ? 'Turn snowfall off' : 'Turn snowfall on';

// Decorative only: hidden from assistive technology, behind the page's content and
// ignored by the pointer (snow.css).
function snowLayer(count: number): HTMLElement {
	const layer = document.createElement('div');
	layer.className = 'snow';
	layer.setAttribute('aria-hidden', 'true');
	const between = (low: number, high: number) => low + Math.random() * (high - low);
	for (let i = 0; i < count; i++) {
		const flake = document.createElement('i');
		const seconds = between(11, 22);
		const set = (name: string, value: string) => flake.style.setProperty(name, value);
		// One flake to each slice of the width, so they never bunch on one side.
		set('--x', ((i + Math.random()) / count * 100).toFixed(2) + '%');
		set('--size', between(2, 5).toFixed(1) + 'px');
		set('--alpha', between(.35, .8).toFixed(2));
		set('--drift', between(-45, 45).toFixed(0) + 'px');
		set('--time', seconds.toFixed(1) + 's');
		// A negative delay starts each flake part of the way down.
		set('--delay', (-between(0, seconds)).toFixed(1) + 's');
		layer.append(flake);
	}
	return layer;
}
