// Captures the application's screens for the homepage's first picture, into
// src/home/appScreens.ts. One command does it all after the application changes:
//
//   npm run capture
//
// It builds, serves the application in demo mode, reads its screens with Chrome (set CHROME
// if it is elsewhere) and builds again. It needs the Python requirements installed.
import { spawn } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { BUILD } from '../src/home/sqlSamples.ts';
import { screensSource } from './screens-source.mjs';

const PORT = 8431;
const APP = `http://127.0.0.1:${PORT}/demo`;
const CHROME = process.env.CHROME ?? 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const sleep = ms => new Promise(done => setTimeout(done, ms));

// zz... words and 999999 stand for a statement's own names and number.
const NAMES = { parent: 'zzpar', one: 'zzone', label: 'zzlabel', child: 'zzchild', many: 'zzmany', fk: 'zzfk_id', amount: 'zzamount', date: 'zzdate', open: 'zzopen', closed: 'zzclosed' };
// One statement for each kind of review the validator gives them.
const CASES = [['join', .1], ['cte', .1], ['exists', .1], ['window', .1], ['update', .1], ['update', .9], ['delete', .1], ['delete', .9], ['insert', .1], ['alter', .1], ['index', .1]]
	.map(([kind, r]) => {
		const sql = BUILD[kind](NAMES, 999999, () => r);
		return { key: kind + (/^(update|delete)$/.test(kind) && sql.includes('\nJOIN') ? ':join' : ''), sql };
	});

// A port already in use would mean capturing whatever answers there.
const answers = () => fetch(APP).then(response => response.ok, () => false);
if (await answers()) throw new Error(`Something is already serving on port ${PORT}; stop it first.`);
const server = spawn(process.env.PYTHON ?? 'python', ['-m', 'uvicorn', 'backend.main:app', '--host', '127.0.0.1', '--port', String(PORT)],
	{ cwd: fileURLToPath(new URL('../..', import.meta.url)), env: { ...process.env, MDV_HOMEPAGE_PREVIEW: '1' }, stdio: 'ignore' });
const profile = mkdtempSync(join(tmpdir(), 'mdv-capture-'));
const chrome = spawn(CHROME, [
	'--headless=new',
	'--no-sandbox',
	'--disable-dev-shm-usage',
	'--disable-gpu',
	'--remote-debugging-address=127.0.0.1',
	'--remote-debugging-port=9334',
	'--remote-allow-origins=*',
	'--no-first-run',
	`--user-data-dir=${profile}`,
	'about:blank',
], { stdio: ['ignore', 'inherit', 'inherit'] });
let chromeExit = null;
chrome.on('error', error => console.error('Could not start Chrome:', error));
chrome.on('exit', (code, signal) => { chromeExit = `code=${code}, signal=${signal}`; });
try {
	for (let i = 0; i < 100 && !await answers(); i++) await sleep(300);
	if (!await answers()) throw new Error('The application did not start. Are the Python requirements installed?');
	let target;
	let availableTargets = [];
	let debugError = '';
	for (let i = 0; i < 150 && !target; i++) {
		await sleep(200);
		try {
			availableTargets = await (await fetch('http://127.0.0.1:9334/json/list')).json();
			target = availableTargets.find(t => t.webSocketDebuggerUrl && (t.type === 'page' || t.type === 'tab'))
				?? availableTargets.find(t => t.webSocketDebuggerUrl);
		} catch (error) { debugError = String(error); }
	}
	// Some Chrome builds start the debugging endpoint before creating the first page.
	// Ask CDP for a page explicitly rather than dereferencing an empty target list.
	if (!target?.webSocketDebuggerUrl) {
		try {
			const response = await fetch('http://127.0.0.1:9334/json/new?about:blank', { method: 'PUT' });
			if (response.ok) target = await response.json();
		} catch (error) { debugError = String(error); }
	}
	if (!target?.webSocketDebuggerUrl) {
		throw new Error('Chrome did not expose a page over DevTools on port 9334. ' +
			'Process: ' + (chromeExit ?? 'still running') + '. Last CDP error: ' + debugError +
			'. Targets: ' + JSON.stringify(availableTargets));
	}
	const socket = new WebSocket(target.webSocketDebuggerUrl);
	await new Promise(done => socket.addEventListener('open', done));
	let id = 0;
	const waiting = new Map();
	socket.addEventListener('message', message => {
		const data = JSON.parse(message.data);
		waiting.get(data.id)?.(data);
		waiting.delete(data.id);
	});
	const send = (method, params = {}) => new Promise(done => { waiting.set(++id, done); socket.send(JSON.stringify({ id, method, params })); });
	const run = async expression => {
		const { result } = await send('Runtime.evaluate', { expression, returnByValue: true });
		if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description);
		return result.result.value;
	};
	const until = async selector => {
		for (let i = 0; i < 60; i++) {
			await sleep(300);
			if (await run(`!!document.querySelector(${JSON.stringify(selector)})`)) return;
		}
		throw new Error('Never appeared: ' + selector);
	};
	const fresh = async () => { await send('Page.navigate', { url: APP }); await sleep(500); await until('.nav-item'); };
	const go = async label => {
		await run(`[...document.querySelectorAll('.nav-item')].find(e => e.textContent.trim() === ${JSON.stringify(label)}).click()`);
		await sleep(500);
	};
	// The view as it stands, without the typed SQL, the clock or the version.
	const main = () => run(`(() => {
		const main = document.querySelector('.main').cloneNode(true);
		main.querySelectorAll('.code pre').forEach(e => e.textContent = '{{code}}');
		main.querySelectorAll('.gutter').forEach(e => e.textContent = '{{gutter}}');
		main.querySelectorAll('textarea').forEach(e => { e.textContent = ''; e.removeAttribute('placeholder'); });
		main.querySelectorAll('[datetime]').forEach(e => e.removeAttribute('datetime'));
		return main.innerHTML.replace(/\\d{1,2}:\\d\\d:\\d\\d\\s?[AP]M/g, '{{time}}');
	})()`);

	const html = [];
	const keep = text => (html.includes(text) ? html.indexOf(text) : html.push(text) - 1);
	const screens = { reviews: {} };
	await send('Emulation.setDeviceMetricsOverride', { width: 1180, height: 700, deviceScaleFactor: 1, mobile: false });
	await fresh();
	screens.ambient = keep(await run(`document.querySelector('.app > :not(.sidebar):not(.main)')?.outerHTML ?? ''`));
	screens.sidebar = keep((await run(`document.querySelector('.sidebar').outerHTML`)).replace(/v\d+\.\d+\.\d+/g, 'v{{version}}'));
	await go('SQL review');
	screens.idle = keep(await main());
	for (const [name, label] of [['performance', 'Observed performance'], ['locks', 'Lock diagnostics'], ['settings', 'Settings']]) {
		await go(label);
		screens[name] = keep(await main());
	}
	for (const { key, sql } of CASES) {
		await fresh();
		await go('SQL review');
		await run(`(() => {
			const box = document.querySelector('#sqlInput');
			Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(box, ${JSON.stringify(sql)});
			box.dispatchEvent(new Event('input', { bubbles: true }));
		})()`);
		await sleep(200);
		await run(`[...document.querySelectorAll('button')].find(e => e.textContent.trim() === 'Review SQL').click()`);
		await until('.verdict');
		// A single statement opens itself; close it, as a click on its row does.
		await run(`document.querySelector('[aria-expanded="true"]:not(.menu-toggle)')?.click()`);
		await sleep(400);
		const review = keep(await main());
		// The map of this statement, opened from its row as a visitor would.
		await run(`document.querySelector('[aria-expanded="false"]:not(.menu-toggle)').click()`);
		await sleep(400);
		await run(`[...document.querySelectorAll('button')].find(e => e.textContent.trim() === 'Open consequence map').click()`);
		// Fails the run, writing nothing, if the map never arrives.
		await until('.cmap-summary, .cmap-sql');
		await sleep(500);
		const map = keep(await main());
		await send('Page.captureScreenshot', { format: 'png' }).then(shot => process.env.SHOTS && writeFileSync(`${process.env.SHOTS}/app-map-${key.replace(':', '-')}.png`, Buffer.from(shot.result.data, 'base64')));
		await go('Dashboard');
		const dashboard = keep(await main());
		await go('History');
		screens.reviews[key] = { sql, review, map, dashboard, history: keep(await main()) };
	}
	screens.html = html;
	writeFileSync(new URL('../src/home/appScreens.ts', import.meta.url), `// Written by scripts/capture-replica.mjs from the running application (demo mode): the
// homepage's first picture is built from these and the application's own stylesheets.
// Each review keeps the SQL it was captured from; tests/test_homepage.py checks its verdict.
export const SOURCE = '${screensSource()}';
export const SCREENS = ${JSON.stringify(screens, null, 0)};
`);
	console.log('captured', html.length, 'screens');
	socket.close();
} finally {
	chrome.kill();
	server.kill();
	await sleep(800);
	try { rmSync(profile, { recursive: true, force: true, maxRetries: 10, retryDelay: 300 }); } catch { } // Windows may still hold it; it is in temp.
}
