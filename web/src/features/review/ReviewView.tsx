// SQL review, top to bottom: the verdict, the SQL, what was checked, the findings and the
// statements; beside them, the optional database evidence settings.
import { FeatureIcon } from '../../shared/FeatureIcon';
import { targetName } from '../../api/connector';
import { PUBLIC_DEMO } from '../../shared/environment';
import { ConnectionPanel } from '../connection/ConnectionPanel';
import { useConnectionContext } from '../connection/ConnectionContext';
import { usableDatabase } from '../connection/connectionState';
import { ResultBody, ResultHead, Terms } from './Results';
import type { FocusRequest } from './StatementList';
import { SqlEditor } from './SqlEditor';
import { reviewContext, type ReviewStore } from './useReview';

export function ReviewView({ review, editorRef, settingsOpen, setSettingsOpen, focus, expandStatements, onMap, onManage, onClear }: {
	review: ReviewStore;
	focus: FocusRequest | null;
	expandStatements: boolean;
	editorRef: React.Ref<HTMLTextAreaElement>;
	settingsOpen: boolean;
	setSettingsOpen: (open: boolean) => void;
	onMap?: (statement: number) => void;
	onManage: () => void;
	onClear: () => void;
}) {
	const { state } = useConnectionContext();
	const run = () => void review.start(review.sql);
	const database = usableDatabase(state);
	const stale = review.reviewed !== null
		&& (review.reviewed.sql !== review.sql || review.reviewed.context !== reviewContext(state));
	const note = PUBLIC_DEMO ? 'Static analysis · online demo'
		: state.target ? 'Through the connector: ' + targetName(state.target) + (database ? ' · ' + database : '')
			: database ? 'With evidence from ' + database : state.verified ? 'Connected · no database chosen' : 'Static analysis';

	return (
		<section className="view workspace" aria-labelledby="reviewTitle">
			<header className="page-head">
				<div>
					<h1 id="reviewTitle"><FeatureIcon name="review" />SQL review</h1>
					<p>{PUBLIC_DEMO ? 'Paste SQL and review it. The online demo analyses the SQL text only.'
						: 'Paste the SQL from a ticket. It is analysed, never executed. A database connection is optional.'}</p>
				</div>
			</header>

			<div className="review-grid">
				<div className="review-main">
					<ResultHead run={review.run} reviewed={review.reviewed} stale={stale} onRetry={run} />
					<SqlEditor value={review.sql} onChange={review.setSql} onRun={run} running={review.run.status === 'running'}
						note={note} textareaRef={editorRef} onClear={onClear} />
					<ResultBody run={review.run} reviewed={review.reviewed} focus={focus} expandStatements={expandStatements} onMap={onMap} />
				</div>
				<aside className="review-rail" aria-label="Review settings">
					{PUBLIC_DEMO
						? <p className="panel demo-note">Paste up to 16 MySQL statements, up to 64 KiB. Database evidence is
							available in the downloaded application.</p>
						: <ConnectionPanel open={settingsOpen} onToggle={setSettingsOpen} onManage={onManage} />}
					<Terms />
				</aside>
			</div>
		</section>
	);
}
