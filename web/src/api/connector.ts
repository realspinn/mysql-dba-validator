// The local connector at 127.0.0.1:8765: the only way the page reaches a company
// (remote) target. Remote work never goes to the public /api/* routes. A target is
// referred to only by its approved target_id; the MySQL login travels in the body of
// each operation and the connector does not store it. The session token comes only
// from explicit pairing and is held in memory by the caller, never stored.
import { CONNECTOR_ERROR_MESSAGES } from './messages';
import { RequestError, requestJson, type Json } from './http';
import { DESKTOP } from '../shared/environment';
import { recordError } from '../shared/errorHistory';

export const CONNECTOR_URL = DESKTOP ? '/api/connector' : 'http://127.0.0.1:8765';

export interface Target {
	target_id: string;
	display_name?: string;
	host: string;
	port: number;
	approval_state: string;
	// Desktop application only.
	username?: string;
	database?: string;
	saved_login?: 'none' | 'saved' | 'unusable';
	default?: boolean;
	profiles?: AccessProfile[];
	active_profile?: string | null; // null: direct, with a MySQL password
}

export type Transport = 'direct' | 'ssh';
export type AuthMethod = 'password' | 'aws_iam' | 'azure_entra';
export type SshMethod = 'key' | 'agent' | 'password';

export interface SshSettings {
	host: string; port: number; user: string; method: SshMethod;
	key_path: string | null; cert_path: string | null; agent_fingerprint: string | null;
}

export interface AccessSettings {
	name: string; username: string; transport: Transport; auth: AuthMethod; ssh: SshSettings | null;
	client_cert_path: string | null; client_key_path: string | null;
	aws_region: string | null; aws_profile: string | null; timeout: number | null;
}

// What the desktop application lists. typed: the secrets held until the app closes.
export interface AccessProfile extends Omit<AccessSettings, 'ssh'> {
	profile_id: string;
	ssh: (SshSettings & { host_fingerprint: string }) | null;
	typed: string[];
}

export interface TestStage { stage: string; status: 'passed' | 'failed' | 'not_reached' }
export interface TestResult { at: number; ok: boolean; code: string | null; tls_version: string | null; stages: TestStage[] }

export interface Connection extends Target {
	environment: string;
	username: string;
	database: string;
	connect_timeout: number;
	trust: 'configured' | 'system' | 'bundle' | 'unknown';
	saved_login: 'none' | 'saved' | 'unusable';
	default: boolean;
	addresses: string[];
	approved_at: number | null;
	last_test: TestResult | null;
}

export interface Connections {
	connections: Connection[]; secureStore: boolean; settingsReadable: boolean; configuredCa: boolean; profilesReadable: boolean;
}

export const activeProfile = (target: Target | null | undefined) =>
	target?.profiles?.find(p => p.profile_id === target.active_profile) ?? null;
// A token profile (AWS IAM, Microsoft Entra) takes no password.
export const needsPassword = (target: Target | null | undefined) => (activeProfile(target)?.auth ?? 'password') === 'password';
export const loginName = (target: Target | null | undefined) => activeProfile(target)?.username || target?.username || '';

export const targetName = (target: Target) => String(target.display_name || target.target_id);

// Any non-empty host that is not an explicit loopback name is remote.
export function isRemoteHost(hostname: string): boolean {
	const normalized = hostname.trim().toLowerCase();
	return normalized !== '' && normalized !== 'localhost' && normalized !== '127.0.0.1' && normalized !== '::1';
}

const auth = (token: string) => ({ Authorization: 'Bearer ' + token });

// Every connector call goes through here. Errors are re-thrown with the connector's
// stable code and a fixed message, never retried against the public API.
async function connectorRequest(path: string, method: 'GET' | 'POST', token: string | null, body?: unknown): Promise<Json> {
	const url = CONNECTOR_URL + path;
	if (!url.startsWith(CONNECTOR_URL + '/')) throw new RequestError('Refusing a non-connector request.');
	try {
		return await requestJson(url, { method, headers: token ? auth(token) : {}, body }, CONNECTOR_ERROR_MESSAGES,
			DESKTOP ? 'The company connector did not answer. Close the app and open it again.'
				: 'The local connector is not reachable at ' + CONNECTOR_URL + '. Is it running?');
	} catch (error) {
		if (error instanceof RequestError) recordError('connector', error.status, error.code);
		if (!(error instanceof RequestError) || error.status === null) throw error;
		// The desktop window has no connector window and no pairing code: it reconnects itself.
		const friendly = DESKTOP && error.status === 401 ? 'The company connector was reconnected. Try that again.'
			: error.code !== null && Object.hasOwn(CONNECTOR_ERROR_MESSAGES, error.code) ? CONNECTOR_ERROR_MESSAGES[error.code] : undefined;
		throw new RequestError(friendly ?? error.message, error.status, error.code);
	}
}

const targetPath = (targetId: string, action: string) => '/company/targets/' + encodeURIComponent(targetId) + '/' + action;

export interface Pairing { token: string; expiresInSeconds: number }

export async function pair(code: string): Promise<Pairing> {
	const data = await connectorRequest('/pair', 'POST', null, { pairing_token: code });
	if (data.status !== 'paired' || typeof data.session_token !== 'string' || !data.session_token)
		throw new RequestError('The local connector returned an unexpected pairing response.');
	return { token: data.session_token, expiresInSeconds: Number(data.expires_in_seconds) || 0 };
}

export async function unpair(token: string): Promise<void> {
	await connectorRequest('/unpair', 'POST', token);
}

const asTargets = (data: Json): Target[] => (Array.isArray(data.targets) ? data.targets as unknown[] : [])
	.filter((t): t is Target => typeof t === 'object' && t !== null
		&& typeof (t as Target).target_id === 'string' && (t as Target).target_id !== '');

// Only an approved target that really is remote can be used.
export const usableTargets = (targets: Target[]) => targets.filter(t =>
	t.approval_state === 'approved' && isRemoteHost(String(t.host || '')));

// The browser is given approved targets only. The desktop window also lists saved
// connections in other states, with their settings, so that they can be managed.
export async function listTargets(token: string): Promise<Target[]> {
	return DESKTOP ? (await listConnections(token)).connections
		: asTargets(await connectorRequest('/company/targets', 'GET', token));
}

// ---- Desktop window only: saved connections and their settings. No answer carries a
// password.

export async function listConnections(token: string): Promise<Connections> {
	const data = await connectorRequest('/desktop/connections', 'POST', token, {});
	return {
		connections: asTargets({ targets: data.connections }) as Connection[],
		secureStore: data.secure_store === true,
		settingsReadable: data.settings_readable !== false,
		configuredCa: data.configured_ca === true,
		profilesReadable: data.profiles_readable !== false,
	};
}

// ---- Desktop window only: connection profiles.

export const saveAccess = (token: string, targetId: string, profileId: string | null, settings: AccessSettings) =>
	connectorRequest('/desktop/access-save', 'POST', token, { target_id: targetId, ...(profileId ? { profile_id: profileId } : {}), ...settings })
		.then(data => {
			if (data.status !== 'awaiting_approval' || typeof data.request_id !== 'string')
				throw new RequestError('The company connector returned an unexpected response.');
			return data.request_id;
		});

export async function selectAccess(token: string, targetId: string, profileId: string | null): Promise<void> {
	await connectorRequest('/desktop/access-use', 'POST', token, { target_id: targetId, profile_id: profileId ?? '' });
}

export async function deleteAccess(token: string, targetId: string, profileId: string): Promise<void> {
	await connectorRequest('/desktop/access-delete', 'POST', token, { target_id: targetId, profile_id: profileId });
}

export async function sendSecrets(token: string, targetId: string, profileId: string,
	secrets: { ssh?: string; client_key?: string }): Promise<void> {
	await connectorRequest('/desktop/access-secret', 'POST', token, { target_id: targetId, profile_id: profileId, ...secrets });
}

export async function agentKeys(token: string): Promise<string[]> {
	const data = await connectorRequest('/desktop/agent-keys', 'POST', token, {});
	return Array.isArray(data.fingerprints) ? data.fingerprints.filter((f): f is string => typeof f === 'string') : [];
}

export type ProfileBody = Pick<Connection, 'target_id' | 'environment' | 'username' | 'database' | 'connect_timeout'>
	& { display_name: string };

export async function saveProfile(token: string, body: ProfileBody): Promise<{ loginDropped: boolean }> {
	const data = await connectorRequest('/desktop/profile', 'POST', token, body);
	return { loginDropped: data.login_dropped === true };
}

export async function saveCredential(token: string, targetId: string, login: { username: string; password: string }): Promise<void> {
	await connectorRequest('/desktop/credential', 'POST', token, { target_id: targetId, username: login.username.trim(), password: login.password });
}

export async function forgetCredential(token: string, targetId: string): Promise<void> {
	await connectorRequest('/desktop/forget-credential', 'POST', token, { target_id: targetId });
}

export async function setDefaultConnection(token: string, targetId: string): Promise<void> {
	await connectorRequest('/desktop/default', 'POST', token, { target_id: targetId });
}

export async function testConnection(token: string, targetId: string, login: RemoteLogin): Promise<TestResult> {
	const data = await connectorRequest('/desktop/test', 'POST', token, { target_id: targetId, ...loginBody(login) });
	const result = data.result as TestResult | undefined;
	if (!result || !Array.isArray(result.stages)) throw new RequestError('The company connector returned an unexpected response.');
	return result;
}

export type DesktopChange = TargetRequestBody | (TargetRequestBody & { target_id: string });

// ---- Desktop window only: no codes. A Windows confirmation box approves or refuses.

export async function openSession(): Promise<Pairing & { configuredCa: boolean }> {
	const data = await connectorRequest('/desktop/session', 'POST', null, {});
	if (data.status !== 'paired' || typeof data.session_token !== 'string' || !data.session_token)
		throw new RequestError('The company connector returned an unexpected response.');
	return { token: data.session_token, expiresInSeconds: Number(data.expires_in_seconds) || 0, configuredCa: data.configured_ca === true };
}

export async function askDesktop(token: string, action: 'add' | 'remove' | 'edit', body: DesktopChange): Promise<string> {
	const data = await connectorRequest('/desktop/' + action, 'POST', token, body);
	if (data.status !== 'awaiting_approval' || typeof data.request_id !== 'string')
		throw new RequestError('The company connector returned an unexpected response.');
	return data.request_id;
}

export async function desktopDecision(token: string, requestId: string): Promise<Json> {
	return connectorRequest('/desktop/decision', 'POST', token, { request_id: requestId });
}

export type TargetRequestBody =
	| { target_id: string }
	| { display_name: string; host: string; port: number; trust: string; ca_pem?: string };

export async function requestTarget(token: string, body: TargetRequestBody): Promise<string> {
	const data = await connectorRequest('/company/target-requests', 'POST', token, body);
	if (data.status !== 'awaiting_approval' || typeof data.request_id !== 'string')
		throw new RequestError('The local connector returned an unexpected response.');
	return data.request_id;
}

// The approval code goes in the request body only, never in a URL.
export async function confirmTarget(token: string, requestId: string, code: string): Promise<string> {
	const data = await connectorRequest('/company/target-requests/confirm', 'POST', token,
		{ request_id: requestId, approval_code: code });
	const target = data.target;
	return typeof target === 'object' && target !== null && typeof (target as Target).target_id === 'string'
		? (target as Target).target_id : '';
}

// saved: the desktop application fills in the login it saved for this connection.
export interface RemoteLogin { username: string; password: string; saved?: boolean }

const loginBody = (login: RemoteLogin): Json => login.saved ? { saved_login: true }
	: { username: login.username.trim(), password: login.password };

// Fixed-purpose discovery: the body carries only the per-request login.
export async function discoverRemote(token: string, targetId: string, login: RemoteLogin): Promise<Json> {
	return connectorRequest(targetPath(targetId, 'databases'), 'POST', token,
		login.saved ? loginBody(login) : { username: login.username.trim(), password: login.password });
}

export async function validateRemote(token: string, targetId: string, sql: string, login: RemoteLogin,
	database: string | null): Promise<Json> {
	const body: Json = { sql, ...loginBody(login) };
	if (database) body.database = database;
	return connectorRequest(targetPath(targetId, 'validate'), 'POST', token, body);
}

export async function remoteConsequenceMap(token: string, targetId: string, login: RemoteLogin, database: string,
	sql: string, statement: number, includeWorkload: boolean): Promise<Json> {
	return connectorRequest(targetPath(targetId, 'consequence-map'), 'POST', token,
		{ ...loginBody(login), database, sql, statement, include_workload: includeWorkload });
}

export async function remoteSnapshot(token: string, targetId: string, route: string, login: RemoteLogin,
	database: string): Promise<Json> {
	return connectorRequest(targetPath(targetId, route), 'POST', token,
		{ ...loginBody(login), database });
}
