// Made-up MySQL statements for the homepage's editor illustration. Nothing here is sent
// or run anywhere. Every statement carries its sequence number inside an identifier or a
// literal (name_1001), and no other text ends in _digits, so two statements from one
// sequence can never be the same text.

export type Kind = 'join' | 'cte' | 'exists' | 'window' | 'update' | 'delete' | 'insert' | 'alter' | 'index';

export interface Sample {
	kind: Kind;
	sql: string;
	n: number;
	// The application shows these kinds of review differently (key into appScreens.ts).
	screen: string;
	// What stands for each name in the captured screens.
	names: Record<string, string>;
}

export interface Schema {
	parent: string; one: string; label: string;
	child: string; many: string; fk: string; amount: string; date: string;
	open: string; closed: string;
}

const SCHEMAS: Schema[] = [
	{ parent: 'customers', one: 'customer', label: 'email', child: 'orders', many: 'order', fk: 'customer_id', amount: 'total_amount', date: 'created_at', open: 'pending', closed: 'cancelled' },
	{ parent: 'accounts', one: 'account', label: 'owner_name', child: 'transactions', many: 'transaction', fk: 'account_id', amount: 'amount', date: 'posted_at', open: 'held', closed: 'reversed' },
	{ parent: 'plans', one: 'plan', label: 'plan_name', child: 'subscriptions', many: 'subscription', fk: 'plan_id', amount: 'monthly_fee', date: 'renews_at', open: 'trial', closed: 'lapsed' },
	{ parent: 'merchants', one: 'merchant', label: 'trading_name', child: 'payments', many: 'payment', fk: 'merchant_id', amount: 'gross_amount', date: 'captured_at', open: 'authorised', closed: 'refunded' },
	{ parent: 'suppliers', one: 'supplier', label: 'supplier_name', child: 'invoices', many: 'invoice', fk: 'supplier_id', amount: 'balance_due', date: 'issued_on', open: 'unpaid', closed: 'void' },
	{ parent: 'warehouses', one: 'warehouse', label: 'site_code', child: 'stock_items', many: 'item', fk: 'warehouse_id', amount: 'quantity', date: 'counted_at', open: 'reserved', closed: 'retired' },
	{ parent: 'products', one: 'product', label: 'sku', child: 'shipments', many: 'shipment', fk: 'product_id', amount: 'units', date: 'shipped_at', open: 'packed', closed: 'returned' },
];

export const KINDS: Kind[] = ['join', 'update', 'cte', 'alter', 'exists', 'delete', 'window', 'insert', 'index'];

type Random = () => number;

const pick = <T>(random: Random, items: readonly T[]): T => items[Math.floor(random() * items.length)]!;
const two = (value: number) => String(value).padStart(2, '0');
const day = (random: Random) => `'${pick(random, [2025, 2026])}-${two(1 + Math.floor(random() * 12))}-${two(1 + Math.floor(random() * 28))}'`;

const since = (random: Random, column: string) => pick(random, [
	`${column} >= ${day(random)}`,
	`${column} >= CURRENT_DATE - INTERVAL ${pick(random, [7, 14, 30, 90])} DAY`,
	`${column} >= DATE_SUB(NOW(), INTERVAL ${pick(random, [3, 6, 12])} MONTH)`,
]);

export const BUILD: Record<Kind, (s: Schema, n: number, random: Random) => string> = {
	join(s, n, r) {
		const total = pick(r, ['SUM', 'AVG', 'MAX']);
		const name = `${total.toLowerCase()}_${s.amount}_${n}`;
		return [
			`SELECT p.${s.label},`,
			`       COUNT(*) AS ${s.many}_count,`,
			`       ${total}(c.${s.amount}) AS ${name}`,
			`FROM ${s.parent} AS p`,
			`JOIN ${s.child} AS c ON c.${s.fk} = p.id`,
			`WHERE ${since(r, `c.${s.date}`)}`,
			`GROUP BY p.id, p.${s.label}`,
			...(r() < .6 ? [`HAVING COUNT(*) > ${pick(r, [2, 5, 10])}`] : []),
			`ORDER BY ${name} DESC`,
			`LIMIT ${pick(r, [10, 25, 50])};`,
		].join('\n');
	},
	cte(s, n, r) {
		const cte = `recent_${s.child}_${n}`;
		return [
			`WITH ${cte} AS (`,
			`  SELECT ${s.fk}, SUM(${s.amount}) AS total`,
			`  FROM ${s.child}`,
			`  WHERE ${since(r, s.date)}`,
			`  GROUP BY ${s.fk}`,
			`)`,
			`SELECT p.${s.label}, r.total`,
			`FROM ${cte} AS r`,
			`JOIN ${s.parent} AS p ON p.id = r.${s.fk}`,
			`WHERE r.total > ${pick(r, [100, 500, 2500])}`,
			`ORDER BY r.total DESC;`,
		].join('\n');
	},
	exists(s, n, r) {
		const alias = `c_${n}`;
		return [
			`SELECT p.id, p.${s.label}`,
			`FROM ${s.parent} AS p`,
			`WHERE ${pick(r, ['NOT EXISTS', 'EXISTS'])} (`,
			`  SELECT 1`,
			`  FROM ${s.child} AS ${alias}`,
			`  WHERE ${alias}.${s.fk} = p.id`,
			`    AND ${since(r, `${alias}.${s.date}`)}`,
			`)`,
			`ORDER BY p.id;`,
		].join('\n');
	},
	window(s, n, r) {
		const name = `${pick(r, ['position', 'row_rank', 'seq'])}_${n}`;
		return [
			`SELECT c.id,`,
			`       c.${s.fk},`,
			`       c.${s.amount},`,
			`       ${pick(r, ['ROW_NUMBER', 'RANK', 'DENSE_RANK'])}() OVER (`,
			`         PARTITION BY c.${s.fk}`,
			`         ORDER BY c.${pick(r, [s.date, s.amount])} DESC`,
			`       ) AS ${name}`,
			`FROM ${s.child} AS c`,
			`WHERE c.status = '${pick(r, [s.open, s.closed])}';`,
		].join('\n');
	},
	update(s, n, r) {
		if (r() < .5) {
			return [
				`UPDATE ${s.child}`,
				`SET status = '${s.closed}',`,
				`    change_ref = 'chg_${n}'`,
				`WHERE status = '${s.open}'`,
				`  AND ${s.date} < ${day(r)};`,
			].join('\n');
		}
		const alias = `c_${n}`;
		return [
			`UPDATE ${s.child} AS ${alias}`,
			`JOIN ${s.parent} AS p ON p.id = ${alias}.${s.fk}`,
			`SET ${alias}.status = '${s.closed}'`,
			`WHERE p.closed_at IS NOT NULL`,
			`  AND ${alias}.status = '${s.open}';`,
		].join('\n');
	},
	delete(s, n, r) {
		const alias = `c_${n}`;
		if (r() < .5) {
			return [
				`DELETE ${alias}`,
				`FROM ${s.child} AS ${alias}`,
				`JOIN ${s.parent} AS p ON p.id = ${alias}.${s.fk}`,
				`WHERE p.closed_at < ${day(r)}`,
				`  AND ${alias}.status = '${s.closed}';`,
			].join('\n');
		}
		return [
			`DELETE FROM ${s.child}`,
			`WHERE status = '${s.closed}'`,
			`  AND ${s.date} < ${day(r)}`,
			`  AND (change_ref IS NULL OR change_ref <> 'keep_${n}')`,
			`ORDER BY id`,
			`LIMIT ${pick(r, [500, 1000, 5000])};`,
		].join('\n');
	},
	insert(s, n, r) {
		const columns = `id, ${s.fk}, ${s.amount}, ${s.date}`;
		return [
			`INSERT INTO ${s.child}_archive_${n}`,
			`  (${columns})`,
			`SELECT ${columns}`,
			`FROM ${s.child}`,
			`WHERE ${s.date} < ${day(r)}`,
			`  AND status = '${s.closed}';`,
		].join('\n');
	},
	// The application's map lists the column and the index by name, so these two make no
	// random choice: one captured map then fits every statement of the kind.
	alter(s, n) {
		return [
			`ALTER TABLE ${s.child}`,
			`  ADD COLUMN reviewed_at_${n} DATETIME NULL,`,
			`  ADD INDEX idx_${s.child}_reviewed_at_${n} (${s.fk}, reviewed_at_${n});`,
		].join('\n');
	},
	index(s, n) {
		return [
			`CREATE INDEX idx_${s.child}_${s.fk}_${s.date}_${n}`,
			`  ON ${s.child} (${s.fk}, ${s.date});`,
		].join('\n');
	},
};

// A stream of statements: the number only rises, and a kind never follows itself.
export function createSqlSource(random: Random = Math.random, first = 1001): () => Sample {
	let n = first;
	let previous: Kind | null = null;
	return () => {
		const kind: Kind = pick(random, KINDS.filter(item => item !== previous));
		previous = kind;
		const schema = pick(random, SCHEMAS);
		const number = n++;
		const sql = BUILD[kind](schema, number, random);
		const screen = (kind === 'update' || kind === 'delete') && sql.includes('\nJOIN') ? kind + ':join' : kind;
		return { kind, sql, n: number, screen, names: namesOf(schema, number) };
	};
}

export const namesOf = (s: Schema, n: number): Record<string, string> => ({
	zzfk_id: s.fk, zzlabel: s.label, zzamount: s.amount, zzclosed: s.closed, zzchild: s.child,
	zzdate: s.date, zzopen: s.open, zzmany: s.many, zzone: s.one, zzpar: s.parent, '999999': String(n),
});

export const fill = (template: string, names: Record<string, string>): string =>
	Object.entries(names).reduce((text, [from, to]) => text.replaceAll(from, to), template);
