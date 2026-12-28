// The drawing: objects as buttons over an SVG layer of links. A solid line is a link that
// was confirmed, a dashed one is possible. Arrows point towards what depends on what.
import { useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react';
import type { ConsequenceMap, MapEdge } from '../../types/consequence';
import { impactEnds, layoutMap, NODE_H, NODE_W, shorten } from './layout';
import { LINK_NAME, words, type Selection } from './parts';

const ZOOM = [0.6, 0.75, 0.85, 0.9, 1, 1.15, 1.3];

interface Drawn { edges: { edge: MapEdge; index: number }[]; d: string; x: number; y: number; from: string; to: string }

export function MapGraph({ map, selection, onSelect }: {
	map: ConsequenceMap;
	selection: Selection;
	onSelect: (selection: Selection) => void;
}) {
	const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
	const [zoom, setZoom] = useState(1);
	const scroller = useRef<HTMLDivElement>(null);
	const drag = useRef<{ x: number; y: number; left: number; top: number } | null>(null);
	const picked = selection?.type === 'node' ? selection.id : null;
	const layout = useMemo(() => layoutMap(map, expanded, picked), [map, expanded, picked]);

	const lines = useMemo(() => {
		const pairs = new Map<string, Drawn>();
		let x: number, y: number;
		map.edges.forEach((edge, index) => {
			if (edge.from === 'statement') return;
			const [from, to] = impactEnds(edge);
			const a = layout.placed.get(from), b = layout.placed.get(to);
			if (!a || !b) return;
			const key = from + '>' + to;
			const found = pairs.get(key);
			if (found) { found.edges.push({ edge, index }); return; }
			const ay = a.y + NODE_H / 2, by = b.y + NODE_H / 2;
			let d: string;
			if (b.x > a.x) {
				const x1 = a.x + NODE_W, x2 = b.x - 2, bend = (x2 - x1) / 2;
				d = `M${x1} ${ay}C${x1 + bend} ${ay} ${x2 - bend} ${by} ${x2} ${by}`;
				x = x1 + bend; y = (ay + by) / 2;
			} else {
				// Same column or backwards: loop out to the right of both.
				const x1 = a.x + NODE_W, x2 = b.x + NODE_W + 2, out = Math.max(x1, x2) + 56;
				const end = from === to ? by + 16 : by;
				d = `M${x1} ${ay - (from === to ? 16 : 0)}C${out} ${ay - 16} ${out} ${end} ${x2} ${end}`;
				x = out - 10; y = (ay + end) / 2;
			}
			pairs.set(key, { edges: [{ edge, index }], d, x, y, from, to });
		});
		// Put each label where its line is furthest from the others: near the end that is not shared.
		const drawn = [...pairs.values()];
		for (const line of drawn) {
			const a = layout.placed.get(line.from)!, b = layout.placed.get(line.to)!;
			if (b.x <= a.x) continue;
			const fansOut = drawn.filter(other => other.from === line.from).length > 1;
			const fansIn = drawn.filter(other => other.to === line.to).length > 1;
			const t = fansOut ? 0.55 : fansIn ? 0.45 : 0.5;
			const x1 = a.x + NODE_W, x2 = b.x - 2, u = 1 - t;
			x = x1 + (x2 - x1) * (1.5 * u * u * t + 1.5 * u * t * t + t * t * t);
			line.x = x;
			line.y = (a.y + NODE_H / 2) * (u * u * u + 3 * u * u * t) + (b.y + NODE_H / 2) * (3 * u * t * t + t * t * t);
		}
		return drawn;
	}, [map, layout]);

	const selectedEdge = selection?.type === 'edge' ? selection.index : null;
	const lit = (line: Drawn) => picked === line.from || picked === line.to || line.edges.some(item => item.index === selectedEdge);
	const quiet = (picked !== null && lines.some(lit)) || selectedEdge !== null;

	const step = (by: number) => setZoom(current => ZOOM[Math.min(ZOOM.length - 1, Math.max(0, ZOOM.indexOf(current) + by))]!);
	const fit = () => {
		const width = scroller.current?.clientWidth ?? layout.width;
		setZoom([...ZOOM].reverse().find(value => layout.width * value <= width) ?? ZOOM[0]!);
	};
	// Start fitted to the space available, without going below a readable size.
	useLayoutEffect(() => {
		const box = scroller.current;
		const width = box?.clientWidth ?? layout.width;
		const start = [...ZOOM].reverse().find(value => value <= 1 && value >= 0.85 && layout.width * value <= width) ?? 0.85;
		setZoom(start);
		// Where the named objects would be out of sight, open on them.
		const named = layout.headings.find(heading => heading.text === 'Named in the statement');
		if (box && named && (named.x + NODE_W + 100) * start > width) requestAnimationFrame(() => box.scrollLeft = (named.x - 12) * start);
	}, [map]); // eslint-disable-line react-hooks/exhaustive-deps

	const down = (event: PointerEvent<HTMLDivElement>) => {
		if (event.pointerType !== 'mouse' || (event.target as Element).closest('button')) return;
		const box = event.currentTarget;
		drag.current = { x: event.clientX, y: event.clientY, left: box.scrollLeft, top: box.scrollTop };
		box.setPointerCapture(event.pointerId);
	};
	const move = (event: PointerEvent<HTMLDivElement>) => {
		if (!drag.current) return;
		event.currentTarget.scrollLeft = drag.current.left - (event.clientX - drag.current.x);
		event.currentTarget.scrollTop = drag.current.top - (event.clientY - drag.current.y);
	};

	const changesOn = (id: string) => map.changes.filter(change => change.table && 'table:' + change.table === id).map(change => change.label);
	const label = (id: string) => layout.placed.get(id)?.node.label ?? id;

	return (
		<div className="cmap-canvas">
			<div className="cmap-tools">
				<p className="cmap-legend">
					<span className="cmap-key solid" aria-hidden="true" />Confirmed
					<span className="cmap-key dashed" aria-hidden="true" />Possible
					<span>Arrows point to what depends on an object.</span>
				</p>
				<div className="cmap-zoom" role="group" aria-label="Zoom">
					<button type="button" onClick={() => step(-1)} disabled={zoom === ZOOM[0]} aria-label="Zoom out">−</button>
					<span aria-live="polite">{Math.round(zoom * 100)}%</span>
					<button type="button" onClick={() => step(1)} disabled={zoom === ZOOM[ZOOM.length - 1]} aria-label="Zoom in">+</button>
					<button type="button" onClick={fit}>Fit width</button>
				</div>
			</div>
			<div className="cmap-scroll" ref={scroller} tabIndex={0} role="region" aria-label="Map drawing. Scroll to move around."
				onPointerDown={down} onPointerMove={move} onPointerUp={() => drag.current = null} onPointerCancel={() => drag.current = null}>
				<div className="cmap-stage" style={{ width: layout.width * zoom, height: layout.height * zoom }}>
					<div style={{ width: layout.width, height: layout.height, transform: `scale(${zoom})` }}>
						<svg width={layout.width} height={layout.height} aria-hidden="true" className={quiet ? 'quiet' : undefined}>
							<defs>
								{['cmapArrow', 'cmapArrowLit'].map(id => (
									<marker key={id} id={id} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="8" markerHeight="8"
										markerUnits="userSpaceOnUse" orient="auto"><path d="M0 0 8 4 0 8z" /></marker>
								))}
							</defs>
							{lines.map(line => {
								const possible = line.edges.every(item => item.edge.certainty === 'possible');
								return (
									<g key={line.from + line.to} className={(possible ? 'possible' : '') + (lit(line) ? ' lit' : '')}>
										<path className="cmap-line" d={line.d} markerEnd={`url(#${lit(line) ? 'cmapArrowLit' : 'cmapArrow'})`} />
										<path className="cmap-hit" d={line.d} onClick={() => onSelect({ type: 'edge', index: line.edges[0]!.index })} />
									</g>
								);
							})}
						</svg>
						{layout.headings.map(heading => <span key={heading.x} className="cmap-column" style={{ left: heading.x }}>{heading.text}</span>)}
						{[...layout.placed.values()].map(({ node, x, y }) => {
							const changes = changesOn(node.id);
							return (
								<button key={node.id} type="button" aria-pressed={picked === node.id}
									className={'cmap-node' + (changes.length ? ' changed' : '') + (node.found === false ? ' missing' : '')}
									style={{ left: x, top: y, width: NODE_W, height: NODE_H }} title={node.label}
									aria-label={[node.label, words(node.kind), node.found === false ? 'not found' : '', ...changes].filter(Boolean).join(', ')}
									onClick={() => onSelect(picked === node.id ? null : { type: 'node', id: node.id })}>
									<span className="cmap-name mono">{shorten(node.label)}</span>
									<span className="cmap-sub">
										{words(node.kind)}{node.found === false ? ' · not found' : changes.length ? ' · ' + changes.join(', ') : ''}
									</span>
								</button>
							);
						})}
						{lines.map(line => {
							const first = line.edges[0]!;
							const name = (LINK_NAME[first.edge.type] ?? words(first.edge.type))
								+ (line.edges.length > 1 ? ` ×${line.edges.length}` : '');
							return (
								<button key={line.from + line.to} type="button" style={{ left: line.x, top: line.y }}
									className={'cmap-link' + (lit(line) ? ' lit' : '')}
									aria-pressed={line.edges.some(item => item.index === selectedEdge)}
									aria-label={`Link: ${label(first.edge.from)} ${first.edge.relation} ${label(first.edge.to)}`
										+ (first.edge.certainty === 'possible' ? ' (possible)' : '')}
									onClick={() => onSelect({ type: 'edge', index: first.index })}>{name}</button>
							);
						})}
						{layout.more.map(item => (
							<button key={item.key} type="button" className="cmap-more" style={{ left: item.x, top: item.y, width: NODE_W }}
								onClick={() => setExpanded(current => new Set([...current, item.key]))}>
								Show {item.hidden} more {words(item.kind)}{item.hidden === 1 ? '' : item.kind === 'index' ? 'es' : 's'}
							</button>
						))}
					</div>
				</div>
			</div>
		</div>
	);
}
