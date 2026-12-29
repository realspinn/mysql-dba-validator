// The add and edit form of a saved connection: its values and their checks.
import type { Connection } from '../../api/connector';

export const ENVIRONMENTS = ['', 'Development', 'Test', 'Staging', 'Production'];

export interface ConnectionForm {
	name: string; environment: string; host: string; port: string; trust: string;
	caFile: File | null; username: string; password: string; remember: boolean; database: string; timeout: string;
}

export const emptyForm = (): ConnectionForm => ({
	name: '', environment: '', host: '', port: '3306', trust: 'system', caFile: null,
	username: '', password: '', remember: false, database: '', timeout: '3',
});

export const formOf = (c: Connection): ConnectionForm => ({
	...emptyForm(), name: c.display_name ?? c.target_id, environment: c.environment, host: c.host,
	port: String(c.port), trust: c.trust === 'unknown' ? 'system' : c.trust, username: c.username,
	database: c.database, timeout: String(c.connect_timeout),
});

// A change to any of these is a new destination, approved again in the Windows box.
export const destinationChanged = (form: ConnectionForm, c: Connection) =>
	form.host.trim().toLowerCase() !== c.host.toLowerCase() || Number(form.port) !== c.port
	|| form.trust !== c.trust || (form.trust === 'bundle' && form.caFile !== null);

export type FormErrors = Partial<Record<keyof ConnectionForm, string>>;

export function checkForm(form: ConnectionForm, existing: Connection | null): FormErrors {
	const errors: FormErrors = {};
	const port = Number(form.port), timeout = Number(form.timeout);
	if (!form.name.trim()) errors.name = 'Give the connection a name.';
	if (!form.host.trim()) errors.host = 'Enter the server\'s host name.';
	else if (/[\s/:]/.test(form.host.trim())) errors.host = 'Enter a host name only, without a port or address prefix.';
	if (!Number.isInteger(port) || port < 1 || port > 65535) errors.port = 'Enter a port from 1 to 65535.';
	if (!Number.isInteger(timeout) || timeout < 3 || timeout > 30) errors.timeout = 'Enter 3 to 30 seconds.';
	if (form.trust === 'bundle' && !form.caFile && existing?.trust !== 'bundle') errors.caFile = 'Choose the CA bundle file (PEM certificates).';
	if (form.password && !form.username.trim()) errors.username = 'Enter the username for this password.';
	// The saved password stays only while the username and destination do.
	const kept = existing?.saved_login === 'saved' && form.username.trim() === existing.username && !destinationChanged(form, existing);
	if (form.remember && !form.password && !kept) errors.password = 'Enter the password to save.';
	return errors;
}
