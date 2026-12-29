// A confirmation the user must answer, as a native modal <dialog>: focus stays inside
// it, Escape cancels, and Cancel has the focus.
import { useCallback, useEffect, useRef, useState } from 'react';

export interface Question { title: string; text: string; action: string }
export type Confirm = (question: Question) => Promise<boolean>;

export function useConfirm(): [Confirm, React.ReactNode] {
	const [open, setOpen] = useState<Question | null>(null);
	const answer = useRef<(yes: boolean) => void>(() => undefined);
	const dialog = useRef<HTMLDialogElement>(null);

	const ask = useCallback<Confirm>(question => new Promise(resolve => {
		answer.current(false); // a question still open is cancelled
		answer.current = resolve;
		setOpen(question);
	}), []);
	useEffect(() => { if (open && !dialog.current?.open) dialog.current?.showModal(); }, [open]);
	const close = (yes: boolean) => {
		answer.current(yes);
		answer.current = () => undefined;
		dialog.current?.close(); // puts the focus back where it was
		setOpen(null);
	};

	return [ask, open && (
		<dialog ref={dialog} className="panel confirm" aria-labelledby="confirmTitle" aria-describedby="confirmText"
			onCancel={e => { e.preventDefault(); close(false); }}>
			<h2 id="confirmTitle">{open.title}</h2>
			<p id="confirmText">{open.text}</p>
			<div className="row">
				<button type="button" className="btn btn-secondary" autoFocus onClick={() => close(false)}>Cancel</button>
				<button type="button" className="btn btn-primary" onClick={() => close(true)}>{open.action}</button>
			</div>
		</dialog>
	)];
}
