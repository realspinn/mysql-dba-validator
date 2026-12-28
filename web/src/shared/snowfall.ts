// The falling snow: one canvas behind the page's content and one animation loop. Each
// flake has a depth, which sets its size, speed, strength and how far the wind moves it,
// so near and far read apart. Nothing is drawn while the page is hidden.

export interface Snowfall {
	setPaused: (paused: boolean) => void;
	destroy: () => void;
}

interface Flake { x: number; y: number; depth: number; sway: number; rate: number; phase: number }

const AREA_PER_FLAKE = 13000;  // CSS pixels of window for each flake
const SPRITE = 32;
// Snow this slow looks the same at 30 frames a second, for half the drawing.
const FRAME_MS = 1000 / 30 - 4;

export function createSnowfall(random: () => number = Math.random): Snowfall {
	const canvas = document.createElement('canvas');
	canvas.className = 'snow';
	canvas.setAttribute('aria-hidden', 'true');
	document.body.append(canvas);
	const context = canvas.getContext('2d');
	if (!context) return { setPaused() { }, destroy: () => canvas.remove() };

	let width = 0, height = 0, frame = 0, last = 0, elapsed = random() * 100;
	let flakes: Flake[] = [];

	// Soft dots drawn once: the far ones are faint and soft, the middle ones crisper, and
	// the few nearest soft again, as something close to the eye is.
	let sprites: HTMLCanvasElement[] = [];
	const paint = () => {
		// White would vanish on the light theme's warm white.
		const tone = document.documentElement.getAttribute('data-theme') === 'light' ? '112,135,170' : '255,255,255';
		sprites = [.15, .6, .25].map(core => {
			const sprite = document.createElement('canvas');
			sprite.width = sprite.height = SPRITE;
			const brush = sprite.getContext('2d')!;
			const fade = brush.createRadialGradient(SPRITE / 2, SPRITE / 2, 0, SPRITE / 2, SPRITE / 2, SPRITE / 2);
			fade.addColorStop(0, `rgba(${tone},1)`);
			fade.addColorStop(core, `rgba(${tone},.85)`);
			fade.addColorStop(1, `rgba(${tone},0)`);
			brush.fillStyle = fade;
			brush.fillRect(0, 0, SPRITE, SPRITE);
			return sprite;
		});
	};

	const flake = (y: number): Flake => {
		const depth = random() ** 1.7;  // most of them far away
		return { x: random() * width, y, depth, sway: 3 + random() * 14, rate: .35 + random() * .8, phase: random() * Math.PI * 2 };
	};

	const resize = () => {
		const was = { width, height };
		width = window.innerWidth;
		height = window.innerHeight;
		const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
		canvas.width = Math.round(width * ratio);
		canvas.height = Math.round(height * ratio);
		context.setTransform(ratio, 0, 0, ratio, 0, 0);
		for (const item of flakes) {
			item.x *= width / (was.width || width);
			item.y *= height / (was.height || height);
		}
		const count = Math.max(24, Math.min(110, Math.round(width * height / AREA_PER_FLAKE)));
		while (flakes.length < count) flakes.push(flake(random() * height));
		flakes.length = count;
		draw();
	};

	const draw = () => {
		context.clearRect(0, 0, width, height);
		for (const item of flakes) {
			const near = item.depth > .9;
			const size = (near ? 7 : 2) + item.depth * (near ? 3 : 5.5);
			context.globalAlpha = near ? .42 : .28 + item.depth * .55;
			context.drawImage(sprites[near ? 2 : item.depth > .4 ? 1 : 0]!,
				item.x + Math.sin(item.phase) * item.sway - size / 2, item.y - size / 2, size, size);
		}
	};

	const step = (time: number) => {
		frame = window.requestAnimationFrame(step);
		if (last && time - last < FRAME_MS) return;
		// A late frame moves the snow a little, never a jump.
		const seconds = last ? Math.min((time - last) / 1000, .05) : 0;
		last = time;
		elapsed += seconds;
		// Two slow waves that never quite line up: the wind turns without repeating.
		const wind = 11 * Math.sin(elapsed * .13) + 7 * Math.sin(elapsed * .047 + 1.7);
		for (const item of flakes) {
			item.y += (16 + item.depth * 48) * seconds;
			item.x += wind * (.35 + item.depth) * seconds;
			item.phase += item.rate * seconds;
			if (item.y > height + 10) Object.assign(item, flake(-10));
			else if (item.x < -20) item.x += width + 40;
			else if (item.x > width + 20) item.x -= width + 40;
		}
		draw();
	};

	const stop = () => {
		if (frame) window.cancelAnimationFrame(frame);
		frame = 0;
		last = 0;
	};
	const theme = new MutationObserver(() => { paint(); draw(); });
	theme.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
	window.addEventListener('resize', resize);
	paint();
	resize();
	frame = window.requestAnimationFrame(step);

	return {
		setPaused(paused) {
			if (paused) stop();
			else if (!frame) frame = window.requestAnimationFrame(step);
		},
		destroy() {
			stop();
			theme.disconnect();
			window.removeEventListener('resize', resize);
			canvas.remove();
		},
	};
}
