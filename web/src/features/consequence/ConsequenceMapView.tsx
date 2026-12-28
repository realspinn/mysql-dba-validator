// The Change Consequence Map: pick an object, see what connects to it, what could follow
// from the change, the evidence behind each line, and what was not established.
import { useEffect, useState } from 'react';
import { targetName } from '../../api/connector';
import { PUBLIC_DEMO } from '../../shared/environment';
import type { Consequence, ConsequenceMap, MapEdge, MapEvidence, MapNode } from '../../types/consequence';
import { contextKey } from '../connection/connectionState';
import { useConnectionContext } from '../connection/ConnectionContext';
import { mapDatabase, type ConsequenceMapStore } from './useConsequenceMap';

const RELATIONSHIP = { confirmed: 'Link confirmed', possible: 'Link possible', statement: 'From the statement' };
const EFFECT = { documented: 'Documented MySQL behaviour', possible: 'May happen', observed: 'Observed' };
const STATUS: Record<string, string> = {
	confirmed: 'Confirmed', possible: 'Possible', not_found: 'Not found', not_inspected: 'Not inspected',
	incomplete: 'Incomplete', unsupported: 'Unsupported', permission_denied: 'No permission',
};
const CATEGORY: [string, string][] = [
	['data', 'Data and rows'], ['dependency', 'Dependent objects'], ['execution', 'Running the change'],
	['performance', 'Performance'], ['workload', 'Observed workload'],
];

const words = (value: string) => value.replace(/_/g, ' ');
const time = (value: string | null) => value ? new Date(value).toLocaleString() : null;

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
					<p>What a proposed change could affect, the evidence for each point, and what is still unknown.</p>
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

function MapResult({ map }: { map: ConsequenceMap }) {
	const [selected, setSelected] = useState('statement');
	useEffect(() => setSelected('statement'), [map]);
	const byId = new Map(map.nodes.map(node => [node.id, node]));
	const node = byId.get(selected) ?? map.nodes[0]!;
	const evidence = new Map(map.evidence.map(item => [item.id, item]));
	const shown = node.id === 'statement' ? map.consequences : map.consequences.filter(c => c.objects.includes(node.id));
	const kinds = [...new Set(map.nodes.map(n => n.kind))];

	return (
		<>
			<div className="panel cmap-summary">
				<pre className="sql-block mono">{map.statement.sql}</pre>
				<p>
					<b>{map.source === 'database' && map.server
						? `Database evidence from MySQL ${map.server.version}, database ${map.database}, read ${time(map.collected_at)}`
						: map.source === 'database' ? 'The database was not fully read' : 'SQL text only'}</b>
					{' · '}{map.consequences.length} consequences · {map.gaps.length} evidence gaps
				</p>
				{map.connection === 'failed' || (map.connection && !['connected', 'not_attempted'].includes(map.connection))
					? <p className="warning-line">The database connection failed ({words(map.connection)}). This map uses the SQL text only.</p> : null}
				{map.status === 'not_mapped' && <p className="warning-line">This statement was not mapped. An empty map says nothing about safety.</p>}
				{map.status === 'partial' && <p className="warning-line">Part of this statement was not mapped. See the evidence gaps.</p>}
				{map.changes.length > 0 && <ul className="cmap-changes">{map.changes.map((c, i) => <li key={i} className="mono">{c.label}{c.table ? ' on ' + c.table : ''}</li>)}</ul>}
			</div>

			<div className="cmap-grid">
				<nav className="panel cmap-objects" aria-label="Objects on the map">
					<h2>Objects</h2>
					{kinds.map(kind => (
						<div key={kind}>
							<h3>{words(kind)}</h3>
							<ul>
								{map.nodes.filter(n => n.kind === kind).map(n => (
									<li key={n.id}>
										<button type="button" aria-pressed={n.id === node.id} onClick={() => setSelected(n.id)}>
											<span className="mono">{n.label}</span>
											{n.found === false && <small>not found</small>}
										</button>
									</li>
								))}
							</ul>
						</div>
					))}
				</nav>

				<div className="cmap-main">
					<Neighbourhood node={node} edges={map.edges} byId={byId} evidence={evidence} onSelect={setSelected} />

					<section className="panel cmap-consequences" aria-labelledby="cmapConsequences">
						<h2 id="cmapConsequences">{node.id === 'statement' ? 'Possible consequences' : <>Consequences involving <span className="mono">{node.label}</span></>}</h2>
						{shown.length === 0 && <p className="muted">None listed for this object. That is not the same as no effect: check the evidence gaps.</p>}
						{CATEGORY.map(([category, title]) => {
							const items = shown.filter(c => c.category === category);
							return items.length > 0 && (
								<div key={category}>
									<h3>{title}</h3>
									<ul>{items.map(item => <Item key={item.id} item={item} evidence={evidence} />)}</ul>
								</div>
							);
						})}
					</section>
				</div>
			</div>

			<section className="panel cmap-gaps" aria-labelledby="cmapGaps">
				<h2 id="cmapGaps">Evidence gap register</h2>
				<p className="muted">What was not established, and why it matters.</p>
				<ul>
					{map.gaps.map((gap, i) => (
						<li key={i}>
							<span className={'cmap-tag status-' + gap.status}>{STATUS[gap.status] ?? words(gap.status)}</span>
							<div>
								<b>{words(gap.area)}{gap.table ? <> · <span className="mono">{gap.table}</span></> : null}</b>
								<p>{gap.reason}</p>
								<p className="muted">Why it matters: {gap.why}</p>
								{gap.next && <p className="muted">To close it: {gap.next}</p>}
							</div>
						</li>
					))}
				</ul>
				{map.checks.length > 0 && (
					<details>
						<summary>Everything that was checked ({map.checks.length})</summary>
						<ul>
							{map.checks.map((check, i) => (
								<li key={i}>
									<span className={'cmap-tag status-' + check.status}>{STATUS[check.status] ?? words(check.status)}</span>
									<div><b>{words(check.area)}{check.table ? <> · <span className="mono">{check.table}</span></> : null}</b><p>{check.detail}</p></div>
								</li>
							))}
						</ul>
					</details>
				)}
			</section>
		</>
	);
}

// Only the selected object's own links are drawn, so the diagram stays readable.
function Neighbourhood({ node, edges, byId, evidence, onSelect }: {
	node: MapNode;
	edges: MapEdge[];
	byId: Map<string, MapNode>;
	evidence: Map<string, MapEvidence>;
	onSelect: (id: string) => void;
}) {
	const incoming = edges.filter(edge => edge.to === node.id);
	const outgoing = edges.filter(edge => edge.from === node.id);
	const link = (edge: MapEdge, other: string, direction: string, index: number) => {
		const target = byId.get(other);
		return (
			<li key={direction + index} className={edge.certainty}>
				<button type="button" onClick={() => onSelect(other)}>
					<span className="cmap-relation">{edge.relation}{edge.certainty === 'possible' ? ' (possible)' : ''}</span>
					<span className="mono">{target?.label ?? other}</span>
					<small>{words(target?.kind ?? '')}</small>
				</button>
				<EvidenceList ids={edge.evidence} evidence={evidence} />
			</li>
		);
	};
	return (
		<section className="panel cmap-graph" aria-label={'Relationships of ' + node.label}>
			<div>
				<h3>Points here</h3>
				{incoming.length ? <ul>{incoming.map((edge, i) => link(edge, edge.from, 'in', i))}</ul> : <p className="muted">Nothing listed.</p>}
			</div>
			<div className="cmap-centre">
				<small>{words(node.kind)}</small>
				<strong className="mono">{node.label}</strong>
			</div>
			<div>
				<h3>Leads to</h3>
				{outgoing.length ? <ul>{outgoing.map((edge, i) => link(edge, edge.to, 'out', i))}</ul> : <p className="muted">Nothing listed.</p>}
			</div>
		</section>
	);
}

function Item({ item, evidence }: { item: Consequence; evidence: Map<string, MapEvidence> }) {
	return (
		<li className="cmap-item">
			<h4>{item.title}</h4>
			<p className="cmap-tags">
				<span className={'cmap-tag rel-' + item.relationship}>{RELATIONSHIP[item.relationship]}</span>
				<span className={'cmap-tag effect-' + item.effect}>{EFFECT[item.effect]}</span>
			</p>
			<p>{item.detail}</p>
			{item.conditions.length > 0 && <ul className="cmap-conditions">{item.conditions.map((c, i) => <li key={i}>{c}</li>)}</ul>}
			{item.verify && <p className="muted">To verify: {item.verify}</p>}
			<EvidenceList ids={item.evidence} evidence={evidence} />
		</li>
	);
}

function EvidenceList({ ids, evidence }: { ids: string[]; evidence: Map<string, MapEvidence> }) {
	const items = ids.map(id => evidence.get(id)).filter((item): item is MapEvidence => item !== undefined);
	if (!items.length) return null;
	return (
		<details className="cmap-evidence">
			<summary>Evidence ({items.length})</summary>
			<ul>
				{items.map(item => (
					<li key={item.id}>
						<b>{item.id} · {item.source}</b>
						<p>{item.detail}</p>
						<p className="muted">
							{[words(item.kind), item.object, item.currency,
								item.collected_at && 'read ' + time(item.collected_at)].filter(Boolean).join(' · ')}
						</p>
						{item.limitations && <p className="muted">Limit: {item.limitations}</p>}
						{item.url && <a className="docs-link" href={item.url} target="_blank" rel="noopener noreferrer">Manual page</a>}
					</li>
				))}
			</ul>
		</details>
	);
}
