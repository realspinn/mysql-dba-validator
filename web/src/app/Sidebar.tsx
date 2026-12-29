import { BrandMark, Icon, type ICONS } from '../shared/Icon';
import { FitText } from '../shared/FitText';
import { snowHint, type SeasonState } from '../shared/season';
import { prefersDark, THEME_CHOICES, type ThemeChoice } from '../shared/theme';

export type View = 'dashboard' | 'review' | 'map' | 'performance' | 'locks' | 'settings';

export const NAV: { id: View; label: string; icon: keyof typeof ICONS }[] = [
	{ id: 'dashboard', label: 'Dashboard', icon: 'dashboard' },
	{ id: 'review', label: 'SQL review', icon: 'review' },
	{ id: 'map', label: 'Consequence map', icon: 'map' },
	{ id: 'performance', label: 'Observed performance', icon: 'performance' },
	{ id: 'locks', label: 'Lock diagnostics', icon: 'locks' },
	{ id: 'settings', label: 'Settings', icon: 'settings' },
];

interface Props {
	views: View[];
	view: View;
	onView: (view: View) => void;
	onNewReview: () => void;
	context: string;
	contextOn: boolean;
	theme: ThemeChoice;
	onTheme: (choice: ThemeChoice) => void;
	ambient: boolean;
	onAmbient: () => void;
	season: SeasonState;
	onSnow: () => void;
	onCheckUpdates?: () => void; // the desktop app only
}

export function Sidebar({ views, view, onView, onNewReview, context, contextOn, theme, onTheme, ambient, onAmbient, season, onSnow, onCheckUpdates }: Props) {
	return (
		<aside className="sidebar" aria-label="Application">
			<div className="brand">
				<BrandMark />
				<div><strong>MySQL DBA Validator</strong><span>Pre-execution SQL review</span></div>
			</div>
			<nav aria-label="Views">
				{NAV.filter(item => views.includes(item.id)).map(item => (
					<button key={item.id} type="button" className="nav-item" aria-current={view === item.id ? 'page' : undefined}
						onClick={() => onView(item.id)}>
						<Icon name={item.icon} />{item.label}
					</button>
				))}
			</nav>
			<button type="button" className="btn btn-primary new-review" onClick={onNewReview}><Icon name="plus" />New SQL review</button>
			<div className="sidebar-foot">
				<div className="context-chip" aria-live="polite">
					<span className={'dot' + (contextOn ? ' on' : '')} aria-hidden="true" />
					<div><span className="eyebrow">Context</span><strong><FitText text={context} /></strong></div>
				</div>
				<div className="appearance">
					<div className="segmented" role="radiogroup" aria-label="Theme">
						{THEME_CHOICES.map(choice => (
							<button key={choice} type="button" role="radio" aria-checked={theme === choice} onClick={() => onTheme(choice)}>
								{choice === 'system' ? `System (${prefersDark() ? 'dark' : 'light'})` : choice[0]!.toUpperCase() + choice.slice(1)}
							</button>
						))}
					</div>
					{season.control && (
						<button type="button" id="snowToggle" className="season-toggle" aria-label="Snowfall" title={snowHint(season)}
							aria-pressed={season.on} aria-disabled={season.reduced || undefined} onClick={onSnow}>
							<Icon name="snow" />
						</button>
					)}
				</div>
				<button type="button" className="btn btn-quiet btn-sm ambient-toggle" aria-pressed={!ambient} onClick={onAmbient}>
					<Icon name={ambient ? 'pause' : 'play'} />
					{ambient ? 'Pause background motion' : 'Resume background motion'}
				</button>
				{onCheckUpdates && (
					<button type="button" className="btn btn-quiet btn-sm check-updates" onClick={onCheckUpdates}>
						<Icon name="arrowDown" />Check for updates
					</button>
				)}
			</div>
		</aside>
	);
}
