// The Change Consequence Map: what a proposed change can reach, what to check first, the
// evidence behind each line, and what was not established.
import { useEffect, useState } from 'react';
import { targetName } from '../../api/connector';
import { PUBLIC_DEMO } from '../../shared/environment';
import type { ConsequenceMap } from '../../types/consequence';
import { contextKey } from '../connection/connectionState';
import { useConnectionContext } from '../connection/ConnectionContext';
import { MapGraph } from './MapGraph';
import { Consequences, Inspector, Links, Unknowns, time, words, type Selection } from './parts';
import { mapDatabase, type ConsequenceMapStore } from './useConsequenceMap';

export function ConsequenceMapView({ store, onOpenSettings, onOpenReview }: {
	store: ConsequenceMapStore;
	onOpenSettings: () => void;
	onOpenReview: () => void;
}) {
	const { state } = useConnectionContext();
	const { subject, run } = store;
	const database = mapDatabase(state);
	const map = run.status === 'done' ? run.map : null;
	const stale = run.status === 'done' && run.key !== contextKey(state);

	return (
		<section className="view cmap" aria-labelledby="cmapTitle">
			<header className="page-head">
				<div>
					<h1 id="cmapTitle">Consequence map</h1>
					<p>What this change can reach, the evidence for it, and what is still unknown.</p>
				</div>
			</header>

			{!subject ? (
				<div className="panel cmap-empty">
					<strong>No statement chosen</strong>
					<p>Review your SQL, open a statement and choose <b>Open consequence map</b>.</p>
					<button type="button" className="btn btn-primary" onClick={onOpenReview}>Go to SQL review</button>
				</div>
			) : (
				<>
					<div className="panel cmap-bar">
						<dl className="context plain-context">
							<div><dt>Statement</dt><dd className="mono">{subject.statement}</dd></div>
							<div><dt>Target</dt><dd>{state.target ? targetName(state.target) : 'Local'}</dd></div>
							<div><dt>Database</dt><dd className={database ? 'mono' : 'muted'}>{database ?? 'None: SQL text only'}</dd></div>
						</dl>
						<label className="cmap-check">
							<input type="checkbox" checked={store.workload} disabled={!database}
								onChange={event => store.setWorkload(event.target.checked)} />
							Include lock and workload observations
						</label>
						<div className="row">
							{!database && !PUBLIC_DEMO && <button type="button" className="btn btn-secondary" onClick={onOpenSettings}>Connect a database</button>}
							<button type="button" className="btn btn-primary" aria-busy={run.status === 'running'}
								disabled={run.status === 'running'} onClick={() => void store.build(subject)}>Rebuild map</button>
						</div>
						<p className="cmap-note">{database
							? 'Building the map reads metadata about the named tables and the objects related to them, including objects in other schemas that this login can see. The statement is never run.'
							: 'Without a database the map states only what the SQL and the MySQL manual say.'}</p>
					</div>

					{stale && <p className="stale" role="status">The connection or database changed after this map was built. Rebuild it.</p>}
					{run.status === 'running' && <div className="panel cmap-empty" role="status"><p>Building the map…</p><div className="progress" aria-hidden="true"><span /></div></div>}
					{run.status === 'failed' && <div className="panel cmap-empty" role="alert"><strong>The map was not built</strong><p>{run.message}</p></div>}
					{map && <MapResult key={map.generated_at + map.statement.number} map={map} />}
				</>
			)}
		</section>
	);
}

const VIEWS = [['map', 'Map'], ['list', 'List'], ['unknown', 'Not established']] as const;
type View = typeof VIEWS[number][0];

const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function MapResult({ map }: { map: ConsequenceMap }) {
	const [view, setView] = useState<View>('map');
	const [selection, setSelection] = useState<Selection>(null);
	const byId = new Map(map.nodes.map(node => [node.id, node]));
	const evidence = new Map(map.evidence.map(item => [item.id, item]));
	const drawn = map.nodes.some(node => node.id !== 'statement');
	const links = map.edges.map((edge, index) => ({ edge, index })).filter(item => item.edge.from !== 'statement');
	const of = (impact: string) => map.consequences.filter(item => item.impact === impact).length;
	const connectionFailed = map.connection && !['connected', 'not_attempted'].includes(map.connection);

	useEffect(() => {
		const escape = (event: KeyboardEvent) => { if (event.key === 'Escape') setSelection(null); };
		window.addEventListener('keydown', escape);
		return () => window.removeEventListener('keydown', escape);
	}, []);

	const select = (next: Selection) => {
		setSelection(next);
		if (next) setView('map');
		// The pressed button is about to be replaced: keep the keyboard in the inspector.
		if (document.activeElement?.closest('.cmap-inspector, .cmap-sheet'))
			requestAnimationFrame(() => document.querySelector<HTMLElement>('.cmap-inspector')?.focus());
	};

	return (
		<>
			<div className="panel cmap-summary">
				<pre className="mono" tabIndex={0} aria-label="The statement">{map.statement.sql}</pre>
				{map.changes.length > 0 && <ul className="cmap-changes" aria-label="Changes">
					{map.changes.map((c, i) => <li key={i}><span className="mono">{c.label}</span>{c.table ? <small> on {c.table}</small> : null}</li>)}
				</ul>}
				{map.status !== 'not_mapped' && <ul className="cmap-counts">
					<li className={of('blocks') ? 'blocks' : undefined}><b>{of('blocks')}</b> can stop the statement</li>
					<li className={of('breaks') ? 'breaks' : undefined}><b>{of('breaks')}</b> can break something</li>
					<li><b>{of('data')}</b> {of('data') === 1 ? 'changes' : 'change'} data</li>
					<li className={map.gaps.length ? 'unknown' : undefined}><b>{map.gaps.length}</b> not established</li>
				</ul>}
				{map.status !== 'not_mapped' && <p className="cmap-meta">
					{map.source === 'database' && map.server
						? `Read from MySQL ${map.server.version}, database ${map.database}, ${time(map.collected_at)}`
						: map.source === 'database' ? 'The database was not fully read' : 'From the SQL text only. No database was read.'}
				</p>}
				{connectionFailed && <p className="warning-line">The database connection failed ({words(map.connection!)}). This map uses the SQL text only.</p>}
				{map.status === 'not_mapped' && <p className="warning-line">This statement was not mapped. An empty map says nothing about safety.</p>}
				{map.status === 'partial' && <p className="warning-line">This map is partial. See what was not established.</p>}
			</div>

			<div className="cmap-views segmented" role="group" aria-label="View">
				{VIEWS.map(([id, label]) => (
					<button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>
						{label}{id === 'unknown' ? ` (${map.gaps.length})` : ''}
					</button>
				))}
			</div>

			{view === 'map' && (
				<div className="cmap-workspace">
					<div className="panel cmap-board">
						{drawn
							? <MapGraph map={map} selection={selection} onSelect={setSelection} />
							: <div className="cmap-empty"><strong>Nothing to draw</strong><p>No object was identified in this statement.</p></div>}
						{drawn && links.length === 0 && <p className="cmap-meta cmap-nolinks">
							{map.source === 'database'
								? 'No link between objects was found in what was read. That does not show there is none.'
								: 'Links between objects need a database. Only the objects named in the SQL are shown.'}
						</p>}
					</div>
					<aside className="panel cmap-inspector" aria-label="Details" aria-live="polite" tabIndex={-1}>
						<Inspector map={map} selection={selection} evidence={evidence} byId={byId} onSelect={select} />
					</aside>
				</div>
			)}

			{view === 'list' && (
				<div className="panel cmap-sheet">
					<h2>Objects and links</h2>
					<p className="cmap-meta">The same map as text. Choose an entry to open it on the map.</p>
					<ul className="cmap-rows cmap-objects">
						{map.nodes.filter(node => node.id !== 'statement').map(node => (
							<li key={node.id}>
								<button type="button" onClick={() => select({ type: 'node', id: node.id })}>
									<span className="mono">{node.label}</span>
									<small>{words(node.kind)}{node.found === false ? ' · not found' : ''} · {count(
										links.filter(item => item.edge.from === node.id || item.edge.to === node.id).length, 'link', 'links')}</small>
								</button>
							</li>
						))}
					</ul>
					{links.length > 0 && <><h3 className="cmap-group">Links</h3><Links edges={links} byId={byId} onSelect={select} /></>}
					<h2>All consequences ({count(map.consequences.length, 'entry', 'entries')})</h2>
					<Consequences items={map.consequences} evidence={evidence} />
				</div>
			)}

			{view === 'unknown' && <Unknowns gaps={map.gaps} checks={map.checks} />}
		</>
	);
}
