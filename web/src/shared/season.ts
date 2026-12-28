// The seasonal touch, shared by the workspace and the homepage: falling snow from 20
// December to 1 January, and a New Year greeting on 1 January, by the viewer's own
// calendar. It stores two words (the snowfall choice for one season, and the year whose
// greeting was dismissed) and makes no requests. shared/snowfall.ts draws the snow.
import { createSnowfall, type Snowfall } from './snowfall.ts';
import { readStored, writeStored } from './storage.ts';

const SNOW_KEY = 'mdv-snow';
const GREETING_KEY = 'mdv-newyear-dismissed';

// Local getters only: toISOString() would give the UTC date, which is the wrong day for
// part of every day away from Greenwich. A season is named after the December it starts
// in, so 1 January belongs to the season of the year before.
export function seasonFor(date: Date): { snow: boolean; cycle: number | null; newYear: number | null } {
	const month = date.getMonth();
	const day = date.getDate();
	const year = date.getFullYear();
	const newYear = month === 0 && day === 1;
	const cycle = month === 11 && day >= 20 ? year : newYear ? year - 1 : null;
	return { snow: cycle !== null, cycle, newYear: newYear ? year : null };
}

// A choice holds for the season it was made in; the next one starts with the snow on.
// A bare "off" was written by the first release with snow, during the 2026 season.
const chosenOff = (stored: string | null, cycle: number) => stored === 'off:' + cycle || (stored === 'off' && cycle === 2026);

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

export function createSeason(onChange: (state: SeasonState) => void, now: () => Date = () => new Date(),
	snowfall: () => Snowfall = createSnowfall): Season {
	const motion = window.matchMedia('(prefers-reduced-motion: reduce)');
	// Set only when storage refuses a write, so both buttons still work on this page.
	let unsavedSnow: string | null = null;
	let unsavedYear: string | null = null;
	let layer: Snowfall | null = null;
	let timer = 0;

	const enabled = (cycle: number) => !chosenOff(unsavedSnow ?? readStored(SNOW_KEY), cycle);
	const save = (key: string, value: string) => {
		writeStored(key, value);
		return readStored(key) === value ? null : value;
	};

	const update = () => {
		const date = now();
		const season = seasonFor(date);
		const reduced = motion.matches;
		const on = season.cycle !== null && !reduced && enabled(season.cycle);
		if (on && !layer) layer = snowfall();
		else if (!on && layer) {
			layer.destroy();
			layer = null;
		}
		layer?.setPaused(document.hidden);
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
			const { cycle } = seasonFor(now());
			if (cycle !== null) unsavedSnow = save(SNOW_KEY, (enabled(cycle) ? 'off:' : 'on:') + cycle);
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
			layer?.destroy();
			layer = null;
		},
	};
}

// What the snowfall button says on hover; its name stays "Snowfall".
export const snowHint = (state: SeasonState) => state.reduced
	? 'Snowfall is off because your system asks for reduced motion'
	: state.on ? 'Turn snowfall off' : 'Turn snowfall on';
