// One switch for the homepage's automatic motion. It runs while the tab is visible and
// the system does not ask for reduced motion. <html data-motion="on|off"> carries that
// to the stylesheet, and each watched visual gets .in-view while it is on screen.
// Without this script nothing moves.

export interface Motion {
	running: () => boolean;
	watch: (element: Element, seen?: (inView: boolean) => void) => void;
	onChange: (listener: () => void) => void;
}

export function createMotion(): Motion {
	const root = document.documentElement;
	const reduce = window.matchMedia('(prefers-reduced-motion: reduce)');
	const listeners: (() => void)[] = [];
	const seen = new Map<Element, ((inView: boolean) => void) | undefined>();
	const running = () => !reduce.matches && !document.hidden;

	const update = () => {
		root.setAttribute('data-motion', running() ? 'on' : 'off');
		listeners.forEach(listener => listener());
	};
	document.addEventListener('visibilitychange', update);
	reduce.addEventListener('change', update);

	const observer = new IntersectionObserver(entries => {
		for (const entry of entries) {
			entry.target.classList.toggle('in-view', entry.isIntersecting);
			seen.get(entry.target)?.(entry.isIntersecting);
		}
	}, { threshold: .15 });
	update();

	return {
		running,
		watch(element, listener) {
			element.classList.add('watch');
			seen.set(element, listener);
			observer.observe(element);
		},
		onChange(listener) { listeners.push(listener); },
	};
}
