// The seasonal state for the workspace (shared/season.ts draws the snow itself).
import { useEffect, useRef, useState } from 'react';
import { createSeason, type Season, type SeasonState } from '../shared/season';

const QUIET: SeasonState = { control: false, on: false, reduced: false, greeting: false };

export function useSeason() {
	const [state, setState] = useState(QUIET);
	const season = useRef<Season | null>(null);
	useEffect(() => {
		season.current = createSeason(setState);
		return () => season.current?.destroy();
	}, []);
	return { ...state, toggle: () => season.current?.toggle(), dismissGreeting: () => season.current?.dismissGreeting() };
}
