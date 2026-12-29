// Update notice and, in the packaged Windows app, the in-app download and install. The
// ring and bar show the bytes actually received; nothing is installed until the user
// chooses Install and confirms.
import { useCallback, useEffect, useRef, useState } from 'react';
import { postUpdate } from '../api/local';
import { appVersion } from '../shared/appInfo';
import { readPreferences } from '../shared/preferences';
import type { Json } from '../api/http';
import { Icon } from '../shared/Icon';
import {
	confirmUpdated, downloadOffer, megabytes, noFileDetail, readDismissed, releaseSummary, RELEASE_PAGE, saveDismissed,
	savePending, UPDATE_VERSION, type Offer,
} from './updates';

const POLL_MS = 400;

// Asks the backend and follows the answer only if no download was started on this page
// since it was asked: an older answer (an idle resume, a late poll or Cancel) must not
// end a newer download.
function ask(action: 'progress' | 'cancel', starts: { current: number }, follow: (snapshot: Json | null) => void) {
	const at = starts.current;
	void postUpdate(action).then(snapshot => { if (starts.current === at) follow(snapshot); });
}

interface Stage {
	stage: 'available' | 'downloading' | 'verifying' | 'ready' | 'confirm' | 'applied' | 'failed' | 'updated' | 'checked';
	title: string;
	text: string;
	detail: string;
	progress: number | null; // fraction of real bytes, or null for "not measured"
}

// What the status or check answer offers, or null. Only a newer version whose link is the
// official release page.
function offerFrom(data: Json): Offer | null {
	const current = typeof data.current === 'string' && UPDATE_VERSION.test(data.current) ? data.current : '';
	const version = data.state === 'update_available' && typeof data.version === 'string' && UPDATE_VERSION.test(data.version) ? data.version : '';
	if (!version || data.url !== RELEASE_PAGE + version) return null;
	const installed = data.installed === true;
	return { version, current, download: downloadOffer(data.download, version, installed), installed,
		canApply: data.can_apply === true, summary: releaseSummary(data.summary) };
}

const readyDetail = (o: Offer) => o.canApply
	? 'Choose Install when you are ready. Your saved settings are kept.'
	: o.installed ? 'Close MySQL DBA Validator, then run the setup file. Your saved settings are kept.'
		: 'Close MySQL DBA Validator, extract the ZIP, then open MySQL-DBA-Validator.exe in the new folder. Your saved settings are kept.';

const confirmDetail = (o: Offer) => 'The app will close. Windows asks you to confirm, because the app is not code signed: choose Run. The prompt may be behind this window or on the taskbar. ' + (o.installed
	? 'Then the setup window opens. If you cancel setup, open the app again from the Start menu.'
	: 'The new version is unpacked into a new folder beside this one and opened; this folder is kept. Your existing shortcuts still open this folder.');

export function UpdateNotice({ checkRequest }: { checkRequest: number }) {
	const [offer, setOffer] = useState<Offer | null>(null);
	const [stage, setStage] = useState<Stage | null>(null);
	const [hidden, setHidden] = useState(true);
	const [starting, setStarting] = useState(false);
	const dismissedHere = useRef('');
	const timer = useRef(0);
	const starts = useRef(0);
	const offerRef = useRef<Offer | null>(null);
	const stageRef = useRef<Stage | null>(null);
	offerRef.current = offer;
	stageRef.current = stage;

	const showOffer = useCallback((o: Offer, note = '') => {
		offerRef.current = o;
		setOffer(o);
		const d = o.download;
		const detail = d ? d.platform + ' · ' + megabytes(d.size) + (d.inApp ? '' : ' · downloaded by your browser')
			: noFileDetail(o.installed);
		setStage({ stage: 'available', title: 'Update available', progress: 0, detail: note || detail,
			text: 'MySQL DBA Validator ' + o.version + (o.current ? ' · you have ' + o.current : '') });
		setHidden(false);
	}, []);

	const later = () => {
		if (offerRef.current) { dismissedHere.current = offerRef.current.version; saveDismissed(offerRef.current.version); }
		setHidden(true);
	};

	// Shows the backend's download state and keeps polling while it is under way: one
	// timer at a time, and a failed poll during a download is tried again.
	const follow = useCallback((snapshot: Json | null) => {
		window.clearTimeout(timer.current);
		const o = offerRef.current;
		if (!o) return;
		const poll = () => { timer.current = window.setTimeout(() => ask('progress', starts, follow), POLL_MS); };
		if (!snapshot) {
			const now = stageRef.current?.stage;
			if (now === 'downloading' || now === 'verifying') poll();
			return;
		}
		// Idle carries no version: the app restarted (or cancelled) during a download.
		if (snapshot.stage === 'idle') {
			const now = stageRef.current?.stage;
			if (now === 'downloading' || now === 'verifying') showOffer(o, 'The download stopped. Nothing was changed. Try again.');
			return;
		}
		if (snapshot.version !== o.version) return;
		const received = Number.isSafeInteger(snapshot.received) ? snapshot.received as number : 0;
		const total = Number.isSafeInteger(snapshot.total) && (snapshot.total as number) > 0 ? snapshot.total as number : 0;
		const text = 'MySQL DBA Validator ' + o.version;
		if (snapshot.stage === 'downloading') {
			const fraction = total ? Math.min(1, received / total) : null;
			setStage({ stage: 'downloading', title: 'Downloading update', text, progress: fraction,
				detail: total ? megabytes(received) + ' of ' + megabytes(total) + ' · ' + Math.floor((fraction ?? 0) * 100) + '%' : megabytes(received) });
			poll();
		} else if (snapshot.stage === 'verifying') {
			setStage({ stage: 'verifying', title: 'Verifying download', text, progress: null,
				detail: 'Checking the size, the SHA-256 digest from GitHub and the file contents.' });
			poll();
		} else if (snapshot.stage === 'ready') {
			savePending(o.version);
			setStage({ stage: 'ready', title: 'Ready to install', text: text + ' · verified', progress: 1, detail: readyDetail(o) });
		} else if (snapshot.stage === 'failed') {
			const message = typeof snapshot.message === 'string' && snapshot.message.length <= 200 ? snapshot.message : 'The update could not be downloaded.';
			setStage({ stage: 'failed', title: 'Update not downloaded', text, progress: 0, detail: message });
		} else if (snapshot.stage === 'cancelled') {
			showOffer(o, 'Download cancelled. Nothing was changed.');
		}
	}, [showOffer]);

	const startDownload = async () => {
		const at = ++starts.current;
		setStarting(true);
		const snapshot = await postUpdate('download');
		setStarting(false);
		if (starts.current !== at) return;
		if (snapshot && snapshot.error === 'update_download_running') ask('progress', starts, follow);
		else if (snapshot && typeof snapshot.stage === 'string') follow(snapshot);
		else if (offerRef.current) showOffer(offerRef.current, 'The download could not be started. Try again.');
	};

	const apply = async () => {
		const o = offerRef.current;
		if (!o) return;
		setStarting(true);
		const answer = await postUpdate('apply');
		setStarting(false);
		const text = 'MySQL DBA Validator ' + o.version;
		if (answer?.stage === 'applied') {
			setStage({ stage: 'applied', title: 'Closing to install', text, progress: null,
				detail: answer.kind === 'setup'
					? 'Finish the setup window, then open the app and it confirms the new version.'
					: 'The new version opens in a new browser tab. You can close this one.' });
		} else {
			const message = typeof answer?.message === 'string' && answer.message.length <= 200
				? answer.message : 'The update could not be started. Nothing was changed.';
			// The app says "failed" when it deleted a bad or missing file: download it again.
			setStage(answer?.stage === 'failed'
				? { stage: 'failed', title: 'Update not installed', text, progress: 0, detail: message }
				: { stage: 'ready', title: 'Ready to install', text: text + ' · verified', progress: 1, detail: message });
		}
	};

	// "Check for updates" in the sidebar.
	useEffect(() => {
		if (!checkRequest) return;
		let active = true;
		void postUpdate('check').then(data => {
			const now = stageRef.current?.stage;
			if (!active) return;
			setHidden(false);
			if (now === 'downloading' || now === 'verifying' || now === 'ready' || now === 'confirm' || now === 'applied') return;
			const o = data && offerFrom(data);
			if (o) {
				showOffer(o);
				if (o.download?.inApp) ask('progress', starts, follow);
				return;
			}
			const state = data?.state;
			const current = typeof data?.current === 'string' && UPDATE_VERSION.test(data.current) ? data.current : '';
			setStage({ stage: 'checked', progress: state === 'up_to_date' ? 1 : 0, detail: '',
				title: state === 'up_to_date' ? 'You are up to date' : state === 'disabled' ? 'Update check is off' : 'Could not check for updates',
				text: state === 'up_to_date' ? 'MySQL DBA Validator ' + current + ' is the latest version.'
					: state === 'disabled' ? 'MDV_UPDATE_CHECK=off is set.' : 'Check your internet connection and try again in a minute.' });
		});
		return () => { active = false; };
	}, [checkRequest, follow, showOffer]);

	useEffect(() => {
		let active = true;
		if (!readPreferences().checkUpdates) { // a change of the choice applies at the next start
			// No request that could reach GitHub: an installed update is confirmed from this page's version.
			const current = appVersion();
			if (confirmUpdated(current)) {
				setOffer({ version: current, current, download: null, installed: false, canApply: false, summary: [] });
				setStage({ stage: 'updated', title: 'Update complete', text: 'MySQL DBA Validator ' + current + ' is running.', detail: '', progress: 1 });
				setHidden(false);
			}
			return () => { window.clearTimeout(timer.current); };
		}
		void postUpdate('status').then(data => {
			if (!active || !data) return;
			const current = typeof data.current === 'string' && UPDATE_VERSION.test(data.current) ? data.current : '';
			if (confirmUpdated(current)) {
				setOffer({ version: current, current, download: null, installed: false, canApply: false, summary: [] });
				setStage({ stage: 'updated', title: 'Update complete', text: 'MySQL DBA Validator ' + current + ' is running.', detail: '', progress: 1 });
				setHidden(false);
				return;
			}
			const o = offerFrom(data);
			if (!o || o.version === dismissedHere.current || o.version === readDismissed()) return;
			showOffer(o);
			// A download started earlier (or in another tab) carries on where it is.
			if (o.download?.inApp) ask('progress', starts, follow);
		});
		return () => { active = false; window.clearTimeout(timer.current); };
	}, [follow, showOffer]);

	if (hidden || !stage) return null;
	const percent = stage.progress === null ? 0 : Math.min(100, Math.max(0, stage.progress * 100));
	const busy = stage.stage === 'downloading' || stage.stage === 'verifying';
	const cancel = () => ask('cancel', starts, follow);
	const glyph = stage.stage === 'ready' || stage.stage === 'confirm' || stage.stage === 'updated' || (stage.stage === 'checked' && stage.progress === 1) ? 'check' : stage.stage === 'failed' ? 'alert' : 'arrowDown';

	return (
		<section className="panel update-notice" data-stage={stage.stage} aria-labelledby="updateTitle">
			<div className={'update-progress' + (stage.progress === null ? ' indeterminate' : '')} role="progressbar"
				aria-label="Update download" aria-valuemin={0} aria-valuemax={100}
				aria-valuenow={stage.progress === null ? undefined : Math.round(stage.progress * 100)}>
				<svg className="update-ring" viewBox="0 0 40 40" aria-hidden="true">
					<circle className="ring-track" cx="20" cy="20" r="17" />
					<circle className="ring-value" cx="20" cy="20" r="17" pathLength="100" style={{ strokeDashoffset: 100 - percent }} />
				</svg>
				<Icon name={glyph} className="update-glyph" />
			</div>
			<div className="update-body">
				<h2 id="updateTitle">{stage.title}</h2>
				<span>{stage.text}</span>
				{stage.detail && <span className="update-note">{stage.detail}</span>}
				{stage.stage === 'available' && !!offer?.summary.length && (
					<ul className="update-summary">{offer.summary.map((line, i) => <li key={i}>{line}</li>)}</ul>
				)}
			</div>
			<div className="update-actions">
				{offer && stage.stage !== 'checked' && (
					<a className="docs-link" href={RELEASE_PAGE + offer.version} target="_blank" rel="noopener noreferrer">Release notes</a>
				)}
				{stage.stage === 'updated' || stage.stage === 'checked' || stage.stage === 'applied'
					? <button type="button" className="btn btn-secondary btn-sm" onClick={() => setHidden(true)}>Close</button>
					: busy ? <button type="button" className="btn btn-secondary btn-sm" onClick={cancel}>Cancel</button>
						: stage.stage === 'confirm'
							? <button type="button" className="btn btn-quiet btn-sm" disabled={starting}
								onClick={() => setStage({ ...stage, stage: 'ready', title: 'Ready to install', detail: readyDetail(offer!) })}>Back</button>
							: <button type="button" className="btn btn-quiet btn-sm" onClick={later}>Later</button>}
				{stage.stage === 'available' && offer?.download && !offer.download.inApp && (
					<a className="btn btn-primary btn-sm" href={offer.download.url} download onClick={() => savePending(offer.version)}>Download</a>
				)}
				{stage.stage === 'available' && offer?.download?.inApp && (
					<button type="button" className="btn btn-primary btn-sm" disabled={starting} onClick={() => void startDownload()}>Update</button>
				)}
				{stage.stage === 'failed' && <button type="button" className="btn btn-primary btn-sm" disabled={starting} onClick={() => void startDownload()}>Try again</button>}
				{stage.stage === 'ready' && offer?.canApply && (
					<button type="button" className="btn btn-primary btn-sm"
						onClick={() => setStage({ ...stage, stage: 'confirm', title: 'Install ' + offer.version + '?', detail: confirmDetail(offer) })}>Install</button>
				)}
				{stage.stage === 'ready' && (
					<button type="button" className={'btn btn-sm ' + (offer?.canApply ? 'btn-quiet' : 'btn-primary')}
						onClick={() => void postUpdate('show')}>Show in folder</button>
				)}
				{stage.stage === 'confirm' && <button type="button" className="btn btn-primary btn-sm" disabled={starting} onClick={() => void apply()}>Install and close</button>}
			</div>
			<span className="visually-hidden" role="status">{stage.title}. {stage.text}</span>
		</section>
	);
}
