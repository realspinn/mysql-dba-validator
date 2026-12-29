// Company targets through the connector: the saved connections and a request to add or
// re-approve one. In a browser the Console's pairing and one-time codes apply. The desktop
// window connects by itself and a Windows confirmation box approves each change.
import { useState } from 'react';
import { CONNECTOR_URL, targetName } from '../../api/connector';
import { DESKTOP } from '../../shared/environment';
import { useConnectionContext } from './ConnectionContext';
import { StatusLine } from '../../shared/StatusLine';

const TRUST_OPTIONS = [
	['configured', 'Connector CA bundle (--tls-ca)'],
	['bundle', 'CA bundle file'],
	['system', 'Windows certificate store (Windows only)'],
] as const;

const STATES: Record<string, string> = {
	approved: 'Approved', pending: 'Not approved', revoked: 'Revoked', needs_reapproval: 'Addresses changed',
};

export function ConnectorPanel() {
	const { state: s, actions } = useConnectionContext();
	const [pairingCode, setPairingCode] = useState('');
	const [approvalCode, setApprovalCode] = useState('');
	const [form, setForm] = useState({ name: '', host: '', port: '3306', trust: DESKTOP ? 'system' : 'configured' });
	const [caFile, setCaFile] = useState<File | null>(null);
	const paired = s.sessionToken !== null;

	const submitPairing = () => {
		const code = pairingCode;
		setPairingCode(''); // the code is used once and not kept
		void actions.pair(code);
	};
	const submitApproval = () => {
		const code = approvalCode;
		setApprovalCode('');
		void actions.confirmTarget(code);
	};

	return (
		<details className="subpanel" open={paired || undefined}>
			<summary>
				<span className="summary-title">{DESKTOP ? 'Company connections' : 'Company targets'}</span>
				<span className="summary-meta">{DESKTOP ? (paired ? s.savedTargets.length + ' saved' : 'Not connected')
					: paired ? 'Connector paired' : 'Through the local connector'}</span>
			</summary>
			<div className="subpanel-body">
				<p className="hint-text">{DESKTOP
					? 'Remote MySQL is reached over verified TLS, only for servers you approved. Your password is sent with each request and is not stored.'
					: `Remote MySQL is reached only through the local connector on this computer (${CONNECTOR_URL.replace('http://', '')}). Your login is sent with each request and is not stored.`}</p>
				{!paired && !DESKTOP && (
					<div className="fields">
						<label className="field field-wide">
							<span>Connector pairing code</span>
							<input type="password" value={pairingCode} autoComplete="off" spellCheck={false}
								placeholder="Paste the code printed by the local connector"
								onChange={e => setPairingCode(e.target.value)}
								onKeyDown={e => { if (e.key === 'Enter') submitPairing(); }} />
						</label>
					</div>
				)}
				<div className="row">
					{DESKTOP && !paired && <button type="button" className="btn btn-secondary" disabled={s.pairing}
						aria-busy={s.pairing} onClick={() => void actions.reconnect()}>Reconnect</button>}
					{!DESKTOP && !paired && <button type="button" className="btn btn-secondary" onClick={submitPairing}
						disabled={s.pairing} aria-busy={s.pairing}>Pair connector</button>}
					{paired && <button type="button" className="btn btn-secondary" onClick={() => void actions.loadTargets()}>Reload connections</button>}
					{paired && s.reapprovable && s.target && <button type="button" className="btn btn-secondary"
						disabled={s.requestBusy} onClick={() => void actions.requestTarget('reapprove')}>Request re-approval</button>}
					{!DESKTOP && paired && <button type="button" className="btn btn-quiet" onClick={() => void actions.unpair()}>Unpair</button>}
				</div>
				<StatusLine value={s.sessionStatus} />

				{DESKTOP && paired && s.savedTargets.length > 0 && (
					<ul className="saved-connections" aria-label="Saved company connections">
						{s.savedTargets.map(t => (
							<li key={t.target_id}>
								<span><strong>{targetName(t)}</strong> {t.host}:{t.port} · {STATES[t.approval_state] ?? t.approval_state}
									{s.target?.target_id === t.target_id ? ' · in use' : ''}</span>
								<span className="row">
									{t.approval_state === 'approved' && s.target?.target_id !== t.target_id && <button type="button"
										className="btn btn-quiet" onClick={() => actions.selectTarget(t.target_id)}>Use</button>}
									<button type="button" className="btn btn-quiet" disabled={s.requestBusy}
										aria-label={'Remove ' + targetName(t)} onClick={() => void actions.removeTarget(t.target_id)}>Remove</button>
								</span>
							</li>
						))}
					</ul>
				)}

				{paired && (
					<div className="add-target" role="group" aria-labelledby="addTargetHeading">
						<h3 id="addTargetHeading">Add a remote connection</h3>
						<p className="hint-text">{DESKTOP
							? 'A Windows box shows the host, port, addresses and certificates. Nothing is added unless you click OK there. No password is sent with the request.'
							: 'The connector window shows your request with a one-time approval code. Check the host, port, addresses and certificates shown there before you enter the code. No password is sent with the request.'}</p>
						<div className="fields">
							<label className="field">
								<span>Connection name</span>
								<input value={form.name} maxLength={64} autoComplete="off" onChange={e => setForm({ ...form, name: e.target.value })} />
							</label>
							<label className="field">
								<span>Host name</span>
								<input value={form.host} autoComplete="off" spellCheck={false} placeholder="db.example.com"
									onChange={e => setForm({ ...form, host: e.target.value })} />
							</label>
							<label className="field">
								<span>Port</span>
								<input type="number" min={1} max={65535} inputMode="numeric" value={form.port}
									onChange={e => setForm({ ...form, port: e.target.value })} />
							</label>
							<label className="field">
								<span>Trusted certificates</span>
								<select value={form.trust} onChange={e => setForm({ ...form, trust: e.target.value })}>
									{TRUST_OPTIONS.filter(([value]) => !DESKTOP || value !== 'configured' || s.configuredCa).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
								</select>
							</label>
							{form.trust === 'bundle' && (
								<label className="field field-wide">
									<span>CA bundle (PEM certificates only, up to 256 KiB)</span>
									<input type="file" accept=".pem,.crt,.cer" onChange={e => setCaFile(e.target.files?.[0] ?? null)} />
								</label>
							)}
							{!DESKTOP && s.targetRequest && (
								<label className="field">
									<span>Approval code from the connector window</span>
									<input value={approvalCode} autoComplete="off" spellCheck={false} maxLength={16} placeholder="XXXX-XXXX"
										autoFocus onChange={e => setApprovalCode(e.target.value)}
										onKeyDown={e => { if (e.key === 'Enter') submitApproval(); }} />
								</label>
							)}
						</div>
						<div className="row">
							<button type="button" className="btn btn-secondary" disabled={s.requestBusy}
								onClick={() => void actions.requestTarget({ name: form.name, host: form.host, port: Number(form.port), trust: form.trust, caFile })}>
								{DESKTOP ? 'Add connection' : 'Request approval'}
							</button>
							{!DESKTOP && s.targetRequest && <button type="button" className="btn btn-primary" disabled={s.requestBusy}
								onClick={submitApproval}>Approve</button>}
						</div>
						<StatusLine value={s.requestStatus} />
					</div>
				)}
			</div>
		</details>
	);
}
