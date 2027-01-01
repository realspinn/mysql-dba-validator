import type { Family } from '../../types/diagnostics';

// A refresh can reorder the ranking or push the selected family out of the top results.
export function selectedFamily(families: readonly Family[], digest: string | undefined): Family | undefined {
	return families.find(f => f.digest === digest) ?? families[0];
}
