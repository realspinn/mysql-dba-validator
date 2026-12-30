import { BrandMark, Icon, type ICONS } from '../shared/Icon';
import { appVersion } from '../shared/appInfo';
import { snowHint, type SeasonState } from '../shared/season';
import { prefersDark, THEME_CHOICES, type ThemeChoice } from '../shared/theme';

export type View = 'dashboard' | 'review' | 'map' | 'history' | 'performance' | 'locks' | 'settings';

type Item = { id: View; label: string; icon: keyof typeof ICONS };

export const NAV: { group: string; items: Item[] }[] = [
	{ group: '', items: [{ id: 'dashboard', label: 'Dashboard', icon: 'dashboard' }] },
	{ group: 'Review', items: [
		{ id: 'review', label: 'SQL review', icon: 'review' },
		{ id: 'map', label: 'Consequence map', icon: 'map' },
		{ id: 'history', label: 'History', icon: 'history' },
	] },
	{ group: 'Database diagnostics', items: [
		{ id: 'performance', label: 'Observed performance', icon: 'performance' },
		{ id: 'locks', label: 'Lock diagnostics', icon: 'locks' },
	] },
];
const SETTINGS: Item = { id: 'settings', label: 'Settings', icon: 'settings' };

interface Props {
	open: boolean; // the narrow-screen menu
	views: View[];
	view: View;
	onView: (view: View) => void;
	theme: ThemeChoice;
	onTheme: (choice: ThemeChoice) => void;
	ambient: boolean;
	onAmbient: () => void;
	season: SeasonState;
	onSnow: () => void;
	onCheckUpdates?: () => void; // the desktop app only
}

export function Sidebar({ open, views, view, onView, theme, onTheme, ambient, onAmbient, season, onSnow, onCheckUpdates }: Props) {
	const item = ({ id, label, icon }: Item) => (
		<button key={id} type="button" className="nav-item" aria-current={view === id ? 'page' : undefined} onClick={() => onView(id)}>
			<Icon name={icon} />{label}
		</button>
	);
	return (
		<aside id="sidebar" className={'sidebar' + (open ? ' open' : '')} aria-label="Application">
			<div className="brand">
				<BrandMark />
				<div><strong>MySQL DBA Validator</strong><span>Pre-execution SQL review</span></div>
			</div>
			<nav aria-label="Views">
				{NAV.map(({ group, items }) => {
					const shown = items.filter(i => views.includes(i.id));
					return shown.length > 0 && (
						<div className="nav-group" key={group}>
							{group && <span className="nav-heading">{group}</span>}
							{shown.map(item)}
						</div>
					);
				})}
			</nav>
			<div className="sidebar-foot">
				{views.includes('settings') && item(SETTINGS)}
				<div className="appearance">
					<div className="segmented" role="radiogroup" aria-label="Theme">
						{THEME_CHOICES.map(choice => (
							<button key={choice} type="button" role="radio" aria-checked={theme === choice} onClick={() => onTheme(choice)}
								title={choice === 'system' ? `Follows the system (now ${prefersDark() ? 'dark' : 'light'})` : undefined}>
								{choice[0]!.toUpperCase() + choice.slice(1)}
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
				<div className="version">
					<span>v{appVersion()}</span>
					{onCheckUpdates && <button type="button" className="check-updates" onClick={onCheckUpdates}>Check for updates</button>}
				</div>
			</div>
		</aside>
	);
}
