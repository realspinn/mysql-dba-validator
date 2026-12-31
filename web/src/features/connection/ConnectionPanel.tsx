// Database evidence settings: where (Local or an approved company target), the MySQL
// login, and a database chosen from the discovered list. Never shown in the online demo.
import Select, { type SelectProps } from '@cloudscape-design/components/select';
import { needsPassword, targetName } from '../../api/connector';
import { DESKTOP, LOCAL_HOST, LOCAL_PORT } from '../../shared/environment';
import { ConnectorPanel } from './ConnectorPanel';
import { useConnectionContext } from './ConnectionContext';
import { StatusLine } from '../../shared/StatusLine';
import { loginReady } from './connectionState';

const LOCAL_OPTION: SelectProps.Option = { label: 'Local (this machine)', value: '', description: `${LOCAL_HOST}:${LOCAL_PORT}` };

export function ConnectionPanel({ open, onToggle, onManage }: { open: boolean; onToggle: (open: boolean) => void; onManage: () => void }) {
	const { state: s, actions } = useConnectionContext();
	const busy = s.busy !== null;
	const targetOptions: SelectProps.Option[] = [LOCAL_OPTION, ...s.targets.map(t => ({
		label: targetName(t), value: t.target_id, description: `${t.host}:${t.port}`,
	}))];
	const databases = s.databases ?? [];
	const databaseOptions = databases.map(name => ({ label: name, value: name }));
	// Always says which connector and server are in use, also while the panel is closed.
	const active = s.target ? `Company: ${targetName(s.target)} (${s.target.host}:${s.target.port})` : `Local (${LOCAL_HOST}:${LOCAL_PORT})`;
	const summary = active + ' · ' + (s.verified ? (s.database ? 'database ' + s.database : 'connected') : 'not connected');

	return (
		<details className="panel connection" open={open} onToggle={e => onToggle(e.currentTarget.open)}>
			<summary>
				<span className="summary-title">Database evidence</span>
				<span className="summary-meta">{summary}</span>
			</summary>
			<div className="connection-body">
				<div className="fields">
					<div className="field field-wide">
						<span id="targetLabel">Target</span>
						<Select ariaLabelledby="targetLabel" options={targetOptions}
							selectedOption={s.target ? targetOptions.find(o => o.value === s.target!.target_id) ?? null : LOCAL_OPTION}
							onChange={e => actions.selectTarget(e.detail.selectedOption.value ?? '')} expandToViewport />
						<p className="hint-text">{DESKTOP
							? 'Local uses MySQL on this computer. Company connections you add below appear here once approved.'
							: 'Local uses MySQL on this computer. Approved company targets appear here after you pair the local connector.'}</p>
					</div>
					<label className="field">
						<span>Username</span>
						<input value={s.username} autoComplete="off" spellCheck={false}
							onChange={e => actions.setLogin({ username: e.target.value })} />
					</label>
					{needsPassword(s.target) && <label className="field">
						<span>Password</span>
						<input type="password" value={s.password} autoComplete="new-password"
							placeholder={s.savedLogin ? 'Saved on this computer' : undefined}
							onChange={e => actions.setLogin({ password: e.target.value })} />
					</label>}
				</div>
				<div className="row">
					<button type="button" className="btn btn-secondary" onClick={() => void actions.connect()}
						disabled={!loginReady(s) || busy} aria-busy={busy}>
						{busy ? (s.busy === 'testing' ? 'Testing…' : 'Discovering…') : s.target ? 'Discover databases' : s.verified ? 'Reconnect' : 'Connect'}
					</button>
					{(s.verified || s.password !== '' || s.savedLogin) && <button type="button" className="btn btn-quiet" disabled={busy}
						onClick={actions.disconnect}>Disconnect</button>}
					<StatusLine value={s.connectionStatus} />
				</div>
				<div className="field">
					<span id="dbLabel">Database</span>
					<Select ariaLabelledby="dbLabel" options={databaseOptions}
						selectedOption={s.database ? { label: s.database, value: s.database } : null}
						onChange={e => actions.selectDatabase(e.detail.selectedOption.value ?? null)}
						disabled={!s.verified && s.busy !== 'discovering'}
						placeholder={s.verified ? 'Choose a database' : 'Connect to list databases'}
						filteringType={databaseOptions.length > 7 ? 'auto' : 'none'}
						filteringPlaceholder="Filter databases" filteringAriaLabel="Filter databases"
						statusType={s.busy === 'discovering' ? 'loading' : 'finished'} loadingText="Listing databases"
						empty="No databases are visible to this login" expandToViewport />
					{s.verified && !s.listComplete && (
						<p className="warning-line" role="alert">Database list is limited. Not all visible databases are shown.</p>
					)}
					<p className="hint-text">Needed only for EXPLAIN and metadata evidence. Each validation uses a fresh database
						connection; the login is sent with each request{DESKTOP ? ' and is saved only if you choose that in Settings.' : ' and never saved.'}</p>
				</div>
				{DESKTOP ? <p className="hint-text"><button type="button" className="btn btn-quiet btn-sm" onClick={onManage}>Manage company connections in Settings</button></p>
					: <ConnectorPanel />}
			</div>
		</details>
	);
}
