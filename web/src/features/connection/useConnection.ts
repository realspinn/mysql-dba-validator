// The connection's actions. State lives in one memory-only store; every async flow
// re-reads the latest state when it settles and discards a result whose target, login
// or connector session changed meanwhile.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as connector from '../../api/connector';
import { asDatabaseList, discoverLocalDatabases, testLocalConnection, type DatabaseList } from '../../api/local';
import { RequestError, errorText } from '../../api/http';
import { CONNECTOR_ERROR_MESSAGES, PAIR_AGAIN_GUIDANCE, REMOTE_NOT_AVAILABLE } from '../../api/messages';
import { DESKTOP, PUBLIC_DEMO } from '../../shared/environment';
import {
	clearedDiscovery, discoveryMatches, initialConnection, loginReady, LOCAL_START, NOT_PAIRED, status,
	type ConnectionState, type Status,
} from './connectionState';

const SESSION_EXPIRY_NOTICE_SECONDS = 300;
const REAPPROVAL_CODES = ['dns_identity_mismatch', 'target_needs_reapproval'];
const CLOSES_REQUEST = ['target_request_not_found', 'target_request_cancelled', 'dns_changed_since_request',
	'company_target_changed', 'company_target_exists'];
export const MAX_CA_BUNDLE_BYTES = 256 * 1024;
const AGAIN = DESKTOP ? 'Reconnecting…' : PAIR_AGAIN_GUIDANCE;
const DECISION_POLL_MS = 700;

export interface NewTarget { name: string; host: string; port: number; trust: string; caFile: File | null }

export function useConnection() {
	const [state, setState] = useState<ConnectionState>(initialConnection);
	const ref = useRef(state);
	const timers = useRef<number[]>([]);
	const defaultApplied = useRef(false); // the default connection is chosen at start-up only
	const reconnectRef = useRef<() => Promise<void>>(async () => {});
	const connecting = useRef<Promise<void> | null>(null);
	const update = useCallback((change: Partial<ConnectionState>) => {
		ref.current = { ...ref.current, ...change };
		setState(ref.current);
	}, []);
	useEffect(() => () => timers.current.forEach(clearTimeout), []);

	// Selecting a target only changes which approved target_id is used. Any change of
	// target clears the login, so a login typed for one target (or for Local) is never
	// sent to another, and a check still running for the old target no longer counts.
	const selectTarget = useCallback((targetId: string) => {
		const s = ref.current;
		const target = s.targets.find(t => t.target_id === targetId) ?? null;
		const login = s.target?.target_id !== target?.target_id ? { username: '', password: '' } : {};
		// A saved login belongs to this target: its username is shown, its password stays in Windows.
		// A password typed for this same target stays in charge.
		const typed = s.target?.target_id === target?.target_id && s.password !== '';
		const savedLogin = target?.saved_login === 'saved' && !typed;
		const name = connector.loginName(target);
		const stored = savedLogin && name ? { username: name, password: '' } : {};
		const username = s.target?.target_id !== target?.target_id && name ? { username: name } : {};
		update({
			target, ...login, ...username, ...stored, savedLogin, ...clearedDiscovery, busy: null, reapprovable: false,
			connectionStatus: status(!target ? LOCAL_START : savedLogin ? 'A saved login is available. Discover databases to use it.'
				: !connector.needsPassword(target) ? 'This profile signs in with a token. Discover databases to use it.'
					: 'Enter your MySQL username and password, then discover databases.'),
		});
	}, [update]);

	const setPaired = useCallback((token: string | null, message: string, kind: Status['kind']) => {
		const s = ref.current;
		const changed = s.sessionToken !== token;
		const change: Partial<ConnectionState> = { sessionToken: token, sessionStatus: status(message, kind) };
		if (changed) {
			timers.current.forEach(clearTimeout);
			timers.current = [];
			// Targets, discovered databases and an open target request belong to one
			// connector session. Only the selected target_id is remembered for the next.
			Object.assign(change, {
				targetRequest: null, reapprovable: false, targets: [], savedTargets: [], requestBusy: false,
				rememberedTargetId: s.target ? s.target.target_id : s.rememberedTargetId,
			});
			if (s.target) Object.assign(change, { target: null, username: '', password: '', savedLogin: false, ...clearedDiscovery, connectionStatus: status(LOCAL_START) });
		}
		update(change);
	}, [update]);

	// Maps a connector failure: a 401 ends the session; a changed address set offers the
	// explicit re-approval request (never automatic). `sent` is the session and target a
	// request was made with: a late answer from an earlier session never ends the current
	// one, and re-approval is offered only for the target that was asked.
	const connectorFailed = useCallback((error: unknown, pairing = false,
		sent?: { token: string | null; targetId: string | null }): string => {
		const now = ref.current;
		const current = !sent || sent.token === now.sessionToken;
		const sameTarget = !sent || sent.targetId === (now.target?.target_id ?? null);
		if (error instanceof RequestError && current) {
			if (error.status === 401 && !pairing) {
				setPaired(null, 'Connector session ended. ' + AGAIN, 'error');
				// The desktop window needs no code, so it takes a new session by itself. The
				// request that failed is not sent again.
				if (DESKTOP) void reconnectRef.current();
			}
			if (sameTarget && ref.current.target && error.code && REAPPROVAL_CODES.includes(error.code)) update({ reapprovable: true });
		}
		return errorText(error, 'The request did not complete.');
	}, [setPaired, update]);

	const requireSession = () => {
		const token = ref.current.sessionToken;
		if (!token) throw new RequestError(REMOTE_NOT_AVAILABLE + (DESKTOP ? 'The company connector is not connected. Press Reconnect.' : 'Pair with the local connector first using the pairing code it printed.'));
		return token;
	};

	const loadTargets = useCallback(async () => {
		let saved: connector.Target[] = [];
		try {
			saved = await connector.listTargets(requireSession());
		} catch (error) {
			update({ sessionStatus: status(connectorFailed(error) || 'Could not load approved targets.', 'error') });
		}
		const targets = connector.usableTargets(saved);
		update({ targets, savedTargets: saved });
		const s = ref.current;
		const current = s.target && targets.find(t => t.target_id === s.target!.target_id);
		const preferred = defaultApplied.current ? undefined : targets.find(t => t.default);
		if (DESKTOP && targets.length) defaultApplied.current = true;
		// A selection that is no longer approved is dropped (and its discovery state).
		if (s.target && !current) selectTarget('');
		else if (current && current !== s.target) {
			// Its settings may have changed. A different profile is a different way in, so what
			// was discovered and typed ends with it; so does a saved login that is gone or a
			// username that changed with it.
			if (current.active_profile !== s.target!.active_profile)
				update({ target: current, savedLogin: current.saved_login === 'saved', username: connector.loginName(current), password: '', busy: null, ...clearedDiscovery, connectionStatus: status('The connection profile changed. Discover databases again.') });
			else if (s.savedLogin && (current.saved_login !== 'saved' || connector.loginName(current) !== s.username))
				update({ target: current, savedLogin: false, username: '', password: '', busy: null, ...clearedDiscovery, connectionStatus: status('The saved login changed. Enter your login again.') });
			else {
				// Only a login saved since the last read is taken up, so Disconnect stays done.
				const newlySaved = current.saved_login === 'saved' && s.target!.saved_login !== 'saved';
				update({ target: current, savedLogin: s.savedLogin || (newlySaved && s.password === '' && current.username === (s.username || current.username)), username: s.username || (current.username ?? '') });
			}
		} else if (!s.target && preferred && !s.username && !s.password && !s.rememberedTargetId) selectTarget(preferred.target_id);
		else if (!s.target && s.rememberedTargetId) {
			// After re-pairing: reselect the previous target only if still approved.
			const remembered = s.rememberedTargetId;
			update({ rememberedTargetId: null });
			if (targets.some(t => t.target_id === remembered)) selectTarget(remembered);
		}
	}, [connectorFailed, selectTarget, update]);

	const countLabel = (count: number, singular: string) => count + ' ' + singular + (count === 1 ? '' : 's');

// Session timing comes only from the connector: warn before expiry, end at expiry.
	const startSession = useCallback(async (session: connector.Pairing, message: string) => {
		setPaired(session.token, message, 'success');
		const seconds = session.expiresInSeconds;
		if (seconds > 0) {
			const notice = Math.min(SESSION_EXPIRY_NOTICE_SECONDS, Math.floor(seconds / 2));
			const remaining = notice < 60 ? 'less than a minute' : 'about ' + countLabel(Math.round(notice / 60), 'minute');
			timers.current.push(window.setTimeout(() => update({
				sessionStatus: status('Connector session ends in ' + remaining + '. ' + AGAIN),
			}), (seconds - notice) * 1000));
			timers.current.push(window.setTimeout(() => {
				setPaired(null, CONNECTOR_ERROR_MESSAGES.session_expired!, 'error');
				if (DESKTOP) void reconnectRef.current();
			}, seconds * 1000));
		}
		await loadTargets();
	}, [loadTargets, setPaired, update]);

	const pair = useCallback(async (code: string) => {
		if (!code.trim()) {
			update({ sessionStatus: status('Paste the pairing code printed by the local connector.', 'error') });
			return;
		}
		update({ pairing: true, sessionStatus: status('Pairing…') });
		try {
			const session = await connector.pair(code.trim());
			const minutes = Math.max(1, Math.round(session.expiresInSeconds / 60));
			await startSession(session, 'Paired with the local connector. Session expires in about ' + countLabel(minutes, 'minute') + '.');
		} catch (error) {
			setPaired(null, connectorFailed(error, true) || 'Pairing failed.', 'error');
		} finally {
			update({ pairing: false });
		}
	}, [connectorFailed, setPaired, startSession, update]);

	// The desktop window connects by itself: nothing to start and no code to type. Calls
	// made while one is under way share it, because each new session ends the one before.
	const reconnect = useCallback(() => {
		connecting.current ??= (async () => {
			update({ pairing: true, sessionStatus: status('Connecting…') });
			try {
				const session = await connector.openSession();
				update({ configuredCa: session.configuredCa });
				await startSession(session, 'Company connector ready.');
			} catch (error) {
				setPaired(null, connectorFailed(error, true) || 'The company connector did not start.', 'error');
			} finally {
				update({ pairing: false });
			}
		})().finally(() => { connecting.current = null; });
		return connecting.current;
	}, [connectorFailed, setPaired, startSession, update]);
	reconnectRef.current = reconnect;

	useEffect(() => {
		if (DESKTOP && !PUBLIC_DEMO) void reconnect();
	}, [reconnect]);

	const unpair = useCallback(async () => {
		const token = ref.current.sessionToken;
		setPaired(null, NOT_PAIRED, '');
		update({ rememberedTargetId: null }); // an explicit unpair forgets the target too
		if (!token) return;
		// The page's session is already gone; a failed unpair leaves one that expires on its own.
		try { await connector.unpair(token); } catch { /* nothing more to do */ }
	}, [setPaired, update]);

	// Any change of the login invalidates its check and the databases it listed. Typing
	// in Local Mode means local work: a remembered company target is forgotten.
	const setLogin = useCallback((change: { username?: string; password?: string }) => {
		const s = ref.current;
		if ((change.username ?? s.username) === s.username && (change.password ?? s.password) === s.password) return;
		update({
			...change, ...clearedDiscovery, busy: null, loginRevision: s.loginRevision + 1,
			savedLogin: false, // a typed or cleared login replaces the saved one
			rememberedTargetId: s.target ? s.rememberedTargetId : null,
			connectionStatus: status(s.verified || s.databases ? 'Connection details changed; connect again.' : s.connectionStatus.text),
		});
	}, [update]);

	// Local: test the login, then list databases. Remote: discovery is the login check.
	const connect = useCallback(async () => {
		const s = ref.current;
		if (!loginReady(s)) {
			update({ connectionStatus: status(s.target ? 'Enter your MySQL username and password for the remote target.'
				: 'Enter your MySQL username and password.', 'error') });
			return;
		}
		const binding = { target: s.target, username: s.username, password: s.password, token: s.sessionToken, saved: s.savedLogin };
		// The connector session matters only for a company target; pairing during a Local
		// check does not cancel it.
		const same = () => {
			const now = ref.current;
			return now.target?.target_id === binding.target?.target_id && now.username === binding.username
				&& now.password === binding.password && now.savedLogin === binding.saved && (!binding.target || now.sessionToken === binding.token);
		};
		const previous = s.database;
		update({ ...clearedDiscovery, busy: binding.target ? 'discovering' : 'testing',
			connectionStatus: status(binding.target ? 'Reading visible database names…' : 'Testing connection…') });
		let list: DatabaseList;
		try {
			if (binding.target) {
				const data = await connector.discoverRemote(requireSession(), binding.target.target_id, binding);
				if (!same() || data.target_id !== binding.target.target_id)
					throw new RequestError('Target, login, or connector session changed during discovery. Discover again.');
				list = asDatabaseList(data);
			} else {
				await testLocalConnection(binding);
				if (!same()) return;
				update({ busy: 'discovering', connectionStatus: status('Login accepted. Reading visible database names…') });
				list = await discoverLocalDatabases(binding);
			}
		} catch (error) {
			// A late failure for an earlier target, login or session leaves the current state
			// alone (only a 401 for the session still in use ends it).
			if (!same()) {
				if (binding.target) connectorFailed(error, false, { token: binding.token, targetId: binding.target.target_id });
				return;
			}
			// A failed remote discovery also clears the connector's state for this session.
			update({ ...clearedDiscovery, busy: null,
				connectionStatus: status(binding.target ? connectorFailed(error) : errorText(error, 'Unable to connect to the database.'), 'error') });
			return;
		}
		if (!same()) return;
		update({
			busy: null, verified: true, databases: list.databases, listComplete: list.complete,
			database: [previous, binding.target?.database].find(name => name && list.databases.includes(name)) ?? null,
			discovery: binding.target && binding.token ? {
				targetId: binding.target.target_id, username: binding.username, sessionToken: binding.token, databases: list.databases,
			} : null,
			connectionStatus: status('Login accepted by MySQL. ' + countLabel(list.databases.length, 'database') + ' discovered.', 'success'),
		});
	}, [connectorFailed, update]);

	// Only a discovered name can be chosen; typing a name is not possible.
	const selectDatabase = useCallback((name: string | null) => {
		const s = ref.current;
		update({ database: name && s.databases?.includes(name) ? name : null });
	}, [update]);

	// After an approval: select the new target.
	const adopt = useCallback(async (approvedId: string) => {
		update({ targetRequest: null, reapprovable: false });
		await loadTargets();
		if (ref.current.targets.some(t => t.target_id === approvedId)) {
			// Entering company mode: a login typed for Local is not sent to the new target.
			if (!ref.current.target) update({ username: '', password: '' });
			update({ rememberedTargetId: null });
			selectTarget(approvedId);
		}
		update({ requestStatus: status('Approved. Enter your MySQL username and password, then use Discover databases to test the connection.', 'success') });
	}, [loadTargets, selectTarget, update]);

	// Desktop: a Windows box asks the person at the computer; wait for the answer.
	const askDesktop = useCallback(async (token: string, action: 'add' | 'remove', body: connector.TargetRequestBody) => {
		const requestId = await connector.askDesktop(token, action, body);
		update({ requestStatus: status('Answer the Windows confirmation box. It may be behind this window.') });
		for (;;) {
			await new Promise(resolve => window.setTimeout(resolve, DECISION_POLL_MS));
			if (ref.current.sessionToken !== token) return;
			const decision = await connector.desktopDecision(token, requestId);
			if (decision.status === 'awaiting_approval') continue;
			if (decision.status === 'approved') {
				if (action === 'add') return adopt(String(decision.target_id));
				await loadTargets();
				update({ requestStatus: status('Connection removed.', 'success') });
				return;
			}
			const code = typeof decision.error_code === 'string' ? decision.error_code : '';
			await loadTargets();
			update({ requestStatus: status(decision.status === 'declined' ? 'Cancelled. Nothing was changed.'
				: CONNECTOR_ERROR_MESSAGES[code] ?? 'The request did not complete.', decision.status === 'declined' ? '' : 'error') });
			return;
		}
	}, [adopt, loadTargets, update]);

	const removeTarget = useCallback(async (targetId: string) => {
		update({ requestBusy: true });
		try {
			await askDesktop(requireSession(), 'remove', { target_id: targetId });
		} catch (error) {
			update({ requestStatus: status(connectorFailed(error) || 'The connection was not removed.', 'error') });
		} finally {
			update({ requestBusy: false });
		}
	}, [askDesktop, connectorFailed, update]);

	// Desktop: approve the addresses a saved server has now, keeping its id, settings and login.
	const reapproveTarget = useCallback(async (targetId: string) => {
		update({ requestBusy: true });
		try {
			await askDesktop(requireSession(), 'add', { target_id: targetId });
		} catch (error) {
			update({ requestStatus: status(connectorFailed(error) || 'The new addresses were not approved.', 'error') });
		} finally {
			update({ requestBusy: false });
		}
	}, [askDesktop, connectorFailed, update]);

	// The page only asks: the connector shows the exact request and a one-time code in
	// its own window, and only that code approves it. No MySQL login is part of it.
	const requestTarget = useCallback(async (details: NewTarget | 'reapprove') => {
		update({ targetRequest: null, requestBusy: true });
		try {
			const token = requireSession();
			let body: connector.TargetRequestBody;
			if (details === 'reapprove') {
				const target = ref.current.target;
				if (!target) throw new RequestError('Select the target to re-approve.');
				body = { target_id: target.target_id };
			} else {
				body = { display_name: details.name.trim(), host: details.host.trim(), port: details.port, trust: details.trust };
				if (details.trust === 'bundle') {
					if (!details.caFile) throw new RequestError('Choose the CA bundle file (PEM certificates).');
					if (details.caFile.size > MAX_CA_BUNDLE_BYTES) throw new RequestError(CONNECTOR_ERROR_MESSAGES.ca_bundle_too_large!);
					body.ca_pem = await details.caFile.text();
				}
			}
			if (DESKTOP) {
				await askDesktop(token, 'add', body);
				return;
			}
			const requestId = await connector.requestTarget(token, body);
			update({ targetRequest: { requestId, sessionToken: token },
				requestStatus: status('Check the request in the connector window. If every line is what you asked for, enter its approval code here.') });
		} catch (error) {
			update({ requestStatus: status(connectorFailed(error) || 'The request was not accepted.', 'error') });
		} finally {
			update({ requestBusy: false });
		}
	}, [askDesktop, connectorFailed, update]);

	const confirmTarget = useCallback(async (code: string) => {
		const pending = ref.current.targetRequest;
		if (!pending || pending.sessionToken !== ref.current.sessionToken) {
			update({ targetRequest: null, requestStatus: status(CONNECTOR_ERROR_MESSAGES.target_request_not_found!, 'error') });
			return;
		}
		update({ requestBusy: true });
		try {
			const approvedId = await connector.confirmTarget(pending.sessionToken, pending.requestId, code.trim());
			await adopt(approvedId);
		} catch (error) {
			if (error instanceof RequestError && error.code && CLOSES_REQUEST.includes(error.code)) update({ targetRequest: null });
			update({ requestStatus: status(connectorFailed(error) || 'The approval was not accepted.', 'error') });
		} finally {
			update({ requestBusy: false });
		}
	}, [adopt, connectorFailed, update]);

	// A company operation (validate, snapshot) with the selected target, the login and
	// the session; refused here, before anything is sent, when one of them is missing.
	const withTarget = useCallback(async <T,>(run: (token: string, target: connector.Target, login: connector.RemoteLogin,
		database: string | null) => Promise<T>, needDatabase: boolean): Promise<T> => {
		const s = ref.current;
		if (!s.target) throw new RequestError(REMOTE_NOT_AVAILABLE + 'Select an approved connector target instead of typing a remote host.');
		if (!loginReady(s)) throw new RequestError('Enter your MySQL username and password for the remote target.');
		if ((s.database || needDatabase) && !discoveryMatches(s))
			throw new RequestError('The selected database was not discovered for this target, login and session. Discover again.');
		const token = requireSession();
		try {
			return await run(token, s.target, { username: s.username, password: s.password, saved: s.savedLogin }, s.database);
		} catch (error) {
			throw new RequestError(connectorFailed(error, false, { token, targetId: s.target.target_id }));
		}
	}, [connectorFailed]);

	// Forget the login held by this page, typed or saved. What Windows holds is unchanged.
	const disconnect = useCallback(() => {
		setLogin({ password: '' });
		update({ savedLogin: false, ...clearedDiscovery, connectionStatus: status('Disconnected.') });
	}, [setLogin, update]);

	const actions = useMemo(() => ({
		selectTarget: (id: string) => { update({ rememberedTargetId: null }); selectTarget(id); },
		pair, unpair, reconnect, removeTarget, reapproveTarget, loadTargets, disconnect, setLogin, connect, selectDatabase, requestTarget, confirmTarget, withTarget,
		closeRequest: () => update({ targetRequest: null }),
		read: () => ref.current,
	}), [pair, unpair, reconnect, removeTarget, reapproveTarget, loadTargets, disconnect, setLogin, connect, selectDatabase, requestTarget, confirmTarget, withTarget, selectTarget, update]);

	return { state, actions };
}

export type ConnectionActions = ReturnType<typeof useConnection>['actions'];
