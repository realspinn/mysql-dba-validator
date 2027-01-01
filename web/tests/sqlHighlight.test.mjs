import assert from 'node:assert/strict';
import { test } from 'node:test';
import { highlightSql } from '../src/shared/sqlHighlight.ts';

// Check the displayed text as well as the coloured spans.
function coloured(sql, kind) {
	const parts = highlightSql(sql);
	assert.equal(parts.map(p => typeof p === 'string' ? p : p.props.children).join(''), sql);
	return parts.filter(p => p.props?.className === kind).map(p => p.props.children);
}

test('subtracting a negative number leaves the WHERE clause visible', () => {
	const sql = 'UPDATE stock SET qty = qty--1 WHERE id = 5;';
	assert.deepEqual(coloured(sql, 'sql-comment'), []);
	assert.deepEqual(coloured(sql, 'sql-keyword'), ['UPDATE', 'SET', 'WHERE']);
	assert.deepEqual(coloured('5--1', 'sql-number'), ['5', '1']);
});

test('line comments need a separator after two dashes', () => {
	const sql = "-- note\n--\tnote\r\n--\n# note\nSELECT '-- text', 5--x;--";
	assert.deepEqual(coloured(sql, 'sql-comment'), ['-- note', '--\tnote', '--', '# note', '--']);
});

test('highlights additional keywords without matching parts of names or strings', () => {
	const words = ['CALL', 'recursive', 'INTERSECT', 'EXCEPT', 'OVER', 'WINDOW', 'FULLTEXT', 'REGEXP', 'GENERATED'];
	assert.deepEqual(coloured(words.join(' ') + " refresh_totals() 'CALL' recall", 'sql-keyword'), words);
});
