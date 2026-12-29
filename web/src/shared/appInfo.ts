// The running version is the one the server stamped on this page's own script address.
import { DESKTOP, PUBLIC_DEMO } from './environment';

export const REPOSITORY = 'https://github.com/realspinn/mysql-dba-validator';

export function appVersion(): string {
	for (const script of document.querySelectorAll<HTMLScriptElement>('script[src]')) {
		const match = /[?&]v=(\d+\.\d+\.\d+)$/.exec(script.getAttribute('src') ?? '');
		if (match) return match[1]!;
	}
	return 'unknown';
}

export const runtimeName = () => PUBLIC_DEMO ? 'Online demo' : DESKTOP ? 'Windows application' : 'Local server in a browser';
