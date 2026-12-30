// The workspace shell: navigation, context bar, theme, the update notice and the views.
// The review, its history and the connection are shared by all views and kept while switching.
import { useEffect, useRef, useState } from 'react';
import { PUBLIC_DEMO } from '../shared/environment';
import { readStored, removeStored, writeStored } from '../shared/storage';
import { clearPreferences, DEFAULT_PREFERENCES, readPreferences, savePreferences, type Preferences } from '../shared/preferences';
import type { Guard } from '../features/settings/CompanyConnector';
import { SettingsView, type Section } from '../features/settings/SettingsView';
import { useConfirm } from '../features/settings/useConfirm';
import { applyThemeChoice, readThemeChoice, saveThemeChoice, type ThemeChoice } from '../shared/theme';
import { ConnectionProvider, useConnectionContext } from '../features/connection/ConnectionContext';
import { ConsequenceMapView } from '../features/consequence/ConsequenceMapView';
import { useConsequenceMap } from '../features/consequence/useConsequenceMap';
import { DashboardView } from '../features/dashboard/DashboardView';
import { HistoryView } from '../features/history/HistoryView';
import { SnapshotView } from '../features/diagnostics/SnapshotView';
import { LOCKS, PERFORMANCE } from '../features/diagnostics/snapshotText';
import { ReviewView } from '../features/review/ReviewView';
import type { FocusRequest } from '../features/review/StatementList';
import { useReview } from '../features/review/useReview';
import { AmbientLight } from './AmbientLight';
import { Sidebar, type View } from './Sidebar';
import { UpdateNotice } from './UpdateNotice';
import { TopBar } from './TopBar';
import { useHeartbeat } from './useHeartbeat';
import { useSeason } from './useSeason';

// The online demo has no database, so no diagnostics views.
const VIEWS: View[] = PUBLIC_DEMO ? ['dashboard', 'review', 'history'] : ['dashboard', 'review', 'map', 'history', 'performance', 'locks'];
const NAV_VIEWS: View[] = [...VIEWS, 'settings']; // Settings is offered everywhere
const AMBIENT_KEY = 'mdv-ambient';

export function App() {
	return <ConnectionProvider><Workspace /></ConnectionProvider>;
}

function Workspace() {
	const { state, actions } = useConnectionContext();
	const review = useReview(actions);
	const consequenceMap = useConsequenceMap(actions);
	const [preferences, setPreferences] = useState(readPreferences);
	const [view, setView] = useState<View>(preferences.startView);
	const [section, setSection] = useState<Section>(PUBLIC_DEMO ? 'general' : 'connector');
	const [confirm, confirmDialog] = useConfirm();
	const guard = useRef<Guard>({ dirty: false }); // an unsaved connection form
	const [theme, setTheme] = useState<ThemeChoice>(readThemeChoice);
	const [ambient, setAmbient] = useState(() => readStored(AMBIENT_KEY) !== 'paused');
	const [settingsOpen, setSettingsOpen] = useState(preferences.openEvidence);
	const [focus, setFocus] = useState<FocusRequest | null>(null);
	const editor = useRef<HTMLTextAreaElement>(null);
	useHeartbeat(!PUBLIC_DEMO);
	const season = useSeason();
	const [updateCheck, setUpdateCheck] = useState(0);
	const [menu, setMenu] = useState(false);
	// The sidebar comes before the Menu button in the page, so tabbing on from it would skip the opened menu.
	useEffect(() => { if (menu) document.querySelector<HTMLElement>('#sidebar .nav-item')?.focus(); }, [menu]);

	useEffect(() => {
		applyThemeChoice(theme);
		if (theme !== 'system') return;
		const query = window.matchMedia('(prefers-color-scheme: dark)');
		const follow = () => applyThemeChoice('system');
		query.addEventListener('change', follow);
		return () => query.removeEventListener('change', follow);
	}, [theme]);

	// Leaving a half-filled connection form is asked about first.
	const leaving = async () => {
		if (!guard.current.dirty) return true;
		if (!await confirm({ title: 'Discard unsaved changes?', text: 'The changes to this connection have not been saved.', action: 'Discard' })) return false;
		guard.current.dirty = false;
		return true;
	};
	const go = (next: View) => { setView(next); setMenu(false); window.scrollTo(0, 0); };
	const show = (next: View) => { if (next !== view) void leaving().then(yes => { if (yes) go(next); }); };
	const chooseSection = (next: Section) => { if (next !== section) void leaving().then(yes => { if (yes) setSection(next); }); };
	const manageConnections = () => { setSection('connector'); show('settings'); };
	const changePreferences = (change: Partial<Preferences>) => {
		const next = { ...preferences, ...change };
		setPreferences(next);
		savePreferences(next);
		if (change.mapWorkload !== undefined) consequenceMap.setWorkload(change.mapWorkload);
	};
	const toggleAmbient = () => { setAmbient(!ambient); writeStored(AMBIENT_KEY, ambient ? 'paused' : 'on'); };
	const chooseTheme = (choice: ThemeChoice) => { setTheme(choice); saveThemeChoice(choice); };
	// Preferences only: saved connections, passwords and update versions are not touched.
	const resetPreferences = () => {
		clearPreferences();
		setPreferences(DEFAULT_PREFERENCES);
		consequenceMap.setWorkload(DEFAULT_PREFERENCES.mapWorkload);
		chooseTheme('system');
		removeStored(AMBIENT_KEY);
		setAmbient(true);
	};
	const clearSql = () => {
		void (preferences.confirmClear ? confirm({ title: 'Clear the SQL editor?', text: 'The SQL in the editor is removed.', action: 'Clear' }) : Promise.resolve(true))
			.then(yes => { if (yes) review.setSql(''); });
	};
	const checkUpdates = PUBLIC_DEMO ? undefined : () => setUpdateCheck(n => n + 1);
	const startReview = () => { void leaving().then(yes => { if (yes) { go('review'); window.requestAnimationFrame(() => editor.current?.focus()); } }); };
	const openSettings = () => { setSettingsOpen(true); show('review'); };
	// The reviewed script, not the editor's current text, is what gets mapped.
	const openMap = (statement: number) => {
		if (!review.reviewed) return;
		show('map');
		void consequenceMap.build({ sql: review.reviewed.sql, statement, request: Date.now() });
	};

	return (
		<div className={'app' + (ambient ? '' : ' ambient-paused')}>
			<AmbientLight />
			<Sidebar open={menu} onCheckUpdates={checkUpdates} views={NAV_VIEWS} view={view} onView={next => { setMenu(false); show(next); }}
				theme={theme} onTheme={chooseTheme}
				ambient={ambient} onAmbient={toggleAmbient}
				season={season} onSnow={season.toggle} />
			<main className="main">
				<TopBar state={state} menuOpen={menu} onMenu={() => setMenu(!menu)} onNewReview={startReview} />
				{season.greeting && (
					<div className="panel greeting">
						<p role="status">Happy New Year</p>
						<button type="button" aria-label="Dismiss New Year greeting"
							onClick={() => { season.dismissGreeting(); document.getElementById('snowToggle')?.focus(); }}>×</button>
					</div>
				)}
				{PUBLIC_DEMO && (
					<p className="public-notice"><strong>Online demo:</strong> SQL is sent to the hosted server for static analysis.
						Do not paste confidential company scripts, credentials or production-sensitive information. Real database
						connections are available only in the downloaded application.</p>
				)}
				{!PUBLIC_DEMO && <UpdateNotice checkRequest={updateCheck} />}
				<div key={view} className="view-frame">
					{view === 'dashboard' && <DashboardView review={review} onStart={startReview} onOpenReview={() => show('review')} onOpenHistory={() => show('history')}
						onOpenStatement={n => { show('review'); setFocus({ n, seq: Date.now() }); }} />}
					{view === 'review' && <ReviewView review={review} editorRef={editor} settingsOpen={settingsOpen}
						setSettingsOpen={setSettingsOpen} focus={focus} expandStatements={preferences.expandStatements} onManage={manageConnections} onClear={clearSql} onMap={PUBLIC_DEMO ? undefined : openMap} />}
						{view === 'map' && <ConsequenceMapView store={consequenceMap} onOpenSettings={openSettings}
							onOpenReview={() => show('review')} />}
					{view === 'history' && <HistoryView review={review} confirm={confirm}
						onOpen={entry => { review.restore(entry); show('review'); }} onStart={startReview} />}
					{view === 'performance' && <SnapshotView kind={PERFORMANCE} onOpenSettings={openSettings} />}
					{view === 'locks' && <SnapshotView kind={LOCKS} onOpenSettings={openSettings} />}
					{view === 'settings' && <SettingsView section={section} onSection={chooseSection} preferences={preferences}
						onPreferences={changePreferences} onReset={resetPreferences} theme={theme} onTheme={chooseTheme}
						ambient={ambient} onAmbient={toggleAmbient} onCheckUpdates={checkUpdates} confirm={confirm} guard={guard} />}
				</div>
			</main>
			{confirmDialog}
		</div>
	);
}
