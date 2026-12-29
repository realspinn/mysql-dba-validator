// Recent failed requests, for troubleshooting: when, which part of the app, the HTTP
// status and the server's stable error code. Never a message, host, database, login
// or SQL. Kept in this page's storage until cleared.
import { readStored, removeStored, writeStored } from './storage.ts';

export interface ErrorEntry { at: string; area: 'connector' | 'application'; status: number | null; code: string }

const HISTORY_KEY = 'mdv-error-history';
export const MAX_ENTRIES = 50;
const CODE = /^[a-z0-9_]{1,64}$/;
const TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/;

// Rebuilt field by field, so nothing else in storage ever reaches the screen or an export.
function entry(value: unknown): ErrorEntry | null {
	if (typeof value !== 'object' || value === null) return null;
	const e = value as Record<string, unknown>;
	if (typeof e.at !== 'string' || !TIME.test(e.at)) return null;
	if (e.area !== 'connector' && e.area !== 'application') return null;
	const status = Number.isInteger(e.status) ? e.status as number : null;
	const code = typeof e.code === 'string' && CODE.test(e.code) ? e.code : 'unclassified';
	return { at: e.at, area: e.area, status, code };
}

export function readHistory(): ErrorEntry[] {
	try {
		const data: unknown = JSON.parse(readStored(HISTORY_KEY) ?? '[]');
		return Array.isArray(data) ? data.map(entry).filter((e): e is ErrorEntry => e !== null).slice(0, MAX_ENTRIES) : [];
	} catch {
		return [];
	}
}

export function recordError(area: ErrorEntry['area'], status: number | null, code: string | null, now = new Date()): void {
	const next = entry({ at: now.toISOString().replace(/\.\d+Z$/, 'Z'), area, status, code: code ?? (status === null ? 'no_response' : 'unclassified') });
	if (next) writeStored(HISTORY_KEY, JSON.stringify([next, ...readHistory()].slice(0, MAX_ENTRIES)));
}

export const clearHistory = () => removeStored(HISTORY_KEY);
