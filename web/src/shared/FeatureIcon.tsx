// The application's own feature icons: a coloured tile with a white drawing of the thing
// the feature works with. Drawn inline and hidden from assistive technology, because the
// name always stands beside them.

const ART = {
	// A gauge with its needle.
	dashboard: {
		tile: '#c8702c',
		art: <>
			<path d="M5 16a7 7 0 0 1 14 0" />
			<path d="M12 16l3.4-4.2" />
			<circle cx="12" cy="16" r="1.4" className="fi-solid" />
			<path d="M6.6 12.2l1 .7M12 9v1.3M17.4 12.2l-1 .7" />
		</>,
	},
	// A SQL script under a magnifying glass.
	review: {
		tile: '#3d78c2',
		art: <>
			<path d="M13.5 19H6V5h7.5L17 8.500V11" />
			<path d="M13 5v4h4M8.500 12h3.500M8.500 15h2" />
			<circle cx="15.2" cy="15.2" r="2.9" />
			<path d="M17.3 17.3L19.5 19.5" />
		</>,
	},
	// One change and what it reaches.
	map: {
		tile: '#7359cf',
		art: <>
			<path d="M9 12h2.500c1.500 0 1-5 3.500-5M11.500 12c1.500 0 1 5 3.500 5M11.500 12H15" />
			<rect x="4" y="9.500" width="5" height="5" rx="1.2" className="fi-solid" />
			<circle cx="17.2" cy="7" r="2.1" />
			<circle cx="17.2" cy="12" r="1.5" className="fi-solid" />
			<circle cx="17.2" cy="17" r="2.1" />
		</>,
	},
	// A clock wound back.
	history: {
		tile: '#4a8a60',
		art: <>
			<path d="M6.2 9.200A6.500 6.500 0 1 1 5.500 12" />
			<path d="M5.200 5.800v3.800H9" />
			<path d="M12 8.500V12l2.800 1.800" />
		</>,
	},
	// Measurements with their trend.
	performance: {
		tile: '#22867b',
		art: <>
			<path d="M4.500 5v14h15" />
			<path d="M8 19v-4M11.500 19v-6M15 19v-3M18.500 19v-8" />
			<path d="M7 11l4-3.500 3.500 2 4.500-4" />
		</>,
	},
	// A padlock and its keyhole.
	locks: {
		tile: '#bf4b45',
		art: <>
			<path d="M8.200 11V8.500a3.800 3.800 0 0 1 7.600 0V11" />
			<rect x="6" y="11" width="12" height="8.500" rx="2" />
			<circle cx="12" cy="14.400" r="1.3" className="fi-solid" />
			<path d="M12 15.500v1.800" />
		</>,
	},
	// A gear.
	settings: {
		tile: '#68665f',
		art: <>
			<circle cx="12" cy="12" r="2.4" />
			<path d="M10.600 4.500h2.800l.4 2 1.400.8 1.900-.7 1.400 2.400-1.500 1.400v1.600l1.500 1.400-1.400 2.400-1.900-.7-1.400.8-.4 2h-2.800l-.4-2-1.400-.8-1.900.7-1.4-2.4 1.5-1.4v-1.6L5.500 9l1.4-2.4 1.9.7 1.4-.8z" />
		</>,
	},
} as const;

export type Feature = keyof typeof ART;

export function FeatureIcon({ name, className = 'feature-icon' }: { name: Feature; className?: string }) {
	const { tile, art } = ART[name];
	return (
		<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false" className={className}>
			<rect width="24" height="24" rx="6" fill={tile} stroke="none" />
			{art}
		</svg>
	);
}
