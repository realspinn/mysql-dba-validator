// The connection profiles of one saved company server (Windows application): how it is
// reached and how the database login is proved. Adding or changing one is approved in a
// Windows box. SSH passwords and key passphrases are kept only until the app closes.
import { useState } from 'react';
import * as connector from '../../api/connector';
import { targetName, type AccessProfile, type Connection } from '../../api/connector';
import { RequestError, errorText } from '../../api/http';
import { CONNECTOR_ERROR_MESSAGES } from '../../api/messages';
import { StatusLine } from '../../shared/StatusLine';
import { status, type Status } from '../../shared/status';
import { accessForm, accessProblem, accessSettings, AUTH_NAMES, SSH_METHOD_NAMES, TRANSPORT_NAMES, type AccessForm } from './accessForm';
import type { Confirm } from './useConfirm';

const POLL_MS = 700;
const BUILT_IN = 'Direct connection with a MySQL password';

const describe = (p: AccessProfile) => (p.ssh ? 'SSH through ' + p.ssh.host : 'Direct') + ' · ' + AUTH_NAMES[p.auth]
	+ (p.client_cert_path ? ' · client certificate' : '');

export function AccessProfiles({ connection: c, token, confirm, onDone }: {
	connection: Connection; token: string; confirm: Confirm; onDone: (message: Status) => Promise<void>;
}) {
	const [editing, setEditing] = useState<{ profile: AccessProfile | null } | null>(null);
	const [busy, setBusy] = useState(false);
	const profiles = c.profiles ?? [];
	const current = connector.activeProfile(c);

	const run = async (work: () => Promise<string>, fallback: string) => {
		setBusy(true);
		try { await onDone(status(await work(), 'success')); }
		catch (error) { await onDone(status(errorText(error, fallback), 'error')); }
		finally { setBusy(false); }
	};
	const use = (profileId: string | null, name: string) => run(async () => {
		await connector.selectAccess(token, c.target_id, profileId);
		return targetName(c) + ' now uses: ' + name + '.';
	}, 'The profile was not switched.');
	const remove = async (p: AccessProfile) => {
		if (!await confirm({ title: 'Delete this profile?', text: p.name + ' is removed, with any login saved for it. The connection stays.', action: 'Delete profile' })) return;
		void run(async () => {
			await connector.deleteAccess(token, c.target_id, p.profile_id);
			return 'Profile deleted.';
		}, 'The profile was not deleted.');
	};

	return (
		<details className="connection-details">
			<summary>Connection profiles: {current ? current.name : BUILT_IN}</summary>
			{editing
				? <ProfileForm key={editing.profile?.profile_id ?? 'new'} connection={c} token={token} profile={editing.profile}
					onCancel={() => setEditing(null)} onSaved={async message => { setEditing(null); await onDone(message); }} />
				: <>
					<ul className="access-list" aria-label={'Connection profiles of ' + targetName(c)}>
						<li>
							<div><strong>Built in</strong><span className="hint-text">{BUILT_IN}</span></div>
							{!current ? <span className="tag tag-on">In use</span>
								: <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => void use(null, BUILT_IN)}>Use</button>}
						</li>
						{profiles.map(p => (
							<li key={p.profile_id}>
								<div><strong>{p.name}</strong><span className="hint-text">{describe(p)}</span>
									{p.ssh && <span className="hint-text mono">Host key {p.ssh.host_fingerprint}</span>}</div>
								<div className="row">
									{current?.profile_id === p.profile_id ? <span className="tag tag-on">In use</span>
										: <button type="button" className="btn btn-secondary btn-sm" disabled={busy} onClick={() => void use(p.profile_id, p.name)}>Use</button>}
									<button type="button" className="btn btn-quiet btn-sm" disabled={busy} onClick={() => setEditing({ profile: p })}>Edit</button>
									{current?.profile_id !== p.profile_id
										&& <button type="button" className="btn btn-quiet btn-sm" disabled={busy} onClick={() => void remove(p)}>Delete</button>}
								</div>
							</li>
						))}
					</ul>
					{current && <Secrets key={current.profile_id} connection={c} token={token} profile={current} onDone={onDone} />}
					<div className="row"><button type="button" className="btn btn-secondary btn-sm" onClick={() => setEditing({ profile: null })}>Add profile</button></div>
				</>}
		</details>
	);
}

// The passwords the profile in use may need. Sent once, held by the engine until the app closes.
function Secrets({ connection: c, token, profile, onDone }: {
	connection: Connection; token: string; profile: AccessProfile; onDone: (message: Status) => Promise<void>;
}) {
	const [ssh, setSsh] = useState('');
	const [clientKey, setClientKey] = useState('');
	const sshLabel = profile.ssh?.method === 'password' ? 'SSH password'
		: profile.ssh?.method === 'key' ? 'SSH key passphrase (only if the key is encrypted)' : null;
	if (!sshLabel && !profile.client_key_path) return null;
	const submit = async (event: React.FormEvent) => {
		event.preventDefault();
		try {
			await connector.sendSecrets(token, c.target_id, profile.profile_id, { ssh, client_key: clientKey });
			setSsh('');
			setClientKey('');
			await onDone(status('Kept until the application closes.', 'success'));
		} catch (error) {
			await onDone(status(errorText(error, 'It was not accepted.'), 'error'));
		}
	};
	return (
		<form className="test-login" aria-label="Passwords for this profile" onSubmit={e => void submit(e)}>
			{sshLabel && <label className="field"><span>{sshLabel}{profile.typed.includes('ssh') ? ' (entered)' : ''}</span>
				<input type="password" value={ssh} maxLength={512} autoComplete="new-password" onChange={e => setSsh(e.target.value)} /></label>}
			{profile.client_key_path && <label className="field"><span>Client key passphrase (only if encrypted){profile.typed.includes('client_key') ? ' (entered)' : ''}</span>
				<input type="password" value={clientKey} maxLength={512} autoComplete="new-password" onChange={e => setClientKey(e.target.value)} /></label>}
			<div className="row"><button type="submit" className="btn btn-secondary btn-sm" disabled={!ssh && !clientKey}>Keep until the app closes</button></div>
		</form>
	);
}

function ProfileForm({ connection: c, token, profile, onCancel, onSaved }: {
	connection: Connection; token: string; profile: AccessProfile | null;
	onCancel: () => void; onSaved: (message: Status) => Promise<void>;
}) {
	const [form, setForm] = useState<AccessForm>(() => accessForm(profile));
	const [message, setMessage] = useState<Status>(status(''));
	const [saving, setSaving] = useState(false);
	const [keys, setKeys] = useState<string[] | null>(null);
	const set = (change: Partial<AccessForm>) => { setForm(now => ({ ...now, ...change })); setMessage(status('')); };

	const loadKeys = async () => {
		try { setKeys(await connector.agentKeys(token)); }
		catch (error) { setMessage(status(errorText(error, 'The SSH agent could not be read.'), 'error')); }
	};

	const save = async (event: React.FormEvent) => {
		event.preventDefault();
		const problem = accessProblem(form);
		if (problem) { setMessage(status(problem, 'error')); return; }
		setSaving(true);
		try {
			const requestId = await connector.saveAccess(token, c.target_id, profile?.profile_id ?? null,
				accessSettings(form, profile?.timeout ?? null));
			setMessage(status('Answer the Windows confirmation box. It may be behind this window.'));
			for (;;) {
				await new Promise(resolve => window.setTimeout(resolve, POLL_MS));
				const decision = await connector.desktopDecision(token, requestId);
				if (decision.status === 'awaiting_approval') continue;
				if (decision.status === 'approved') break;
				if (decision.status === 'declined') { setMessage(status('Cancelled. Nothing was changed.')); return; }
				const code = typeof decision.error_code === 'string' ? decision.error_code : '';
				throw new RequestError(CONNECTOR_ERROR_MESSAGES[code] ?? 'The profile was not saved.');
			}
			await onSaved(status(profile ? 'Profile saved.' : 'Profile saved. Press Use to switch to it.', 'success'));
		} catch (error) {
			setMessage(status(errorText(error, 'The profile was not saved.'), 'error'));
		} finally {
			setSaving(false);
		}
	};

	const text = (label: string, name: keyof AccessForm, placeholder = '', wide = false) => (
		<label className={wide ? 'field field-wide' : 'field'}><span>{label}</span>
			<input value={form[name]} placeholder={placeholder} autoComplete="off" spellCheck={false} onChange={e => set({ [name]: e.target.value })} /></label>
	);
	const choose = (label: string, name: keyof AccessForm, names: Record<string, string>) => (
		<label className="field field-wide"><span>{label}</span>
			<select value={form[name]} onChange={e => set({ [name]: e.target.value })}>
				{Object.entries(names).map(([value, shown]) => <option key={value} value={value}>{shown}</option>)}
			</select></label>
	);

	return (
		<form className="connection-form" aria-label={profile ? 'Edit profile' : 'Add a profile'} onSubmit={e => void save(e)} noValidate>
			<fieldset disabled={saving}>
				<legend>1. How you reach the database</legend>
				<div className="fields">
					{text('Profile name', 'name', 'Bastion', true)}
					{choose('Connection method', 'transport', TRANSPORT_NAMES)}
					{form.transport === 'ssh' && <>
						{text('SSH server', 'sshHost', 'bastion.example.com')}
						{text('SSH port', 'sshPort')}
						{text('SSH user', 'sshUser')}
						<label className="field"><span>SSH sign-in</span>
							<select value={form.sshMethod} onChange={e => set({ sshMethod: e.target.value as AccessForm['sshMethod'] })}>
								{Object.entries(SSH_METHOD_NAMES).map(([value, shown]) => <option key={value} value={value}>{shown}</option>)}
							</select></label>
						{form.sshMethod === 'key' && <>
							{text('Private key file (full path)', 'keyPath', 'C:\\Users\\you\\.ssh\\id_ed25519', true)}
							{text('OpenSSH certificate file (optional)', 'certPath', '', true)}
						</>}
						{form.sshMethod === 'agent' && <>
							<label className="field field-wide"><span>Agent key</span>
								<select value={form.agentFingerprint} onChange={e => set({ agentFingerprint: e.target.value })}>
									<option value="">Choose a key</option>
									{[...new Set([...(keys ?? []), ...(form.agentFingerprint ? [form.agentFingerprint] : [])])].map(k => <option key={k} value={k}>{k}</option>)}
								</select></label>
							<div className="row"><button type="button" className="btn btn-quiet btn-sm" onClick={() => void loadKeys()}>Read keys from the agent</button>
								{keys?.length === 0 && <span className="hint-text">The agent holds no keys.</span>}</div>
						</>}
					</>}
				</div>
				{form.transport === 'ssh' && <p className="hint-text">You will be shown the server's key fingerprint to approve. The database host name must
					still resolve on this computer.</p>}
			</fieldset>
			<fieldset disabled={saving}>
				<legend>2. How the database accepts you</legend>
				<div className="fields">
					{choose('Authentication', 'auth', AUTH_NAMES)}
					{text(form.auth === 'password' ? 'MySQL username (optional)' : 'MySQL username', 'username')}
					{form.auth === 'aws_iam' && <>
						{text('AWS region', 'awsRegion', 'eu-west-1')}
						{text('AWS CLI profile (optional)', 'awsProfile')}
					</>}
				</div>
				{form.auth === 'aws_iam' && <p className="hint-text">Needs AWS CLI version 2, signed in (for example aws sso login). A token is made for each connection. Not yet tested against a real AWS database.</p>}
				{form.auth === 'azure_entra' && <p className="hint-text">Needs the Azure CLI, signed in (az login). A token is made for each connection. Not yet tested against a real Azure database.</p>}
			</fieldset>
			<fieldset disabled={saving}>
				<legend>3. Client certificate (optional)</legend>
				<div className="fields">
					{text('Certificate file (full path)', 'clientCert', '', true)}
					{text('Private key file (full path)', 'clientKey', '', true)}
				</div>
				<p className="hint-text">The server is always verified with the certificate trust of this connection. Only the paths are stored.</p>
			</fieldset>
			<div className="row form-actions">
				<StatusLine value={message} />
				<button type="button" className="btn btn-quiet" disabled={saving} onClick={onCancel}>Cancel</button>
				<button type="submit" className="btn btn-primary" disabled={saving} aria-busy={saving}>Save profile</button>
			</div>
		</form>
	);
}
