// What the map view shows besides the drawing: consequences, evidence, links, the
// inspector for the current selection and the register of what was not established.
import { useState } from 'react';
import { Card } from '../../shared/Card';
import type { Consequence, ConsequenceMap, MapCheck, MapEdge, MapEvidence, MapGap, MapNode } from '../../types/consequence';

export type Selection = { type: 'node'; id: string } | { type: 'edge'; index: number } | null;

const RELATIONSHIP = { confirmed: 'Link confirmed', possible: 'Link possible', statement: 'From the statement' };
const EFFECT = { documented: 'Documented behaviour', possible: 'May happen', observed: 'Observed' };
export const IMPACT = { blocks: 'Can stop the statement', breaks: 'Can break something', data: 'Changes data' };
export const LINK_NAME: Record<string, string> = {
	foreign_key: 'foreign key', view: 'view', trigger: 'trigger', index: 'index', name_match: 'name match', read: 'reads',
};
const STATUS: Record<string, string> = {
	confirmed: 'Confirmed', possible: 'Possible', not_found: 'Not found', not_inspected: 'Not inspected',
	incomplete: 'Incomplete', unsupported: 'Not supported', permission_denied: 'No permission',
};
const CATEGORY: [string, string][] = [
	['data', 'Data and rows'], ['dependency', 'Dependent objects'], ['execution', 'Running the change'],
	['performance', 'Performance'], ['workload', 'Observed workload'],
];

export const words = (value: string) => value.replace(/_/g, ' ');
export const time = (value: string | null) => value ? new Date(value).toLocaleString() : null;
const capital = (value: string) => value.charAt(0).toUpperCase() + value.slice(1);

// What can stop the statement first, then what it can break, then what it does to rows.
export const firstToCheck = (consequences: Consequence[]) =>
	(['blocks', 'breaks', 'data'] as const).flatMap(impact => consequences.filter(item => item.impact === impact));

export function EvidenceList({ ids, evidence, open }: { ids: string[]; evidence: Map<string, MapEvidence>; open?: boolean }) {
	const items = ids.map(id => evidence.get(id)).filter((item): item is MapEvidence => item !== undefined);
	if (!items.length) return null;
	return (
		<details className="cmap-evidence" open={open}>
			<summary>Evidence ({items.length})</summary>
			<ul>
				{items.map(item => (
					<li key={item.id}>
						<b>{item.id} · {item.source}</b>
						<p>{item.detail}</p>
						<p className="cmap-meta">
							{[item.kind === 'documentation' ? null : capital(words(item.kind)), item.object, item.currency,
								item.collected_at && 'read ' + time(item.collected_at)].filter(Boolean).join(' · ')}
						</p>
						{item.limitations && <p className="cmap-meta">Limit: {item.limitations}</p>}
						{item.url && <a className="docs-link" href={item.url} target="_blank" rel="noopener noreferrer">Manual page</a>}
					</li>
				))}
			</ul>
		</details>
	);
}

export function Item({ item, evidence }: { item: Consequence; evidence: Map<string, MapEvidence> }) {
	return (
		<li className="cmap-item">
			<h4>{item.title}</h4>
			<p className="cmap-meta">
				{item.impact && <span className={'cmap-impact ' + item.impact}>{IMPACT[item.impact]}</span>}
				<span className={'cmap-tag' + (item.relationship === 'possible' ? ' tentative' : '')}>{RELATIONSHIP[item.relationship]}</span>
				<span className={'cmap-tag' + (item.effect === 'possible' ? ' tentative' : '')}>{EFFECT[item.effect]}</span>
			</p>
			<p>{item.detail}</p>
			{item.conditions.length > 0 && <ul className="cmap-conditions">{item.conditions.map((c, i) => <li key={i}>{c}</li>)}</ul>}
			{item.verify && <p className="cmap-verify"><b>To verify:</b> {item.verify}</p>}
			<EvidenceList ids={item.evidence} evidence={evidence} />
		</li>
	);
}

export function Consequences({ items, evidence, level = 'h3' }: { items: Consequence[]; evidence: Map<string, MapEvidence>; level?: 'h3' | 'h4' }) {
	const Heading = level;
	return <>{CATEGORY.map(([category, title]) => {
		const group = items.filter(item => item.category === category);
		return group.length > 0 && (
			<div key={category}>
				<Heading className="cmap-group">{title}</Heading>
				<ul>{group.map(item => <Item key={item.id} item={item} evidence={evidence} />)}</ul>
			</div>
		);
	})}</>;
}

export function Links({ edges, byId, onSelect }: {
	edges: { edge: MapEdge; index: number }[];
	byId: Map<string, MapNode>;
	onSelect: (selection: Selection) => void;
}) {
	const name = (id: string) => byId.get(id)?.label ?? id;
	return (
		<ul className="cmap-rows">
			{edges.map(({ edge, index }) => (
				<li key={index}>
					<button type="button" onClick={() => onSelect({ type: 'edge', index })}>
						<span className="mono">{name(edge.from)}</span> {edge.relation} <span className="mono">{name(edge.to)}</span>
						{edge.certainty === 'possible' && <span className="cmap-tag tentative">Possible</span>}
					</button>
				</li>
			))}
		</ul>
	);
}

const FIRST_SHOWN = 5;

function CheckFirst({ items, byId, onSelect }: {
	items: Consequence[];
	byId: Map<string, MapNode>;
	onSelect: (selection: Selection) => void;
}) {
	const [all, setAll] = useState(false);
	return (
		<>
			<ol className="cmap-first">{(all ? items : items.slice(0, FIRST_SHOWN)).map(item => {
				const target = item.objects.find(id => id !== 'statement' && byId.has(id));
				return (
					<li key={item.id}>
						<span className={'cmap-impact ' + item.impact}>{IMPACT[item.impact!]}</span>
						{target
							? <button type="button" onClick={() => onSelect({ type: 'node', id: target })}>{item.title}</button>
							: <b>{item.title}</b>}
						{item.verify && <p className="cmap-meta">{item.verify}</p>}
					</li>
				);
			})}</ol>
			{items.length > FIRST_SHOWN && (
				<button type="button" className="cmap-back" aria-expanded={all} onClick={() => setAll(!all)}>
					{all ? 'Show fewer' : `Show all ${items.length}`}
				</button>
			)}
		</>
	);
}

export function Inspector({ map, selection, evidence, byId, onSelect }: {
	map: ConsequenceMap;
	selection: Selection;
	evidence: Map<string, MapEvidence>;
	byId: Map<string, MapNode>;
	onSelect: (selection: Selection) => void;
}) {
	const back = <button type="button" className="cmap-back" onClick={() => onSelect(null)}>Back to what to check first</button>;
	const edge = selection?.type === 'edge' ? map.edges[selection.index] : undefined;
	const node = selection?.type === 'node' ? byId.get(selection.id) : undefined;

	if (edge) {
		const from = byId.get(edge.from), to = byId.get(edge.to);
		return (
			<>
				{back}
				<h2>Link</h2>
				<p className="cmap-meta">
					<span className={'cmap-tag' + (edge.certainty === 'possible' ? ' tentative' : '')}>
						{edge.certainty === 'possible' ? 'Possible, not confirmed' : 'Confirmed'}
					</span>
				</p>
				<p className="cmap-sentence">
					<button type="button" onClick={() => onSelect({ type: 'node', id: edge.from })}>{from?.label ?? edge.from}</button>
					{' '}{edge.relation}{' '}
					<button type="button" onClick={() => onSelect({ type: 'node', id: edge.to })}>{to?.label ?? edge.to}</button>
				</p>
				<EvidenceList ids={edge.evidence} evidence={evidence} open />
			</>
		);
	}

	if (node) {
		const links = map.edges.map((edge, index) => ({ edge, index }))
			.filter(item => item.edge.from !== 'statement' && (item.edge.from === node.id || item.edge.to === node.id));
		const changes = map.changes.filter(change => change.table && 'table:' + change.table === node.id);
		const items = map.consequences.filter(item => item.objects.includes(node.id));
		return (
			<>
				{back}
				<h2 className="mono">{node.label}</h2>
				<p className="cmap-meta">
					{capital(words(node.kind))}
					{node.found === false && <span className="cmap-tag unknown">Not found</span>}
				</p>
				{changes.length > 0 && <ul className="cmap-conditions">{changes.map((c, i) => <li key={i}>{c.label}</li>)}</ul>}
				{links.length > 0 && <><h3 className="cmap-group">Links</h3><Links edges={links} byId={byId} onSelect={onSelect} /></>}
				{items.length === 0
					? <p className="cmap-meta">No consequence is listed for this object. That is not the same as no effect: check what was not established.</p>
					: <Consequences items={items} evidence={evidence} />}
			</>
		);
	}

	if (map.status === 'not_mapped') {
		return (
			<>
				<h2>Check by hand</h2>
				<p className="cmap-meta">The map could not analyse this statement, so it has nothing to rank.</p>
			</>
		);
	}
	const first = firstToCheck(map.consequences);
	return (
		<>
			<h2>Check first</h2>
			{first.length === 0
				? <p className="cmap-meta">Nothing inspected was found to stop the statement, break an object or change rows.
					That covers only what was read. See what was not established.</p>
				: <CheckFirst items={first} byId={byId} onSelect={onSelect} />}
			<p className="cmap-meta">Select an object or a link on the map to see its evidence.</p>
		</>
	);
}

export function Unknowns({ gaps, checks }: { gaps: MapGap[]; checks: MapCheck[] }) {
	const area = (item: MapGap | MapCheck) =>
		<b>{capital(words(item.area))}{item.table ? <> · <span className="mono">{item.table}</span></> : null}</b>;
	const tag = (status: string) =>
		<span className={'cmap-tag' + (status === 'confirmed' || status === 'not_found' ? '' : ' unknown')}>{STATUS[status] ?? words(status)}</span>;
	return (
		<Card title={`Not established (${gaps.length})`} description="What the map could not show, why it matters and how to close it.">
			<div className="cmap-sheet">
			<ul className="cmap-register">
				{gaps.map((gap, i) => (
					<li key={i}>
						{tag(gap.status)}
						<div>
							{area(gap)}
							<p>{gap.reason}</p>
							<p className="cmap-meta">Why it matters: {gap.why}</p>
							{gap.next && <p className="cmap-meta">To close it: {gap.next}</p>}
						</div>
					</li>
				))}
			</ul>
			{checks.length > 0 && (
				<details className="cmap-checks">
					<summary>Everything that was checked ({checks.length})</summary>
					<ul className="cmap-register">
						{checks.map((check, i) => <li key={i}>{tag(check.status)}<div>{area(check)}<p>{check.detail}</p></div></li>)}
					</ul>
				</details>
			)}
			</div>
		</Card>
	);
}
