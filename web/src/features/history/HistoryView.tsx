// The reviews made in this window, newest first. Memory only: SQL is never stored.
import { FeatureIcon } from '../../shared/FeatureIcon';
import { useState } from 'react';
import { analysisModeLabel, reviewModel, riskClass, text } from '../review/reviewText';
import { HISTORY_LIMIT, type Reviewed, type ReviewStore } from '../review/useReview';
import type { Confirm } from '../settings/useConfirm';

const RISKS = ['All', 'CRITICAL', 'HIGH', 'MEDIUM', 'LOW'];

// The statement that set the risk: its type, the tables it names and how many others there are.
export function describe(entry: Reviewed): string {
	const statements = entry.result.statements ?? [];
	const top = reviewModel(entry.result).top?.s;
	if (!top) return 'No statements';
	const what = [top.statement_type, (top.tables ?? []).join(', ')].filter(Boolean).join(' · ');
	return statements.length > 1 ? `${what} (+${statements.length - 1})` : what;
}

export function HistoryTable({ entries, current, onOpen }: { entries: Reviewed[]; current: Reviewed | null; onOpen: (entry: Reviewed) => void }) {
	return (
		<div className="table-wrap">
			<table className="data-table history-table">
				<thead><tr>
					<th scope="col">Reviewed</th><th scope="col">Risk</th><th scope="col" className="num">Score</th>
					<th scope="col">Statements</th><th scope="col" className="opt">Confidence</th><th scope="col" className="opt">Analysis</th>
					<th scope="col" className="opt">Target</th><th scope="col"><span className="visually-hidden">Action</span></th>
				</tr></thead>
				<tbody>
					{entries.map((entry, i) => (
						<tr key={entry.at.getTime() + ':' + i} className={riskClass(entry.result.overall_risk_level) + (entry === current ? ' selected' : '')}>
							<td className="mono nowrap">{entry.at.toLocaleTimeString()}</td>
							<td><span className="pill">{text(entry.result.overall_risk_level)}</span></td>
							<td className="num mono">{text(entry.result.overall_score)}</td>
							<td className="mono">{describe(entry)}</td>
							<td className="opt">{text(entry.result.overall_confidence)}</td>
							<td className="opt">{analysisModeLabel(entry.result.analysis_mode)}</td>
							<td className="opt">{entry.target}</td>
							<td className="num"><button type="button" className="btn btn-secondary btn-sm" onClick={() => onOpen(entry)}>Open</button></td>
						</tr>
					))}
				</tbody>
			</table>
		</div>
	);
}

export function HistoryView({ review, confirm, onOpen, onStart }: {
	review: ReviewStore; confirm: Confirm; onOpen: (entry: Reviewed) => void; onStart: () => void;
}) {
	const [risk, setRisk] = useState('All');
	const [query, setQuery] = useState('');
	const needle = query.trim().toLowerCase();
	const entries = review.history.filter(e => (risk === 'All' || e.result.overall_risk_level === risk)
		&& (!needle || e.sql.toLowerCase().includes(needle) || e.target.toLowerCase().includes(needle)));
	const clear = async () => {
		if (await confirm({ title: 'Clear the review history?', text: 'The earlier reviews of this window are removed. The SQL in the editor stays.', action: 'Clear' }))
			review.clearHistory();
	};

	return (
		<section className="view history" aria-labelledby="historyTitle">
			<header className="page-head">
				<div>
					<h1 id="historyTitle"><FeatureIcon name="history" />History</h1>
					<p>The last {HISTORY_LIMIT} reviews of this window. Held in memory only: closing or reloading it removes them.</p>
				</div>
			</header>
			{review.history.length === 0 ? (
				<div className="panel empty-view">
					<h2>No reviews yet</h2>
					<p>A review appears here when it completes. Nothing is written to disk.</p>
					<button type="button" className="btn btn-primary" onClick={onStart}>New SQL review</button>
				</div>
			) : (
				<div className="panel">
					<div className="table-tools">
						<div className="segmented" role="group" aria-label="Filter by risk">
							{RISKS.map(r => <button key={r} type="button" aria-pressed={risk === r} onClick={() => setRisk(r)}>{r === 'All' ? r : r[0] + r.slice(1).toLowerCase()}</button>)}
						</div>
						<input type="search" aria-label="Search history" placeholder="Search SQL or target" value={query} onChange={e => setQuery(e.target.value)} />
						<button type="button" className="btn btn-quiet btn-sm" onClick={() => void clear()}>Clear history</button>
					</div>
					{entries.length ? <HistoryTable entries={entries} current={review.reviewed} onOpen={onOpen} />
						: <p className="table-empty">No review matches this filter.</p>}
				</div>
			)}
		</section>
	);
}
