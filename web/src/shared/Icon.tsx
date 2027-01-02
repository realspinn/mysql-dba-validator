// Line icons drawn inline (no external asset), hidden from assistive technology.
export const ICONS = {
	dashboard: 'M4 4h7v7H4zM13 4h7v4h-7zM13 10h7v10h-7zM4 13h7v7H4z',
	review: 'M6 3h9l4 4v14H6zM14 3v5h5M9 12h7M9 16h5',
	map: 'M4 5h5v5H4zM15 14h5v5h-5zM15 4h5v5h-5zM9 7.5h6M6.5 10v6.5H15',
	performance: 'M4 20h16M7 16V9M12 16V5M17 16v-4',
	locks: 'M7 11V8a5 5 0 0 1 10 0v3M5 11h14v9H5zM12 15v2',
	history: 'M4.5 12a7.5 7.5 0 1 0 2.2-5.3M4 4v4h4M12 8v4.5l3 1.8',
	menu: 'M4 7h16M4 12h16M4 17h16',
	settings: 'M4 7h10M18 7h2M14 5v4M4 12h3M11 12h9M7 10v4M4 17h9M17 17h3M13 15v4',
	pause: 'M9 6v12M15 6v12',
	play: 'M8 5l11 7-11 7z',
	chevron: 'M9 6l6 6-6 6',
	snow: 'M12 3v18M4.2 7.5l15.6 9M19.8 7.5l-15.6 9M9.5 4.5 12 6.5l2.5-2M9.5 19.5l2.5-2 2.5 2',
	plus: 'M12 5v14M5 12h14',
	arrowDown: 'M12 6v10M7.5 11.5 12 16l4.5-4.5M7 19h10',
	check: 'M6.5 12.5l3.5 3.5 7.5-8',
	alert: 'M12 7.5v5.5M12 16.5v.5',
	external: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
} as const;

export function Icon({ name, className = 'icon' }: { name: keyof typeof ICONS; className?: string }) {
	return <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false" className={className}><path d={ICONS[name]} /></svg>;
}

// The same mark as the desktop icon and the web page (frontend/assets/logo-mark.svg).
// Drawn inline because the packaged app ships only favicon.svg from frontend/assets.
export function BrandMark({ className = 'brand-mark' }: { className?: string }) {
	return (
		<svg viewBox="0 0 64 64" className={className} aria-hidden="true" focusable="false">
			<rect width="64" height="64" rx="14" fill="#101418" />
			<rect x=".5" y=".5" width="63" height="63" rx="13.5" fill="none" stroke="#ffffff" strokeOpacity=".14" />
			<g fill="none" strokeWidth="4.5" strokeLinecap="round">
				<path d="M16 22c0-3.3 7.2-6 16-6s16 2.7 16 6-7.2 6-16 6-16-2.7-16-6z" stroke="#e9e4d8" />
				<path d="M16 32c0 3.3 7.2 6 16 6s16-2.7 16-6" stroke="#e9e4d8" opacity=".7" />
				<path d="M16 42c0 3.3 7.2 6 16 6s16-2.7 16-6" stroke="#c9a55c" />
			</g>
		</svg>
	);
}
