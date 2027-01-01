import assert from 'node:assert/strict';
import test from 'node:test';
import { selectedFamily } from '../src/features/diagnostics/familySelection.ts';

test('a refresh keeps the chosen digest and shows its new measurements at the new rank', () => {
	const before = [{ digest: 'A' }, { digest: 'B', executions: 2 }];
	const after = [{ digest: 'C' }, { digest: 'A' }, { digest: 'B', executions: 5 }];
	assert.equal(selectedFamily(after, before[1].digest), after[2]);
});

test('the first family is selected initially and when a shorter list drops the chosen digest', () => {
	const families = [{ digest: 'A' }, { digest: 'B' }];
	assert.equal(selectedFamily(families, undefined), families[0]);
	const shorter = [{ digest: 'C' }];
	assert.equal(selectedFamily(shorter, families[1].digest), shorter[0]);
});

test('an empty snapshot has no selected family', () => {
	assert.equal(selectedFamily([], 'A'), undefined);
});
