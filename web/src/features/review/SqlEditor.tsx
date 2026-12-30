// The SQL to review: a plain textarea with line numbers, coloured by a copy of its text
// drawn exactly behind it. Ctrl/Cmd+Enter runs the review.
import { useMemo, useRef, useState } from 'react';
import { FitText } from '../../shared/FitText';
import { highlightSql } from '../../shared/sqlHighlight';

interface Props {
	value: string;
	onChange: (value: string) => void;
	onRun: () => void;
	running: boolean;
	note: string;
	textareaRef?: React.Ref<HTMLTextAreaElement>;
	onClear: () => void;
}

export function SqlEditor({ value, onChange, onRun, running, note, textareaRef, onClear }: Props) {
	const [copied, setCopied] = useState(false);
	const gutter = useRef<HTMLDivElement>(null);
	const paint = useRef<HTMLPreElement>(null);
	const lines = value.split('\n').length;
	const coloured = useMemo(() => highlightSql(value), [value]);

	const copy = async () => {
		try {
			await navigator.clipboard.writeText(value);
			setCopied(true);
			window.setTimeout(() => setCopied(false), 1400);
		} catch { /* clipboard not allowed: nothing copied */ }
	};

	return (
		<div className="panel editor-panel">
			<div className="toolbar">
				<span className="toolbar-title" id="sqlLabel">SQL</span>
				<span className="toolbar-meta">{lines} {lines === 1 ? 'line' : 'lines'} · {value.length.toLocaleString()} characters</span>
				<span className="spacer" />
				<button type="button" className="btn btn-quiet btn-sm" onClick={() => void copy()} disabled={!value}>{copied ? 'Copied' : 'Copy'}</button>
				<button type="button" className="btn btn-quiet btn-sm" onClick={onClear} disabled={!value}>Clear</button>
				<button type="button" className="btn btn-primary btn-sm" onClick={onRun} disabled={!value.trim() || running} aria-busy={running}>
					{running ? 'Reviewing…' : 'Review SQL'}
				</button>
			</div>
			<div className="editor">
				<div className="gutter" ref={gutter} aria-hidden="true">
					{Array.from({ length: lines }, (_, i) => <span key={i}>{i + 1}</span>)}
				</div>
				<div className="code">
					<pre ref={paint} aria-hidden="true">{coloured}{'\n'}</pre>
					<textarea id="sqlInput" ref={textareaRef} aria-labelledby="sqlLabel" spellCheck={false} wrap="off" value={value}
						placeholder={"UPDATE orders SET status = 'archived'\nWHERE created_at < '2025-01-01';"}
						onChange={e => onChange(e.target.value)}
						onScroll={e => {
							const { scrollTop, scrollLeft } = e.currentTarget;
							if (gutter.current) gutter.current.scrollTop = scrollTop;
							if (paint.current) paint.current.style.transform = `translate(${-scrollLeft}px, ${-scrollTop}px)`;
						}}
						onKeyDown={e => {
							if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); if (!running) onRun(); }
						}} />
				</div>
			</div>
			<div className="editor-status">
				<FitText className="mode-note" text={note} />
				<span className="hint"><kbd>Ctrl</kbd><kbd>Enter</kbd> to review</span>
			</div>
		</div>
	);
}
