// The first picture: the application itself, used by nobody. A made-up statement is typed
// into its SQL review, the review it really gives that kind of statement appears, its
// other screens are opened, and the next statement starts. A local animation only: it
// makes no requests and nothing is executed. Without script or under reduced motion the
// page's own capture of the application stays instead.
import { SCREENS } from './appScreens';
import type { Motion } from './motion.ts';
import { createReplica, screen } from './replica';
import { createSqlSource, fill, type Sample } from './sqlSamples.ts';

// The application's own SQL colouring (shared/sqlHighlight.tsx), for these statements.
const TOKEN = /('[^']*'?)|\b(\d+)\b|\b([A-Za-z_]\w*)\b/g;
const KEYWORDS = new Set(('add all alter and as asc between by case check column create database date datetime delete desc ' +
	'distinct else end exists explain false for from group having if ignore in index inner insert int interval into is join ' +
	'key left like limit lock not null on or order outer partition select set table then timestamp tinyint true union unique ' +
	'update use values varchar when where with').split(' '));

function colour(sql: string): DocumentFragment {
	const out = document.createDocumentFragment();
	let end = 0;
	for (const match of sql.matchAll(TOKEN)) {
		const [whole, string, number, word] = match;
		const kind = string ? 'sql-string' : number ? 'sql-number' : KEYWORDS.has(word!.toLowerCase()) ? 'sql-keyword' : '';
		if (!kind) continue;
		out.append(sql.slice(end, match.index));
		const span = document.createElement('span');
		span.className = kind;
		span.textContent = whole;
		out.append(span);
		end = match.index + whole.length;
	}
	out.append(sql.slice(end));
	return out;
}

const LOADING = '<div class="panel result-loading"><div class="progress"><span></span></div>'
	+ '<p class="loading-label">Reviewing your SQL…</p><div class="skeleton wide"></div><div class="skeleton"></div><div class="skeleton short"></div></div>';

export function startEditor(host: HTMLElement, motion: Motion): void {
	// Reduced motion: the capture in the page is the better picture.
	if (!document.documentElement.hasAttribute('data-live')) return;
	const root = createReplica(host);
	const one = <T extends HTMLElement = HTMLElement>(selector: string) => root.querySelector<T>(selector)!;
	const main = one('.main');
	const stage = one('.stage');
	const pointer = one('.pointer');
	const caret = document.createElement('i');
	caret.className = 'caret';

	const nav = (label: string) => [...root.querySelectorAll<HTMLElement>('.nav-item')].find(item => item.textContent === label)!;
	const show = (html: string, label: string) => {
		main.innerHTML = html;
		main.scrollTop = 0;
		root.querySelectorAll('.nav-item').forEach(item => item.removeAttribute('aria-current'));
		nav(label).setAttribute('aria-current', 'page');
	};

	// The SQL editor as the application draws it: gutter, coloured text, counts, buttons.
	const write = (sql: string) => {
		const lines = sql.split('\n').length;
		const code = one('.code pre');
		const gutter = one('.gutter');
		code.replaceChildren(colour(sql), caret, '\n');
		gutter.replaceChildren(...Array.from({ length: lines }, (_, i) => Object.assign(document.createElement('span'), { textContent: String(i + 1) })));
		one('.toolbar-meta').textContent = `${lines} ${lines === 1 ? 'line' : 'lines'} · ${sql.length.toLocaleString()} characters`;
		root.querySelectorAll<HTMLButtonElement>('.toolbar button').forEach(button => button.disabled = !sql);
		// Like the application's textarea, the view follows the caret.
		const box = one('.code');
		const down = Math.max(0, caret.offsetTop + 30 - box.clientHeight);
		const across = Math.max(0, caret.offsetLeft + 30 - box.clientWidth);
		code.style.transform = `translate(${-across}px, ${-down}px)`;
		gutter.scrollTop = down;
	};

	function* click(target: HTMLElement): Generator<number> {
		const from = stage.getBoundingClientRect(), to = target.getBoundingClientRect();
		// Measured on screen, moved inside the scaled window.
		const scale = from.width / stage.offsetWidth;
		pointer.style.transform = `translate(${Math.round((to.left - from.left) / scale + Math.min(to.width / scale / 2, 60))}px, ${Math.round((to.top - from.top + to.height / 2) / scale)}px)`;
		pointer.classList.add('shown');
		yield 700;
		pointer.classList.add('press');
		yield 200;
		pointer.classList.remove('press');
	}
	function* visit(label: string, html: string): Generator<number> {
		const menu = one('.menu-toggle');
		const sidebar = one('.sidebar');
		// On a phone the application's sidebar is behind its Menu button.
		if (menu.offsetParent) {
			yield* click(menu);
			sidebar.classList.add('open');
			yield 450;
		}
		yield* click(nav(label));
		sidebar.classList.remove('open');
		show(html, label);
	}

	const scrollTo = (target: HTMLElement) => {
		const scale = stage.getBoundingClientRect().width / stage.offsetWidth;
		main.scrollTo({ top: main.scrollTop + (target.getBoundingClientRect().top - main.getBoundingClientRect().top) / scale - 12, behavior: 'smooth' });
	};

	const history: string[] = [];
	// The application's history table, with a row for each statement reviewed here.
	const historyScreen = (html: string) => {
		const page = document.createElement('div');
		page.innerHTML = html;
		const row = page.querySelector('tbody tr')!;
		row.querySelector('td')!.textContent = new Date().toLocaleTimeString();
		history.unshift(row.outerHTML);
		history.length = Math.min(history.length, 8);
		page.querySelector('tbody')!.innerHTML = history.map((item, i) => i ? item.replace(' selected', '') : item).join('');
		return page.innerHTML;
	};

	function* cycle(sample: Sample): Generator<number> {
		const review = SCREENS.reviews[sample.screen as keyof typeof SCREENS.reviews];
		const filled = (index: number) => fill(screen(index), sample.names).replaceAll('{{time}}', new Date().toLocaleTimeString());
		show(screen(SCREENS.idle), 'SQL review');
		write('');
		yield 500;
		for (let i = 1; i <= sample.sql.length; i++) {
			write(sample.sql.slice(0, i));
			const character = sample.sql[i - 1];
			yield 14 + Math.random() * 24 + (character === '\n' ? 110 : character === ',' || character === '(' ? 70 : character === ';' ? 160 : 0);
		}
		yield 350;
		const button = one('.toolbar .btn-primary');
		yield* click(button);
		button.textContent = 'Reviewing…';
		one('.result-initial').remove();
		one('.editor-panel').insertAdjacentHTML('beforebegin', LOADING);
		// Redrawn whole: content a picture pushes down would count as the page moving.
		const drawn = main.innerHTML, text = one('.code pre').innerHTML;
		main.innerHTML = drawn;
		one('.code pre').innerHTML = text;
		yield 1100;
		pointer.classList.remove('shown');

		// The review, as it came back for this kind of statement.
		main.innerHTML = filled(review.review).replace('{{code}}', '').replace('{{gutter}}', '');
		write(sample.sql);
		caret.remove();
		yield 2600;
		// Down through what was checked and found, and back.
		for (const selector of ['.editor-panel', '.statements, .panel:has(table)']) {
			const target = root.querySelector<HTMLElement>(`.main ${selector.split(', ')[0]}`) ?? root.querySelector<HTMLElement>(`.main ${selector.split(', ')[1]}`);
			if (!target) continue;
			scrollTo(target);
			yield 3000;
		}
		main.scrollTo({ top: 0, behavior: 'smooth' });
		yield 900;

		yield* visit('Dashboard', filled(review.dashboard));
		yield 4200;
		yield* visit('Consequence map', filled(review.map));
		// The map quotes the statement: this one, not the one it was captured from.
		one('.cmap-summary pre, .cmap-sql').textContent = sample.sql.replace(/;$/, '');
		yield 2000;
		// Down to the drawn map itself.
		scrollTo(one('.cmap-views'));
		yield 3600;
		yield* visit('History', historyScreen(filled(review.history)));
		yield 3000;
		yield* visit('Observed performance', screen(SCREENS.performance));
		yield 2200;
		yield* visit('Lock diagnostics', screen(SCREENS.locks));
		yield 2200;
		yield* visit('Settings', screen(SCREENS.settings));
		yield 2400;
		yield* click(one('.new-review'));
		pointer.classList.remove('shown');
	}

	// Each yield is the wait in milliseconds before the next step.
	function* script(): Generator<number, never> {
		const next = createSqlSource();
		for (;;) yield* cycle(next());
	}

	show(screen(SCREENS.idle), 'SQL review');
	write('');
	const steps = script();
	let frame = 0, last = 0, wait = 0, visible = false;
	const tick = (time: number) => {
		frame = window.requestAnimationFrame(tick);
		// A late frame counts as a short one, so a resumed page carries on, never jumps.
		wait -= last ? Math.min(time - last, 100) : 0;
		last = time;
		if (wait <= 0) wait = Math.max(0, wait) + steps.next().value;
	};
	const sync = () => {
		const run = visible && motion.running();
		stage.classList.toggle('still', !run);
		if (run && !frame) frame = window.requestAnimationFrame(tick);
		else if (!run && frame) {
			window.cancelAnimationFrame(frame);
			frame = 0;
			last = 0;
		}
	};
	// Reduced motion asked for while this runs: back to the page's own capture, through a
	// slot, and out again if the setting is lifted.
	const still = window.matchMedia('(prefers-reduced-motion: reduce)');
	const capture = document.createElement('slot');
	still.addEventListener('change', () => {
		document.documentElement.toggleAttribute('data-live', !still.matches);
		stage.hidden = still.matches;
		if (still.matches) root.append(capture); else capture.remove();
		host.inert = !still.matches;
		host.toggleAttribute('aria-hidden', !still.matches);
	});
	motion.onChange(sync);
	motion.watch(host, inView => { visible = inView; sync(); });
}
