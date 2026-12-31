// The application as its own screens and styles draw it, inside a shadow root: nothing of
// the homepage's styling reaches in, and nothing of the application's reaches out.
import workspace from '../styles/workspace.css?inline';
import consequence from '../styles/consequence.css?inline';
import settings from '../styles/settings.css?inline';
import { SCREENS } from './appScreens';

// The application's page is the replica's host: <html> rules become :host rules.
const scoped = (css: string) => css
	.replace(/:root((?:\[[^\]]*\])+)/g, ':host($1)')
	.replaceAll(':root', ':host');

// The replica's own few rules: a fixed window that scrolls inside, a pointer and a caret.
const OWN = `
.stage.still *, .stage.still *::before, .stage.still *::after { animation-play-state: paused !important; }
:host { display: block; height: 100%; color: var(--text); background: var(--bg); font: 400 14px/1.5 var(--font); letter-spacing: normal; text-align: left; -webkit-font-smoothing: antialiased; }
*, *::before, *::after { box-sizing: border-box; }
.stage { position: relative; width: 1180px; height: 700px; overflow: hidden; contain: layout paint; transform: scale(var(--scale, .78)); transform-origin: 0 0; }
.app { height: 100%; min-height: 0; grid-template-rows: minmax(0, 1fr); }
.sidebar { position: static; height: 100%; min-height: 0; }
.main { height: 100%; min-height: 0; overflow: hidden; }
@media (max-width: 900px) {
	.stage { width: auto; height: 100%; transform: none; }
	.app { grid-template-rows: auto minmax(0, 1fr); align-content: stretch; }
	.sidebar.open { position: absolute; inset: 0 0 auto 0; width: auto; height: auto; max-height: 100%; z-index: 3; background: var(--panel); border-bottom: 1px solid var(--line); }
}
.caret { display: inline-block; width: 1px; height: 16px; margin-left: 1px; background: var(--text); vertical-align: text-bottom; }
.pointer { position: absolute; top: 0; left: 0; z-index: 20; width: 16px; height: 20px; opacity: 0; pointer-events: none; transition: transform .6s cubic-bezier(.4, 0, .2, 1), opacity .2s ease; }
.pointer.shown { opacity: 1; }
.pointer svg { position: relative; width: 16px; height: 20px; fill: #fff; stroke: #111; stroke-width: 1.2; }
.pointer::before { content: ""; position: absolute; top: -13px; left: -13px; width: 28px; height: 28px; border: 2px solid var(--accent); border-radius: 50%; opacity: 0; scale: .3; }
.pointer.press::before { opacity: 1; scale: 1; transition: scale .18s ease-out; }
/* The application shows its textarea here instead; this picture only has the coloured text. */
@media (forced-colors: active) { .code pre { visibility: visible; } }
`;

export const screen = (index: number): string => SCREENS.html[index]!;

export function createReplica(host: HTMLElement): ShadowRoot {
	const root = host.attachShadow({ mode: 'open' });
	const style = document.createElement('style');
	style.textContent = scoped(workspace + consequence + settings) + OWN;
	const stage = document.createElement('div');
	stage.className = 'stage';
	// The version is the one the server put on this page's own script.
	const version = new URL(import.meta.url).searchParams.get('v') ?? '';
	const sidebar = screen(SCREENS.sidebar).replace('v{{version}}', version && 'v' + version);
	stage.innerHTML = '<div class="app">' + screen(SCREENS.ambient) + sidebar + '<div class="main"></div></div>'
		+ '<i class="pointer"><svg viewBox="0 0 16 20"><path d="M1 1v15l4-3.5 2.6 6 3-1.3-2.6-5.8H13z"/></svg></i>';
	// The season's snow button belongs to December: the page's own button says if it is one.
	if (!document.querySelector('#snowToggle')) stage.querySelector('.season-toggle')?.remove();
	root.append(style, stage);
	new ResizeObserver(() => stage.style.setProperty('--scale', String(host.clientWidth / 1180))).observe(host);
	const theme = () => host.setAttribute('data-theme', document.documentElement.getAttribute('data-theme') ?? 'dark');
	new MutationObserver(theme).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
	theme();
	// It is a picture of the application: nothing in it takes focus or a click.
	host.setAttribute('aria-hidden', 'true');
	host.inert = true;
	return root;
}
