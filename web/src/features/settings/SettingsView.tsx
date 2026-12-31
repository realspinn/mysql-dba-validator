// Settings: a side navigation, and for the chosen section a page header and containers. Choices apply and are
// saved at once; only a saved connection has Save and Cancel.
import { useState } from 'react';
import { listConnections } from '../../api/connector';
import { appVersion, REPOSITORY, runtimeName } from '../../shared/appInfo';
import { DESKTOP, PUBLIC_DEMO } from '../../shared/environment';
import { clearHistory, readHistory } from '../../shared/errorHistory';
import type { Preferences } from '../../shared/preferences';
import { THEME_CHOICES, type ThemeChoice } from '../../shared/theme';
import { StatusLine } from '../../shared/StatusLine';
import { status, type Status } from '../../shared/status';
import { useConnectionContext } from '../connection/ConnectionContext';
import { Card } from '../../shared/Card';
import { FeatureIcon } from '../../shared/FeatureIcon';
import { CompanyConnector, type Guard } from './CompanyConnector';
import type { Confirm } from './useConfirm';

export type Section = 'connector' | 'general' | 'appearance' | 'analysis' | 'privacy' | 'about';

export const SECTIONS: { id: Section; label: string; description: string }[] = [
	{ id: 'connector', label: 'Company Connector', description: 'Company MySQL servers this computer may connect to, and how it reaches them.' },
	{ id: 'general', label: 'General', description: 'How the application starts and behaves on this computer.' },
	{ id: 'appearance', label: 'Appearance', description: 'Theme and background motion.' },
	{ id: 'analysis', label: 'Analysis', description: 'How review results are shown. The review rules themselves are fixed.' },
	{ id: 'privacy', label: 'Privacy and diagnostics', description: 'What is kept on this computer, and what you can share when something fails.' },
	{ id: 'about', label: 'About', description: 'Version and documentation.' },
];
// The online demo has no database connections.
export const sectionsFor = (demo: boolean) => SECTIONS.filter(s => !demo || s.id !== 'connector');

interface Props {
	section: Section;
	onSection: (section: Section) => void;
	preferences: Preferences;
	onPreferences: (change: Partial<Preferences>) => void;
	onReset: () => void;
	theme: ThemeChoice;
	onTheme: (choice: ThemeChoice) => void;
	ambient: boolean;
	onAmbient: () => void;
	onCheckUpdates?: () => void;
	confirm: Confirm;
	guard: React.RefObject<Guard>;
}

export function SettingsView(props: Props) {
	const sections = sectionsFor(PUBLIC_DEMO);
	const section = sections.some(s => s.id === props.section) ? props.section : sections[0]!.id;
	const current = sections.find(s => s.id === section)!;
	return (
		<section className="view settings" aria-labelledby="settingsTitle">
			<div className="settings-layout">
				<nav className="settings-nav" aria-label="Settings categories">
					<p><FeatureIcon name="settings" />Settings</p>
					{sections.map(s => (
						<button key={s.id} type="button" aria-current={s.id === section ? 'true' : undefined}
							onClick={() => props.onSection(s.id)}>{s.label}</button>
					))}
				</nav>
				<div className="settings-main">
					<nav className="breadcrumbs" aria-label="Breadcrumbs">
						<button type="button" onClick={() => props.onSection(sections[0]!.id)}>Settings</button>
						<span aria-hidden="true">›</span>
						<span aria-current="page">{current.label}</span>
					</nav>
					<header className="settings-head">
						<h1 id="settingsTitle">{current.label}</h1>
						<p>{current.description}</p>
					</header>
					<div className="settings-panel" key={section}>
						{section === 'connector' && <CompanyConnector confirm={props.confirm} guard={props.guard} />}
						{section === 'general' && <General {...props} />}
						{section === 'appearance' && <Appearance {...props} />}
						{section === 'analysis' && <Analysis {...props} />}
						{section === 'privacy' && <Privacy {...props} />}
						{section === 'about' && <About onCheckUpdates={props.onCheckUpdates} />}
					</div>
				</div>
			</div>
		</section>
	);
}

function Toggle({ label, hint, checked, onChange }: { label: string; hint: string; checked: boolean; onChange: (checked: boolean) => void }) {
	return (
		<label className="check">
			<input type="checkbox" role="switch" checked={checked} onChange={e => onChange(e.target.checked)} />
			<span>{label}<small>{hint}</small></span>
		</label>
	);
}

function General({ preferences: p, onPreferences, onReset, confirm }: Props) {
	const [message, setMessage] = useState<Status>(status(''));
	const reset = async () => {
		if (!await confirm({
			title: 'Reset preferences?', action: 'Reset',
			text: 'Theme, motion, layout and the choices in General and Analysis return to their defaults. Saved company connections and passwords are not touched.',
		})) return;
		onReset();
		setMessage(status('Preferences reset. Company connections were not changed.', 'success'));
	};
	return (
		<>
			<Card title="Start-up">
				<label className="field"><span>Open the application on</span>
					<select value={p.startView} onChange={e => onPreferences({ startView: e.target.value === 'review' ? 'review' : 'dashboard' })}>
						<option value="dashboard">Dashboard</option>
						<option value="review">SQL review</option>
					</select></label>
				{!PUBLIC_DEMO && <Toggle label="Show database evidence settings in SQL review" hint="Opens that panel when the application starts."
					checked={p.openEvidence} onChange={openEvidence => onPreferences({ openEvidence })} />}
				{!PUBLIC_DEMO && <Toggle label="Check for a newer version at start-up"
					hint="Asks GitHub for the latest release. Nothing about you or your SQL is sent. You can still check from About."
					checked={p.checkUpdates} onChange={checkUpdates => onPreferences({ checkUpdates })} />}
			</Card>
			<Card title="SQL editor">
				<Toggle label="Ask before clearing the SQL editor" hint="Applies to the Clear button."
					checked={p.confirmClear} onChange={confirmClear => onPreferences({ confirmClear })} />
			</Card>
			<Card title="Reset preferences" description="To remove a company connection or its password, use Company Connector."
				actions={<button type="button" className="btn btn-secondary" onClick={() => void reset()}>Reset preferences to defaults</button>}>
				{message.text && <StatusLine value={message} />}
			</Card>
		</>
	);
}

function Appearance({ theme, onTheme, ambient, onAmbient }: Props) {
	const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
	return (
		<>
			<Card title="Theme">
				<fieldset className="theme-tiles">
					<legend className="visually-hidden">Theme</legend>
					{THEME_CHOICES.map(choice => (
						<label key={choice} className="theme-tile">
							<input type="radio" name="theme" checked={theme === choice} onChange={() => onTheme(choice)} />
							<span>{choice === 'system' ? 'System' : choice === 'light' ? 'Light' : 'Dark'}
								<small>{choice === 'system' ? 'Follows the operating system.' : choice === 'light' ? 'Warm white.' : 'Graphite.'}</small></span>
						</label>
					))}
				</fieldset>
			</Card>
			<Card title="Motion">
				<Toggle label="Ambient background motion" checked={ambient && !reduced} onChange={() => { if (!reduced) onAmbient(); }}
					hint={reduced ? 'Your operating system asks for reduced motion, so the background stays still.' : 'The slow change of colour behind the page.'} />
			</Card>
		</>
	);
}

function Analysis({ preferences: p, onPreferences }: Props) {
	return (
		<Card title="Review results" description="The review rules are fixed and the same for everyone: there is no version setting, profile or
			risk threshold, and nothing here hides or changes a finding.">
			<Toggle label="Open every statement in a new result" hint="Shows each statement's evidence without selecting it first."
				checked={p.expandStatements} onChange={expandStatements => onPreferences({ expandStatements })} />
			{!PUBLIC_DEMO && <Toggle label="Include lock and workload observations in the consequence map"
				hint="Sets the map's starting choice. It reads Performance Schema when a database is connected, which needs privileges on it."
				checked={p.mapWorkload} onChange={mapWorkload => onPreferences({ mapWorkload })} />}
		</Card>
	);
}

function Privacy({ preferences, confirm }: Props) {
	const { state: s } = useConnectionContext();
	const [history, setHistory] = useState(readHistory);
	const [report, setReport] = useState<string | null>(null);
	const [message, setMessage] = useState<Status>(status(''));

	const preview = async () => {
		setMessage(status(''));
		let connections: unknown = 'not available';
		if (DESKTOP && s.sessionToken) {
			try {
				// Only these fields: no name, host, address, username or database.
				connections = (await listConnections(s.sessionToken)).connections.map(c => ({
					state: c.approval_state, trust: c.trust, savedLogin: c.saved_login, timeoutSeconds: c.connect_timeout,
					lastTest: c.last_test && { ok: c.last_test.ok, code: c.last_test.code, stages: c.last_test.stages },
				}));
			} catch { connections = 'could not be read'; }
		}
		setReport(JSON.stringify({
			application: 'MySQL DBA Validator', version: appVersion(), runtime: runtimeName(), browser: navigator.userAgent,
			generated: new Date().toISOString(),
			...(PUBLIC_DEMO ? {} : { companyConnector: s.sessionToken ? 'connected' : 'not connected', connections }),
			preferences, recentErrors: readHistory(),
		}, null, 2));
	};
	const copy = async () => {
		try {
			await navigator.clipboard.writeText(report ?? '');
			setMessage(status('Copied.', 'success'));
		} catch {
			setMessage(status('Copying was not allowed. Select the text and copy it.', 'error'));
		}
	};
	const clear = async () => {
		if (!await confirm({ title: 'Clear the error history?', text: 'The recorded errors are removed from this computer.', action: 'Clear' })) return;
		clearHistory();
		setHistory([]);
		setReport(null);
	};

	return (
		<>
			<Card title="Your SQL and your data">
				{PUBLIC_DEMO
					? <p>SQL you review here is sent to the hosted server and analysed as text. No database is contacted. Do not paste confidential scripts.</p>
					: <>
						<p>SQL is analysed by this application's own server on this computer. It is never executed. History holds recent reviews in memory only: they are gone when this window is closed or reloaded.</p>
						<p>With a database connected, the application runs only its own read-only metadata queries, and <code>EXPLAIN</code> of
							an eligible <code>SELECT</code>. A company login is sent only to the server you approved.</p>
						<p>There is no telemetry. The only other outside request is the update check.</p>
					</>}
				<p>This page stores your preferences, update version numbers and the error history below. It never stores SQL or passwords.</p>
			</Card>
			<Card title="Recent errors" actions={history.length > 0
				&& <button type="button" className="btn btn-secondary" onClick={() => void clear()}>Clear error history</button>}>
				{history.length === 0 ? <p className="hint-text">None recorded.</p> : (
						<div className="table-scroll"><table className="data-table">
							<thead><tr><th scope="col">Time</th><th scope="col">Part</th><th scope="col">Status</th><th scope="col">Code</th></tr></thead>
							<tbody>{history.map((e, i) => (
								<tr key={i}><td>{new Date(e.at).toLocaleString()}</td><td>{e.area === 'connector' ? 'Company connector' : 'Application'}</td>
									<td>{e.status ?? 'none'}</td><td className="mono">{e.code}</td></tr>
							))}</tbody>
						</table></div>
				)}
			</Card>
			<Card title="Diagnostic report" description="Read it before you share it. It holds no SQL, host names, database names, usernames or passwords,
				and nothing is sent anywhere."
				actions={<>
					{report !== null && <button type="button" className="btn btn-secondary" onClick={() => void copy()}>Copy report</button>}
					<button type="button" className="btn btn-secondary" onClick={() => void preview()}>Preview report</button>
				</>}>
				{message.text && <StatusLine value={message} />}
				{report !== null && <pre className="report" tabIndex={0} aria-label="Diagnostic report">{report}</pre>}
			</Card>
			{!PUBLIC_DEMO && (
				<Card title="If a company connection fails">
					<p>Use <strong>Test</strong> under Company Connector: it shows which step failed. Check the VPN and DNS for the
						lookup and TCP steps, the certificate trust choice for TLS, and your account for sign-in. Do not retry a
						rejected password repeatedly: MySQL can lock the account.</p>
				</Card>
			)}
		</>
	);
}

function About({ onCheckUpdates }: { onCheckUpdates?: () => void }) {
	return (
		<>
			<Card title="Application" actions={onCheckUpdates
				&& <button type="button" className="btn btn-secondary" onClick={onCheckUpdates}>Check for updates</button>}>
				<dl className="facts">
					<div><dt>Version</dt><dd>{appVersion()}</dd></div>
					<div><dt>Running as</dt><dd>{runtimeName()}</dd></div>
				</dl>
			</Card>
			<Card title="Resources">
				<ul className="links">
					<li><a className="docs-link" href={REPOSITORY + '#readme'} target="_blank" rel="noreferrer">Documentation</a></li>
					<li><a className="docs-link" href={REPOSITORY} target="_blank" rel="noreferrer">GitHub repository</a></li>
					<li><a className="docs-link" href={REPOSITORY + '/releases'} target="_blank" rel="noreferrer">Release notes</a></li>
				</ul>
			</Card>
		</>
	);
}
