import { createElement } from 'react';

// SQL colouring for display only: comments, strings, numbers and reserved words. It is
// not a parser and nothing is decided from it; the text itself is never changed.
const TOKEN = /((?:--(?=[ \t\r\n]|$)|#)[^\r\n]*|\/\*[\s\S]*?(?:\*\/|$))|('(?:\\[\s\S]|[^'\\])*'?|"(?:\\[\s\S]|[^"\\])*"?)|(`[^`]*`?)|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_]\w*)\b/g;

const KEYWORDS = new Set(('add all alter analyze and as asc auto_increment begin between bigint binary blob by call cascade case change char ' +
	'check collate column commit constraint create cross database datetime decimal default delete desc describe distinct drop else ' +
	'end engine except exists explain false float for foreign from full fulltext generated grant group having if ignore in index inner insert int integer intersect ' +
	'interval into is join key left like limit lock modify not null offset on optimize or order outer over partition primary procedure recursive ' +
	'references regexp rename replace restrict revoke right rollback schema select set show straight_join table tables temporary text then ' +
	'timestamp to tinyint transaction trigger true truncate union unique unlock update use using values varchar view when where window with').split(' '));

const KINDS = ['', 'sql-comment', 'sql-string', 'sql-name', 'sql-number', 'sql-keyword'];

// The server refuses SQL over 64 KiB; a bigger paste is shown plain so it cannot stall the page.
const LIMIT = 65536;

export function highlightSql(sql: string): React.ReactNode[] {
	if (sql.length > LIMIT) return [sql];
	const out: React.ReactNode[] = [];
	let end = 0;
	for (const match of sql.matchAll(TOKEN)) {
		const kind = KINDS[match.findIndex((group, i) => i > 0 && group !== undefined)]!;
		if (kind === 'sql-keyword' && !KEYWORDS.has(match[0].toLowerCase())) continue;
		if (match.index > end) out.push(sql.slice(end, match.index));
		out.push(createElement('span', { key: match.index, className: kind }, match[0]));
		end = match.index + match[0].length;
	}
	out.push(sql.slice(end));
	return out;
}
