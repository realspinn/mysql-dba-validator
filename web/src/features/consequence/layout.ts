// Where each object sits on the map. Columns run from what the changed objects rely on
// (left), through the objects the statement names, to what depends on them (right).
import type { ConsequenceMap, MapEdge, MapNode } from '../../types/consequence';

export const NODE_W = 180;
export const NODE_H = 52;
const COLUMN_GAP = 132;
const ROW_GAP = 14;
const TOP = 34;
const PAD = 16;
export const GROUP_LIMIT = 8;
const GROUP_SHOWN = 6;

// The direction a change travels along a link: a foreign key is written child to parent,
// but a change to the parent is what reaches the child.
export const impactEnds = (edge: MapEdge): [string, string] =>
	edge.type === 'foreign_key' ? [edge.to, edge.from] : [edge.from, edge.to];

export function columnsOf(map: ConsequenceMap): Map<string, number> {
	const links = map.edges.filter(edge => edge.from !== 'statement').map(impactEnds).filter(([a, b]) => a !== b);
	const column = new Map<string, number>();
	for (const edge of map.edges) if (edge.from === 'statement' && edge.type === 'change') column.set(edge.to, 0);
	if (!column.size) for (const edge of map.edges) if (edge.from === 'statement') column.set(edge.to, 0);

	const spread = (from: 0 | 1, step: 1 | -1) => {
		let moved = false;
		for (let changed = true; changed;) {
			changed = false;
			for (const ends of links) {
				const near = column.get(ends[from]), far = ends[from === 0 ? 1 : 0];
				if (near !== undefined && !column.has(far)) {
					column.set(far, near + step);
					changed = moved = true;
				}
			}
		}
		return moved;
	};
	while (spread(0, 1) || spread(1, -1)) { /* until nothing else can be placed */ }
	for (const node of map.nodes) if (node.id !== 'statement' && !column.has(node.id)) column.set(node.id, 0);
	return column;
}

// Long names are shortened in the middle: the ends are what usually tell them apart.
export const shorten = (name: string, limit = 22) =>
	name.length <= limit ? name : name.slice(0, Math.ceil((limit - 1) / 2)) + '…' + name.slice(-Math.floor((limit - 1) / 2));

export interface Placed { node: MapNode; x: number; y: number }
export interface More { key: string; kind: string; hidden: number; x: number; y: number }
export interface Layout { placed: Map<string, Placed>; more: More[]; headings: { x: number; text: string }[]; width: number; height: number }

const HEADINGS: Record<string, string> = { '-1': 'Relied on', '0': 'Named in the statement', '1': 'Depends on it' };
const KIND_ORDER = ['table', 'view', 'trigger', 'index'];
const rank = (kind: string) => (KIND_ORDER.indexOf(kind) + 1) || KIND_ORDER.length + 1;

export function layoutMap(map: ConsequenceMap, expanded: ReadonlySet<string>, keep: string | null = null): Layout {
	const column = columnsOf(map);
	const numbers = [...new Set(column.values())].sort((a, b) => a - b);
	const placed = new Map<string, Placed>();
	const more: More[] = [];
	const headings: Layout['headings'] = [];
	let height = TOP;

	numbers.forEach((number, position) => {
		const x = PAD + position * (NODE_W + COLUMN_GAP);
		headings.push({ x, text: HEADINGS[String(number)] ?? (number < 0 ? 'Further back' : 'Further out') });
		const nodes = map.nodes.filter(node => column.get(node.id) === number)
			.sort((a, b) => rank(a.kind) - rank(b.kind) || a.label.localeCompare(b.label));
		let y = TOP;
		for (const kind of new Set(nodes.map(node => node.kind))) {
			const group = nodes.filter(node => node.kind === kind);
			const key = number + ':' + kind;
			const all = group.length <= GROUP_LIMIT || expanded.has(key);
			const shown = all ? group : group.filter((node, i) => i < GROUP_SHOWN || node.id === keep);
			for (const node of shown) {
				placed.set(node.id, { node, x, y });
				y += NODE_H + ROW_GAP;
			}
			if (group.length > shown.length) {
				more.push({ key, kind, hidden: group.length - shown.length, x, y });
				y += 30 + ROW_GAP;
			}
		}
		height = Math.max(height, y);
	});

	const width = PAD * 2 + numbers.length * NODE_W + Math.max(0, numbers.length - 1) * COLUMN_GAP;
	return { placed, more, headings, width, height };
}
