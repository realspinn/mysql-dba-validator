// The SQL being reviewed, the last result and the earlier ones of this window. Kept for
// the whole page (dashboard and history show them too); memory only, never stored.
import { useCallback, useRef, useState } from 'react';
import { asReview, validateLocal } from '../../api/local';
import * as connector from '../../api/connector';
import { errorText } from '../../api/http';
import { PUBLIC_DEMO } from '../../shared/environment';
import type { ReviewResponse } from '../../types/review';
import { usableDatabase, type ConnectionState } from '../connection/connectionState';
import type { ConnectionActions } from '../connection/useConnection';

export type Run = { status: 'idle' } | { status: 'running' } | { status: 'failed'; message: string };
export interface Reviewed { result: ReviewResponse; sql: string; context: string; at: Date; target: string }

// Earlier reviews are a convenience, not a record: the newest ones only, gone with the window.
export const HISTORY_LIMIT = 25;

// What a result was produced with, to say when it no longer matches the page. A company
// review always sends the login, so any edit of it (a password too, counted, never kept)
// makes its result stale; a Local one sends it only once it is verified.
export const reviewContext = (s: ConnectionState) =>
	PUBLIC_DEMO ? 'demo' : [s.target?.target_id ?? 'local', s.target || s.verified ? s.username : '',
		s.target ? s.loginRevision : '', usableDatabase(s) ?? ''].join('|');

export function useReview(connection: ConnectionActions) {
	const [sql, setSql] = useState('');
	const [run, setRun] = useState<Run>({ status: 'idle' });
	const [reviewed, setReviewed] = useState<Reviewed | null>(null);
	const [history, setHistory] = useState<Reviewed[]>([]);
	const abort = useRef<AbortController | null>(null);

	const start = useCallback(async (text: string) => {
		if (!text.trim()) return;
		abort.current?.abort();
		const controller = new AbortController();
		abort.current = controller;
		setRun({ status: 'running' });
		const s = connection.read();
		const context = reviewContext(s);
		try {
			// A selected company target takes the connector path only; the online demo never does.
			const result = !PUBLIC_DEMO && s.target
				? asReview(await connection.withTarget((token, target, login, database) =>
					connector.validateRemote(token, target.target_id, text, login, database), false))
				: await validateLocal(text, s.verified ? s : null, usableDatabase(s), controller.signal);
			if (controller.signal.aborted) return;
			const database = usableDatabase(s);
			const entry = { result, sql: text, context, at: new Date(),
				target: (s.target ? connector.targetName(s.target) : PUBLIC_DEMO ? 'Online demo' : 'Local') + (database ? ' · ' + database : '') };
			setReviewed(entry);
			setHistory(now => [entry, ...now].slice(0, HISTORY_LIMIT));
			setRun({ status: 'idle' });
		} catch (error) {
			if (controller.signal.aborted) return;
			setRun({ status: 'failed', message: errorText(error, 'Validation failed.') });
		}
	}, [connection]);

	// An earlier review comes back whole: its SQL, its result and the context it was made
	// in, so a changed connection is still reported as stale. A review in flight is dropped.
	const restore = useCallback((entry: Reviewed) => {
		abort.current?.abort();
		setRun({ status: 'idle' });
		setSql(entry.sql);
		setReviewed(entry);
	}, []);
	const clearHistory = useCallback(() => setHistory([]), []);

	return { sql, setSql, run, reviewed, history, start, restore, clearHistory };
}

export type ReviewStore = ReturnType<typeof useReview>;
