// The map of one reviewed statement. It is read only when the DBA asks, is bound to the
// target, login and database it was read with, and is kept in memory only.
import { useRef, useState } from 'react';
import * as connector from '../../api/connector';
import { localConsequenceMap } from '../../api/local';
import { RequestError, errorText, type Json } from '../../api/http';
import type { ConsequenceMap } from '../../types/consequence';
import { readPreferences } from '../../shared/preferences';
import { contextKey, discoveryMatches, usableDatabase, type ConnectionState } from '../connection/connectionState';
import type { ConnectionActions } from '../connection/useConnection';

export interface MapSubject { sql: string; statement: number; request: number }
export type MapRun =
	| { status: 'idle' }
	| { status: 'running' }
	| { status: 'failed'; message: string }
	| { status: 'done'; map: ConsequenceMap; key: string };

// The database the map would read, or null for a map from the SQL text alone.
export function mapDatabase(s: ConnectionState): string | null {
	if (s.target) return s.database && discoveryMatches(s) ? s.database : null;
	return s.verified ? usableDatabase(s) : null;
}

export function useConsequenceMap(actions: ConnectionActions) {
	const [subject, setSubject] = useState<MapSubject | null>(null);
	const [run, setRun] = useState<MapRun>({ status: 'idle' });
	const [workload, setWorkload] = useState(() => readPreferences().mapWorkload);
	const generation = useRef(0);

	const build = async (next: MapSubject, withWorkload = workload) => {
		const started = ++generation.current;
		setSubject(next);
		setRun({ status: 'running' });
		const s = actions.read();
		const key = contextKey(s);
		let result: MapRun;
		try {
			const database = mapDatabase(s);
			let data: Json;
			if (s.target) {
				if (!database) throw new RequestError('For a company target, discover and select a database first.');
				data = await actions.withTarget((token, target, login) =>
					connector.remoteConsequenceMap(token, target.target_id, login, database, next.sql, next.statement, withWorkload), true);
			} else {
				data = await localConsequenceMap(next.sql, next.statement, s.verified ? s : null, database, withWorkload);
			}
			if (!Array.isArray(data.consequences) || !Array.isArray(data.gaps))
				throw new RequestError('The map could not be built for this statement.');
			result = { status: 'done', map: data as unknown as ConsequenceMap, key };
		} catch (error) {
			result = { status: 'failed', message: errorText(error, 'The request did not complete.') };
		}
		// A newer request replaced this one.
		if (started === generation.current) setRun(result);
	};

	return { subject, run, workload, setWorkload, build };
}

export type ConsequenceMapStore = ReturnType<typeof useConsequenceMap>;
