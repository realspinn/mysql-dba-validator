// The Change Consequence Map: what a proposed change can reach, what to check first, the
// evidence behind each line, and what was not established.
import { useEffect, useState } from 'react';
import { targetName } from '../../api/connector';
import { Card } from '../../shared/Card';
import { PUBLIC_DEMO } from '../../shared/environment';
import { FeatureIcon } from '../../shared/FeatureIcon';
import type { ConsequenceMap } from '../../types/consequence';
import { contextKey } from '../connection/connectionState';
import { useConnectionContext } from '../connection/ConnectionContext';
import { MapGraph } from './MapGraph';
import { Consequences, Inspector, Unknowns, time, words, type Selection } from './parts';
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
			<nav className="breadcrumbs" aria-label="Breadcrumbs">
				<button type="button" onClick={onOpenReview}>SQL review</button>
				<span aria-hidden="true">›</span>
				<span aria-current="page">Consequence map</span>
			</nav>
			<header className="page-head">
				<div>
					<h1 id="cmapTitle"><FeatureIcon name="map" />Consequence map</h1>
					<p>What this change can reach, the evidence for it, and what is still unknown.</p>
				</div>
				{subject && <div className="card-actions">
					{!database && !PUBLIC_DEMO && <button type="button" className="btn btn-secondary" onClick={onOpenSettings}>Connect a database</button>}
					<button type="button" className="btn btn-primary" aria-busy={run.status === 'running'}
						disabled={run.status === 'running'} onClick={() => void store.build(subject)}>Rebuild map</button>
				</div>}
			</header>

			{!subject ? (
				<Card title="No statement chosen" description={<>Review your SQL, open a statement and choose <b>Open consequence map</b>.</>}
					actions={<button type="button" className="btn btn-primary" onClick={onOpenReview}>Go to SQL review</button>} />
			) : (
				<>
					<Card title="Map settings" description={database
						? 'Building the map reads metadata about the named tables and the objects related to them, including objects in other schemas that this login can see. The statement is never run.'
						: 'Without a database the map states only what the SQL and the MySQL manual say.'}>
						<dl className="facts">
							<div><dt>Statement</dt><dd className="mono">{subject.statement}</dd></div>
							<div><dt>Target</dt><dd>{state.target ? targetName(state.target) : 'Local'}</dd></div>
							<div><dt>Database</dt><dd className={database ? 'mono' : 'muted'}>{database ?? 'None: SQL text only'}</dd></div>
							<div><dt>Observations</dt><dd><label className="cmap-check">
								<input type="checkbox" role="switch" checked={store.workload} disabled={!database}
									onChange={event => store.setWorkload(event.target.checked)} />
								Include lock and workload observations
							</label></dd></div>
						</dl>
					</Card>

					{stale && <p className="alert alert-warning" role="status">The connection or database changed after this map was built. Rebuild it.</p>}
					{run.status === 'running' && <div className="alert alert-info" role="status"><p>Building the map…</p><div className="progress" aria-hidden="true"><span /></div></div>}
					{run.status === 'failed' && <div className="alert alert-error" role="alert"><strong>The map was not built</strong><p>{run.message}</p></div>}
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

	const linked = (id: string) => links.filter(item => item.edge.from === id || item.edge.to === id).length;
	const name = (id: string) => byId.get(id)?.label ?? id;
	const objects = map.nodes.filter(node => node.id !== 'statement');

	return (
		<>
			{connectionFailed && <p className="alert alert-warning">The database connection failed ({words(map.connection!)}). This map uses the SQL text only.</p>}
			{map.status === 'not_mapped' && <p className="alert alert-warning">This statement was not mapped. An empty map says nothing about safety.</p>}
			{map.status === 'partial' && <p className="alert alert-info">This map is partial. See what was not established.</p>}

			<Card title="Summary" description={map.status === 'not_mapped' ? undefined
				: map.source === 'database' && map.server
					? `Read from MySQL ${map.server.version}, database ${map.database}, ${time(map.collected_at)}`
					: map.source === 'database' ? 'The database was not fully read' : 'From the SQL text only. No database was read.'}>
				{map.status !== 'not_mapped' && <dl className="facts cmap-counts">
					<div className={of('blocks') ? 'blocks' : undefined}><dt>Can stop the statement</dt><dd>{of('blocks')}</dd></div>
					<div className={of('breaks') ? 'breaks' : undefined}><dt>Can break something</dt><dd>{of('breaks')}</dd></div>
					<div><dt>Changes to data</dt><dd>{of('data')}</dd></div>
					<div className={map.gaps.length ? 'unknown' : undefined}><dt>Not established</dt><dd>{map.gaps.length}</dd></div>
				</dl>}
				<pre className="mono cmap-sql" tabIndex={0} aria-label="The statement">{map.statement.sql}</pre>
				{map.changes.length > 0 && <ul className="cmap-changes" aria-label="Changes">
					{map.changes.map((c, i) => <li key={i}><span className="mono">{c.label}</span>{c.table ? <small> on {c.table}</small> : null}</li>)}
				</ul>}
			</Card>

			<div className="cmap-views tabs" role="group" aria-label="View">
				{VIEWS.map(([id, label]) => (
					<button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>
						{label}{id === 'unknown' ? ` (${map.gaps.length})` : ''}
					</button>
				))}
			</div>

			{view === 'map' && (
				<div className="cmap-workspace">
					<section className="card cmap-board">
						<header className="card-head"><div><h2>Map</h2></div></header>
						{drawn
							? <MapGraph map={map} selection={selection} onSelect={setSelection} />
							: <div className="cmap-empty"><strong>Nothing to draw</strong><p>No object was identified in this statement.</p></div>}
						{drawn && links.length === 0 && <p className="cmap-meta cmap-nolinks">
							{map.source === 'database'
								? 'No link between objects was found in what was read. That does not show there is none.'
								: 'Links between objects need a database. Only the objects named in the SQL are shown.'}
						</p>}
					</section>
					<aside className="card cmap-inspector" aria-label="Details" aria-live="polite" tabIndex={-1}>
						<Inspector map={map} selection={selection} evidence={evidence} byId={byId} onSelect={select} />
					</aside>
				</div>
			)}

			{view === 'list' && (
				<>
					<Card title={`Objects (${objects.length})`} description="The same map as text. Choose an object or a link to open it on the map.">
						<div className="table-scroll"><table className="data-table">
							<thead><tr><th scope="col">Object</th><th scope="col">Type</th><th scope="col">Links</th></tr></thead>
							<tbody>{objects.map(node => (
								<tr key={node.id}>
									<td><button type="button" className="row-button mono" onClick={() => select({ type: 'node', id: node.id })}>{node.label}</button></td>
									<td>{words(node.kind)}{node.found === false ? ' · not found' : ''}</td>
									<td>{linked(node.id)}</td>
								</tr>
							))}</tbody>
						</table></div>
					</Card>
					{links.length > 0 && <Card title={`Links (${links.length})`}>
						<div className="table-scroll"><table className="data-table">
							<thead><tr><th scope="col">Link</th><th scope="col">Certainty</th></tr></thead>
							<tbody>{links.map(({ edge, index }) => (
								<tr key={index}>
									<td><button type="button" className="row-button" onClick={() => select({ type: 'edge', index })}>
										<span className="mono">{name(edge.from)}</span> {edge.relation} <span className="mono">{name(edge.to)}</span></button></td>
									<td>{edge.certainty === 'possible' ? 'Possible' : 'Confirmed'}</td>
								</tr>
							))}</tbody>
						</table></div>
					</Card>}
					<Card title={`All consequences (${count(map.consequences.length, 'entry', 'entries')})`}>
						<div className="cmap-sheet"><Consequences items={map.consequences} evidence={evidence} /></div>
					</Card>
				</>
			)}

			{view === 'unknown' && <Unknowns gaps={map.gaps} checks={map.checks} />}
		</>
	);
}
