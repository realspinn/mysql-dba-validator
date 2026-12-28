// The workspace shell: navigation, theme, the update notice and the four views. The
// review and the connection are shared by all views and kept while switching.
import { useEffect, useRef, useState } from 'react';
import { targetName } from '../api/connector';
import { PUBLIC_DEMO } from '../shared/environment';
import { readStored, writeStored } from '../shared/storage';
import { applyThemeChoice, readThemeChoice, saveThemeChoice, type ThemeChoice } from '../shared/theme';
import { ConnectionProvider, useConnectionContext } from '../features/connection/ConnectionContext';
import { usableDatabase } from '../features/connection/connectionState';
import { ConsequenceMapView } from '../features/consequence/ConsequenceMapView';
import { useConsequenceMap } from '../features/consequence/useConsequenceMap';
import { DashboardView } from '../features/dashboard/DashboardView';
import { SnapshotView } from '../features/diagnostics/SnapshotView';
import { LOCKS, PERFORMANCE } from '../features/diagnostics/snapshotText';
import { ReviewView } from '../features/review/ReviewView';
import type { FocusRequest } from '../features/review/StatementList';
import { useReview } from '../features/review/useReview';
import { AmbientLight } from './AmbientLight';
import { Sidebar, type View } from './Sidebar';
import { UpdateNotice } from './UpdateNotice';
import { useHeartbeat } from './useHeartbeat';
import { useSeason } from './useSeason';

// The online demo has no database, so no diagnostics views.
const VIEWS: View[] = PUBLIC_DEMO ? ['dashboard', 'review'] : ['dashboard', 'review', 'map', 'performance', 'locks'];
const AMBIENT_KEY = 'mdv-ambient';

export function App() {
	return <ConnectionProvider><Workspace /></ConnectionProvider>;
}

function Workspace() {
	const { state, actions } = useConnectionContext();
	const review = useReview(actions);
	const consequenceMap = useConsequenceMap(actions);
	const [view, setView] = useState<View>('dashboard');
	const [theme, setTheme] = useState<ThemeChoice>(readThemeChoice);
	const [ambient, setAmbient] = useState(() => readStored(AMBIENT_KEY) !== 'paused');
	const [settingsOpen, setSettingsOpen] = useState(false);
	const [focus, setFocus] = useState<FocusRequest | null>(null);
	const editor = useRef<HTMLTextAreaElement>(null);
	useHeartbeat(!PUBLIC_DEMO);
	const season = useSeason();
	const [updateCheck, setUpdateCheck] = useState(0);

	useEffect(() => {
		applyThemeChoice(theme);
		if (theme !== 'system') return;
		const query = window.matchMedia('(prefers-color-scheme: dark)');
		const follow = () => applyThemeChoice('system');
		query.addEventListener('change', follow);
		return () => query.removeEventListener('change', follow);
	}, [theme]);

	const show = (next: View) => { setView(next); window.scrollTo(0, 0); };
	const startReview = () => { show('review'); window.requestAnimationFrame(() => editor.current?.focus()); };
	const openSettings = () => { setSettingsOpen(true); show('review'); };
	// The reviewed script, not the editor's current text, is what gets mapped.
	const openMap = (statement: number) => {
		if (!review.reviewed) return;
		show('map');
		void consequenceMap.build({ sql: review.reviewed.sql, statement, request: Date.now() });
	};
	const database = usableDatabase(state);
	const where = PUBLIC_DEMO ? 'Online demo' : state.target ? 'Remote: ' + targetName(state.target) : 'Local';

	return (
		<div className={'app' + (ambient ? '' : ' ambient-paused')}>
			<AmbientLight />
			<Sidebar onCheckUpdates={PUBLIC_DEMO ? undefined : () => setUpdateCheck(n => n + 1)} views={VIEWS} view={view} onView={show} onNewReview={startReview}
				context={where + ' · ' + (database ? 'Database: ' + database : 'Static analysis only')} contextOn={database !== null}
				theme={theme} onTheme={choice => { setTheme(choice); saveThemeChoice(choice); }}
				ambient={ambient} onAmbient={() => { setAmbient(!ambient); writeStored(AMBIENT_KEY, ambient ? 'paused' : 'on'); }}
				season={season} onSnow={season.toggle} />
			<main className="main">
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
					{view === 'dashboard' && <DashboardView review={review} onStart={startReview} onOpenReview={() => show('review')}
						onOpenStatement={n => { show('review'); setFocus({ n, seq: Date.now() }); }} />}
					{view === 'review' && <ReviewView review={review} editorRef={editor} settingsOpen={settingsOpen}
						setSettingsOpen={setSettingsOpen} focus={focus} onMap={PUBLIC_DEMO ? undefined : openMap} />}
						{view === 'map' && <ConsequenceMapView store={consequenceMap} onOpenSettings={openSettings}
							onOpenReview={() => show('review')} />}
					{view === 'performance' && <SnapshotView kind={PERFORMANCE} onOpenSettings={openSettings} />}
					{view === 'locks' && <SnapshotView kind={LOCKS} onOpenSettings={openSettings} />}
				</div>
			</main>
		</div>
	);
}
