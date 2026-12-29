// One line of text in a box of fixed size. A long value is shrunk to fit, down to a
// minimum size, then cut with an ellipsis; the whole value stays in the accessible
// text and in the tooltip. Measured only when the text or the box changes.
import { useLayoutEffect, useRef, useState } from 'react';

const MIN_SCALE = 0.82;

export function FitText({ text, className }: { text: string; className?: string }) {
	const box = useRef<HTMLSpanElement>(null);
	const inner = useRef<HTMLSpanElement>(null);
	const [cut, setCut] = useState(false);

	useLayoutEffect(() => {
		const outer = box.current!, value = inner.current!;
		const fit = () => {
			value.style.fontSize = '';
			const room = outer.clientWidth, needed = outer.scrollWidth; // an inline child has no width of its own
			const scale = needed > room && room > 0 ? Math.max(MIN_SCALE, room / needed) : 1;
			value.style.fontSize = scale < 1 ? Math.floor(scale * 100) / 100 + 'em' : '';
			setCut(outer.scrollWidth > room);
		};
		fit();
		const observer = new ResizeObserver(fit);
		observer.observe(outer); // the box's size does not depend on the font size inside it
		return () => observer.disconnect();
	}, [text]);

	return (
		<span ref={box} className={'fit' + (className ? ' ' + className : '')} title={text} tabIndex={cut ? 0 : undefined}>
			<span ref={inner}>{text}</span>
		</span>
	);
}
