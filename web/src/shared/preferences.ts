// The choices made in Settings that only change how this page behaves. None of them
// changes what the analysis finds. Theme, background motion and the editor split keep
// the keys they already had.
import { readStored, removeStored, writeStored } from './storage.ts';

export interface Preferences {
	startView: 'dashboard' | 'review';
	openEvidence: boolean;       // the database evidence panel starts open
	confirmClear: boolean;       // ask before "Clear" empties the SQL editor
	expandStatements: boolean;   // every statement of a new result starts open
	mapWorkload: boolean;        // the consequence map starts with workload observations on
	checkUpdates: boolean;       // look for a newer release when the app starts
}

export const DEFAULT_PREFERENCES: Preferences = {
	startView: 'dashboard', openEvidence: false, confirmClear: false, expandStatements: false,
	mapWorkload: false, checkUpdates: true,
};

const PREFS_KEY = 'mdv-preferences';

// Only known names with a value of the expected kind are taken from storage.
export function parsePreferences(text: string | null): Preferences {
	const result: Preferences = { ...DEFAULT_PREFERENCES };
	let data: unknown = null;
	try { data = JSON.parse(text ?? ''); } catch { return result; }
	if (typeof data !== 'object' || data === null) return result;
	const stored = data as Record<string, unknown>;
	for (const name of ['openEvidence', 'confirmClear', 'expandStatements', 'mapWorkload', 'checkUpdates'] as const)
		if (typeof stored[name] === 'boolean') result[name] = stored[name] as boolean;
	if (stored.startView === 'dashboard' || stored.startView === 'review') result.startView = stored.startView;
	return result;
}

export const readPreferences = () => parsePreferences(readStored(PREFS_KEY));
export const savePreferences = (preferences: Preferences) => writeStored(PREFS_KEY, JSON.stringify(preferences));
export const clearPreferences = () => removeStored(PREFS_KEY);
