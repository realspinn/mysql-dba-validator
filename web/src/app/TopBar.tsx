// The strip above every view: what a review would run against, and a new review.
import { targetName } from '../api/connector';
import type { ConnectionState } from '../features/connection/connectionState';
import { usableDatabase } from '../features/connection/connectionState';
import { LOCAL_HOST, LOCAL_PORT, PUBLIC_DEMO } from '../shared/environment';
import { FitText } from '../shared/FitText';
import { Icon } from '../shared/Icon';

export function TopBar({ state, menuOpen, onMenu, onNewReview }: {
	state: ConnectionState; menuOpen: boolean; onMenu: () => void; onNewReview: () => void;
}) {
	return (
		<header className="topbar">
			<button type="button" className="btn btn-secondary menu-toggle" aria-expanded={menuOpen} aria-controls="sidebar" onClick={onMenu}>
				<Icon name="menu" />Menu
			</button>
			<ContextBar state={state} />
			<button type="button" className="btn btn-primary new-review" onClick={onNewReview}><Icon name="plus" />New SQL review</button>
		</header>
	);
}

export function ContextBar({ state }: { state: ConnectionState }) {
	const database = usableDatabase(state);
	const login = state.verified ? 'Login verified' : state.busy ? 'Checking login'
		: state.connectionStatus.kind === 'error' ? 'Login failed' : 'No login';
	if (PUBLIC_DEMO) {
		return (
			<dl className="context" aria-label="Review context">
				<div className="cell-mode-demo"><dt>Mode</dt><dd><FitText text="Online demo" /></dd></div>
				<div><dt>Evidence</dt><dd className="muted">Static analysis only</dd></div>
			</dl>
		);
	}
	return (
		<dl className="context" aria-label="Review context">
			<div className="cell-mode"><dt>Mode</dt><dd><FitText text={state.target ? 'Company' : 'Local'} /></dd></div>
			<div className="cell-server"><dt>Server</dt><dd className="mono"><FitText text={state.target ? targetName(state.target) : `${LOCAL_HOST}:${LOCAL_PORT}`} /></dd></div>
			<div className="cell-login"><dt>Login</dt><dd data-state={state.verified ? 'verified' : state.connectionStatus.kind === 'error' ? 'failed' : ''}>{login}</dd></div>
			<div className="cell-database"><dt>Database</dt><dd className={database ? 'mono' : 'muted'}><FitText text={database ?? 'None'} /></dd></div>
		</dl>
	);
}
