// Saved company connections. In the Windows application: list, add, edit, duplicate,
// remove, test and choose them, with a login saved only on request. In a browser the
// local connector's Console approves targets, so its pairing panel is shown instead.
import { useCallback, useEffect, useRef, useState } from 'react';
import * as connector from '../../api/connector';
import { loginName, needsPassword, targetName, type Connection, type Connections, type TestResult } from '../../api/connector';
import { RequestError, errorText } from '../../api/http';
import { CONNECTOR_ERROR_MESSAGES } from '../../api/messages';
import { DESKTOP } from '../../shared/environment';
import { StatusLine } from '../../shared/StatusLine';
import { status, type Status } from '../../shared/status';
import { useConnectionContext } from '../connection/ConnectionContext';
import { ConnectorPanel } from '../connection/ConnectorPanel';
import { MAX_CA_BUNDLE_BYTES } from '../connection/useConnection';
import {
	checkForm, destinationChanged, emptyForm, ENVIRONMENTS, formOf, type ConnectionForm, type FormErrors,
} from './connectionForm';
import { STAGE_NAMES, STAGE_STATES, testAdvice, testHeadline, testTime } from './testText';
import { AccessProfiles } from './AccessProfiles';
import { Card } from '../../shared/Card';
import type { Confirm } from './useConfirm';

const DECISION_POLL_MS = 700;
const TRUST_NAMES: Record<string, string> = {
	system: 'Windows certificate store', bundle: 'CA bundle file', configured: 'Connector CA bundle (CONNECTOR_TLS_CA)',
	unknown: 'Unknown trust setting',
};
const STATES: Record<string, string> = {
	approved: 'Approved', pending: 'Not approved', revoked: 'Revoked', needs_reapproval: 'Addresses changed',
};
const LOGINS: Record<string, string> = {
	none: 'Asked for each time', saved: 'Saved in Windows Credential Manager', unusable: 'Saved login cannot be used. Save it again.',
};

export interface Guard { dirty: boolean }

export function CompanyConnector({ confirm, guard }: { confirm: Confirm; guard: React.RefObject<Guard> }) {
	if (!DESKTOP) {
		return (
			<Card title="Local connector" description="In a browser, the local connector on this computer approves targets and receives the login
				with each request. Saved logins, editing and connection tests are part of the Windows application.">
				<ConnectorPanel />
			</Card>
		);
	}
	return <DesktopConnections confirm={confirm} guard={guard} />;
}

type Editing = { existing: Connection | null; start: ConnectionForm };

function DesktopConnections({ confirm, guard }: { confirm: Confirm; guard: React.RefObject<Guard> }) {
	const { state: s, actions } = useConnectionContext();
	const [data, setData] = useState<Connections | null>(null);
	const [editing, setEditing] = useState<Editing | null>(null);
	const [message, setMessage] = useState<Status>(status(''));
	const [busy, setBusy] = useState<string | null>(null);
	const [testing, setTesting] = useState<string | null>(null); // asks for a login first
	const token = s.sessionToken;

	const failed = useCallback((error: unknown, fallback: string) => {
		if (error instanceof RequestError && error.status === 401) void actions.reconnect();
		setMessage(status(errorText(error, fallback), 'error'));
	}, [actions]);

	// The list here and the one reviews choose from are read together.
	const reload = useCallback(async () => {
		const now = actions.read().sessionToken;
		if (!now) return;
		try {
			setData(await connector.listConnections(now));
			await actions.loadTargets();
		} catch (error) {
			failed(error, 'The saved connections could not be read.');
		}
	}, [actions, failed]);
	useEffect(() => { void reload(); }, [reload, token]);

	const run = async (name: string, work: (token: string) => Promise<void>, fallback: string) => {
		const now = actions.read().sessionToken;
		if (!now) return;
		setBusy(name);
		try { await work(now); } catch (error) { failed(error, fallback); } finally { setBusy(null); }
		await reload();
	};

	const remove = (c: Connection) => run('remove', async () => {
		setMessage(status('Answer the Windows confirmation box. It may be behind this window.'));
		await actions.removeTarget(c.target_id);
		const outcome = actions.read().requestStatus;
		setMessage(outcome);
	}, 'The connection was not removed.');

	const reapprove = (c: Connection) => run('reapprove', async () => {
		setMessage(status('Answer the Windows confirmation box. It may be behind this window.'));
		await actions.reapproveTarget(c.target_id);
		setMessage(actions.read().requestStatus);
	}, 'The new addresses were not approved.');

	const test = (c: Connection, login: { username: string; password: string; saved?: boolean }) => {
		setTesting(null);
		void run('test:' + c.target_id, async now => {
			setMessage(status('Testing ' + targetName(c) + '…'));
			const result = await connector.testConnection(now, c.target_id, login);
			setMessage(status(targetName(c) + ': ' + testHeadline(result), result.ok ? 'success' : 'error'));
		}, 'The connection test did not run.');
	};

	const forget = async (c: Connection) => {
		if (!await confirm({ title: 'Delete the saved password?', text: 'The saved login for ' + targetName(c) + ' is removed from Windows Credential Manager. The connection stays.', action: 'Delete password' })) return;
		void run('forget', async now => {
			await connector.forgetCredential(now, c.target_id);
			setMessage(status('Saved password deleted.', 'success'));
		}, 'The saved password was not deleted.');
	};

	const makeDefault = (targetId: string) => void run('default', async now => {
		await connector.setDefaultConnection(now, targetId);
		setMessage(status(targetId ? 'Reviews will start on this connection.' : 'Reviews will start on Local.', 'success'));
	}, 'The default was not changed.');

	const open = async (next: Editing) => {
		if (guard.current.dirty && !await confirm(DISCARD)) return;
		setMessage(status(''));
		setEditing(next);
	};
	const close = () => { guard.current.dirty = false; setEditing(null); };

	if (!token || !data) {
		return (
			<>
				<StatusLine value={s.sessionStatus} />
				<StatusLine value={message} />
				<button type="button" className="btn btn-secondary" disabled={s.pairing} aria-busy={s.pairing}
					onClick={() => void (token ? reload() : actions.reconnect())}>Reconnect</button>
			</>
		);
	}

	if (editing) {
		return <Form key={editing.existing?.target_id ?? 'new'} editing={editing} data={data} confirm={confirm} guard={guard}
			onClose={close} onDone={async text => { close(); setMessage(text); await reload(); }} />;
	}

	return (
		<Card title={'Connections (' + data.connections.length + ')'}
			description="Every connection uses verified TLS. Adding, moving or removing one is approved in a Windows box. Connections stay on this computer and are not shared."
			actions={<>
				{data.connections.some(c => c.default) && <button type="button" className="btn btn-secondary" disabled={busy !== null}
					onClick={() => makeDefault('')}>Start reviews on Local</button>}
				<button type="button" className="btn btn-primary" onClick={() => void open({ existing: null, start: { ...emptyForm(), trust: 'system' } })}>Add connection</button>
			</>}>
			{!data.profilesReadable && <p className="warning-line" role="alert">{CONNECTOR_ERROR_MESSAGES.connection_profiles_unavailable}</p>}
			{!data.settingsReadable && <p className="warning-line" role="alert">{CONNECTOR_ERROR_MESSAGES.profiles_unreadable}</p>}
			<StatusLine value={message} />
			{data.connections.length === 0 && (
				<div className="empty-state">
					<h3>No company connections</h3>
					<p>Add the host name and port your database team gave you, and how its certificate is trusted.
						Local Mode (MySQL on this computer) needs no connection here.</p>
				</div>
			)}
			<ul className="connections" aria-label="Saved company connections">
				{data.connections.map(c => {
					const inUse = s.target?.target_id === c.target_id;
					const approved = c.approval_state === 'approved';
					const working = busy === 'test:' + c.target_id;
					// The server's addresses no longer match the approved ones.
					const moved = c.approval_state === 'needs_reapproval' || c.last_test?.code === 'dns_identity_mismatch'
						|| (inUse && s.reapprovable);
					return (
						<li key={c.target_id}>
							<div className="connection-head">
								<div className="connection-name">
									<h3>{targetName(c)}</h3>
									{c.environment && <span className="tag">{c.environment}</span>}
									{inUse && <span className="tag tag-on">In use</span>}
									{c.default && <span className="tag">Default</span>}
								</div>
								<p className="mono">{c.host}:{c.port}</p>
								<p className="hint-text">{STATES[c.approval_state] ?? c.approval_state} · {c.last_test
									? 'Last test ' + (c.last_test.ok ? 'succeeded' : 'failed') + ', ' + testTime(c.last_test) : 'Not tested'}</p>
							</div>
							<div className="row connection-actions">
								<button type="button" className="btn btn-secondary btn-sm" disabled={!approved || inUse}
									onClick={() => { actions.selectTarget(c.target_id); setMessage(status('Reviews now use ' + targetName(c) + '.', 'success')); }}>Use</button>
								<button type="button" className="btn btn-secondary btn-sm" disabled={!approved || busy !== null} aria-busy={working}
									onClick={() => c.saved_login === 'saved' ? test(c, { username: '', password: '', saved: true })
										: !needsPassword(c) ? test(c, { username: loginName(c), password: '' })
											: setTesting(testing === c.target_id ? null : c.target_id)}>Test</button>
								{moved && <button type="button" className="btn btn-secondary btn-sm" disabled={busy !== null || s.requestBusy}
									onClick={() => void reapprove(c)}>Approve new addresses</button>}
								<button type="button" className="btn btn-quiet btn-sm" onClick={() => void open({ existing: c, start: formOf(c) })}>Edit</button>
								<button type="button" className="btn btn-quiet btn-sm"
									onClick={() => void open({ existing: null, start: { ...formOf(c), name: (targetName(c) + ' copy').slice(0, 64), username: c.username } })}>Duplicate</button>
								<button type="button" className="btn btn-quiet btn-sm" disabled={busy !== null || s.requestBusy}
									aria-label={'Remove ' + targetName(c)} onClick={() => void remove(c)}>Remove</button>
							</div>
							{testing === c.target_id && <TestLogin username={loginName(c)} onCancel={() => setTesting(null)} onTest={login => test(c, login)} />}
							{approved && data.profilesReadable && <AccessProfiles connection={c} token={token} confirm={confirm}
								onDone={async text => { setMessage(text); await reload(); }} />}
							<details className="connection-details">
								<summary>Details and last test</summary>
								<dl className="facts">
									<div><dt>Login</dt><dd>{c.username || 'No username set'} · {LOGINS[c.saved_login]}</dd></div>
									<div><dt>Default database</dt><dd>{c.database || 'None'}</dd></div>
									<div><dt>Certificate trust</dt><dd>{TRUST_NAMES[c.trust]}</dd></div>
									<div><dt>Approved addresses</dt><dd className="mono">{c.addresses.join(', ') || 'None'}</dd></div>
									<div><dt>Timeout</dt><dd>{c.connect_timeout} seconds</dd></div>
								</dl>
								{c.last_test && <TestReport result={c.last_test} />}
								<div className="row">
									{!c.default && approved && <button type="button" className="btn btn-quiet btn-sm" disabled={busy !== null}
										onClick={() => makeDefault(c.target_id)}>Make default</button>}
									{c.saved_login !== 'none' && <button type="button" className="btn btn-quiet btn-sm" disabled={busy !== null}
										onClick={() => void forget(c)}>Delete saved password</button>}
								</div>
							</details>
						</li>
					);
				})}
			</ul>
		</Card>
	);
}

const DISCARD = { title: 'Discard unsaved changes?', text: 'The changes to this connection have not been saved.', action: 'Discard' };

function TestReport({ result }: { result: TestResult }) {
	return (
		<div className="test-report">
			<p><strong>{testHeadline(result)}</strong> <span className="hint-text">{testTime(result)}</span></p>
			<ol>
				{result.stages.map(stage => (
					<li key={stage.stage} data-state={stage.status}>
						<span>{STAGE_NAMES[stage.stage] ?? stage.stage}</span><span>{STAGE_STATES[stage.status] ?? stage.status}</span>
					</li>
				))}
			</ol>
			<p className="hint-text">{testAdvice(result)}</p>
		</div>
	);
}

function TestLogin({ username: initial, onTest, onCancel }: {
	username: string; onTest: (login: { username: string; password: string }) => void; onCancel: () => void;
}) {
	const [username, setUsername] = useState(initial);
	const [password, setPassword] = useState('');
	return (
		<form className="test-login" aria-label="Login for the connection test"
			onSubmit={e => { e.preventDefault(); onTest({ username, password }); setPassword(''); }}>
			<label className="field"><span>Username</span>
				<input value={username} autoFocus={!initial} autoComplete="off" spellCheck={false} onChange={e => setUsername(e.target.value)} /></label>
			<label className="field"><span>Password</span>
				<input type="password" value={password} autoFocus={!!initial} autoComplete="new-password" onChange={e => setPassword(e.target.value)} /></label>
			<div className="row">
				<button type="submit" className="btn btn-secondary" disabled={!username || !password}>Sign in and test</button>
				<button type="button" className="btn btn-quiet" onClick={onCancel}>Cancel</button>
			</div>
		</form>
	);
}

function Form({ editing, data, confirm, guard, onClose, onDone }: {
	editing: Editing; data: Connections; confirm: Confirm; guard: React.RefObject<Guard>;
	onClose: () => void; onDone: (message: Status) => Promise<void>;
}) {
	const { actions } = useConnectionContext();
	const [existing, setExisting] = useState(editing.existing);
	const [form, setForm] = useState(editing.start);
	const [errors, setErrors] = useState<FormErrors>({});
	const [message, setMessage] = useState<Status>(status(''));
	const [saving, setSaving] = useState(false);
	const [reveal, setReveal] = useState(false);
	const alive = useRef(true);
	const leftover = useRef(false); // the old saved password could not be deleted
	useEffect(() => { alive.current = true; return () => { alive.current = false; guard.current.dirty = false; }; }, [guard]);

	const set = (change: Partial<ConnectionForm>) => {
		guard.current.dirty = true;
		setForm(now => ({ ...now, ...change }));
		setMessage(status(''));
		setErrors(now => Object.fromEntries(Object.entries(now).filter(([key]) => !(key in change))));
	};
	const cancel = async () => {
		if (guard.current.dirty && !await confirm(DISCARD)) return;
		onClose();
	};

	// The Windows box answers; the page waits.
	const approved = async (token: string, action: 'add' | 'edit', body: connector.DesktopChange): Promise<string | null> => {
		const requestId = await connector.askDesktop(token, action, body);
		setMessage(status('Answer the Windows confirmation box. It may be behind this window.'));
		while (alive.current) {
			await new Promise(resolve => window.setTimeout(resolve, DECISION_POLL_MS));
			const decision = await connector.desktopDecision(token, requestId);
			if (decision.status === 'awaiting_approval') continue;
			if (decision.status === 'approved') {
				leftover.current = decision.warning === 'secure_store_delete_failed';
				return String(decision.target_id);
			}
			if (decision.status === 'declined') return null;
			const code = typeof decision.error_code === 'string' ? decision.error_code : '';
			throw new RequestError(CONNECTOR_ERROR_MESSAGES[code] ?? 'The request did not complete.');
		}
		return null;
	};

	const save = async (event: React.FormEvent) => {
		event.preventDefault();
		const found = checkForm(form, existing);
		setErrors(found);
		if (Object.keys(found).length) { setMessage(status('Correct the marked fields.', 'error')); return; }
		const token = actions.read().sessionToken;
		if (!token) { setMessage(status('The company connector is not connected.', 'error')); return; }
		setSaving(true);
		setMessage(status('Saving…'));
		let targetId = existing?.target_id ?? '';
		let moved = false;
		try {
			if (!existing || destinationChanged(form, existing)) {
				const destination: connector.TargetRequestBody = { display_name: form.name.trim(), host: form.host.trim(), port: Number(form.port), trust: form.trust };
				if (form.trust === 'bundle' && form.caFile) {
					if (form.caFile.size > MAX_CA_BUNDLE_BYTES) throw new RequestError(CONNECTOR_ERROR_MESSAGES.ca_bundle_too_large!);
					destination.ca_pem = await form.caFile.text();
				}
				const id = await approved(token, existing ? 'edit' : 'add', existing ? { ...destination, target_id: existing.target_id } : destination);
				if (!id) { setMessage(status('Cancelled. Nothing was changed.')); return; }
				targetId = id;
				moved = true;
			}
			const { loginDropped } = await connector.saveProfile(token, {
				target_id: targetId, display_name: form.name.trim(), environment: form.environment,
				username: form.username.trim(), database: form.database.trim(), connect_timeout: Number(form.timeout),
			});
			const store = data.secureStore && form.remember && form.password !== '';
			if (store) await connector.saveCredential(token, targetId, form);
			const lost = !store && (loginDropped || (moved && existing?.saved_login === 'saved'));
			await onDone(leftover.current
				? status('Connection saved, but the old saved password could not be deleted. Restart the application to delete it.', 'error')
				: status('Connection saved.' + (lost ? ' The earlier saved password no longer applies and was deleted.' : ''), 'success'));
		} catch (error) {
			const text = errorText(error, 'The connection was not saved.');
			if (moved) {
				// The server is approved, the rest is not saved: keep editing that connection.
				const list = await connector.listConnections(token).catch(() => null);
				const now = list?.connections.find(c => c.target_id === targetId);
				if (now) { setExisting(now); setForm(typed => ({ ...typed, caFile: null })); } // the bundle is stored already
				setMessage(status('The server was approved, but not everything was saved. ' + text, 'error'));
			} else setMessage(status(text, 'error'));
		} finally {
			setSaving(false);
		}
	};

	const field = (name: keyof ConnectionForm) => ({
		'aria-invalid': errors[name] ? true : undefined,
		'aria-describedby': errors[name] ? 'error-' + name : undefined,
	});
	const problem = (name: keyof ConnectionForm) => errors[name] && <small className="field-error" id={'error-' + name}>{errors[name]}</small>;

	return (
		<form className="connection-form" aria-labelledby="connectionFormTitle" onSubmit={e => void save(e)} noValidate>
			<h3 id="connectionFormTitle">{existing ? 'Edit ' + targetName(existing) : 'Add a connection'}</h3>
			<p className="hint-text">{existing
				? 'Changing the host, port or certificate trust asks for approval again and deletes the saved password.'
				: 'One saved connection per host and port. Nothing is saved until you approve the server in the Windows box.'}</p>
			<fieldset disabled={saving}>
				<legend>Server</legend>
				<div className="fields">
					<label className="field"><span>Connection name</span>
						<input value={form.name} maxLength={64} autoComplete="off" autoFocus {...field('name')} onChange={e => set({ name: e.target.value })} />{problem('name')}</label>
					<label className="field"><span>Environment</span>
						<select value={form.environment} onChange={e => set({ environment: e.target.value })}>
							{ENVIRONMENTS.map(value => <option key={value} value={value}>{value || 'Not set'}</option>)}
						</select></label>
					<label className="field"><span>Host name</span>
						<input value={form.host} autoComplete="off" spellCheck={false} placeholder="db.example.com" {...field('host')} onChange={e => set({ host: e.target.value })} />{problem('host')}</label>
					<label className="field"><span>Port</span>
						<input type="number" min={1} max={65535} inputMode="numeric" value={form.port} {...field('port')} onChange={e => set({ port: e.target.value })} />{problem('port')}</label>
					<label className="field field-wide"><span>Certificate trust (TLS with host name verification is always on)</span>
						<select value={form.trust} onChange={e => set({ trust: e.target.value })}>
							<option value="system">{TRUST_NAMES.system}</option>
							<option value="bundle">{TRUST_NAMES.bundle}</option>
							{data.configuredCa && <option value="configured">{TRUST_NAMES.configured}</option>}
						</select></label>
					{form.trust === 'bundle' && (
						<label className="field field-wide"><span>CA bundle (PEM certificates only, up to 256 KiB)</span>
							<input type="file" accept=".pem,.crt,.cer" {...field('caFile')} onChange={e => set({ caFile: e.target.files?.[0] ?? null })} />
							{existing?.trust === 'bundle' && !form.caFile && <small className="hint-text">The current bundle is kept unless you choose another.</small>}
							{problem('caFile')}</label>
					)}
				</div>
			</fieldset>
			<fieldset disabled={saving}>
				<legend>Login</legend>
				<p className="hint-text">Use an account with only the privileges reviews need (see the documentation). This is the direct,
					MySQL password login. SSH tunnels, AWS IAM, Microsoft Entra and client certificates are added as connection profiles after saving.</p>
				<div className="fields">
					<label className="field"><span>Username</span>
						<input value={form.username} maxLength={128} autoComplete="off" spellCheck={false} {...field('username')} onChange={e => set({ username: e.target.value })} />{problem('username')}</label>
					{data.secureStore && (
						<div className="field"><span id="passwordLabel">{existing?.saved_login === 'saved' ? 'Replace saved password' : 'Password'}</span>
							<span className="reveal">
								<input type={reveal ? 'text' : 'password'} aria-labelledby="passwordLabel" value={form.password} maxLength={512}
									autoComplete="new-password" spellCheck={false} disabled={!form.remember} {...field('password')} onChange={e => set({ password: e.target.value })} />
								<button type="button" className="btn btn-quiet btn-sm" aria-pressed={reveal} disabled={!form.remember} onClick={() => setReveal(!reveal)}>{reveal ? 'Hide' : 'Show'}</button>
							</span>
							{problem('password')}</div>
					)}
				</div>
				{data.secureStore
					? <label className="check"><input type="checkbox" checked={form.remember}
						onChange={e => set({ remember: e.target.checked, ...(e.target.checked ? {} : { password: '' }) })} />
						<span>Save the password on this computer<small>Kept in Windows Credential Manager. Other programs running as your Windows user can read it.</small></span></label>
					: <p className="hint-text">{CONNECTOR_ERROR_MESSAGES.secure_store_unavailable}</p>}
			</fieldset>
			<details className="advanced">
				<summary>Advanced</summary>
				<fieldset disabled={saving}>
					<legend className="visually-hidden">Advanced</legend>
					<div className="fields">
						<label className="field"><span>Default database</span>
							<input value={form.database} maxLength={64} autoComplete="off" spellCheck={false} onChange={e => set({ database: e.target.value })} />
							<small className="hint-text">Chosen after discovery, if the login can see it.</small></label>
						<label className="field"><span>Connection and read timeout (seconds)</span>
							<input type="number" min={3} max={30} inputMode="numeric" value={form.timeout} {...field('timeout')} onChange={e => set({ timeout: e.target.value })} />{problem('timeout')}</label>
					</div>
				</fieldset>
			</details>
			<div className="row form-actions">
				<StatusLine value={message} />
				<button type="button" className="btn btn-quiet" disabled={saving} onClick={() => void cancel()}>Cancel</button>
				<button type="submit" className="btn btn-primary" disabled={saving} aria-busy={saving}>Save</button>
			</div>
		</form>
	);
}
