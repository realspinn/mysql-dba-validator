// The connection profile form: its values, what is sent, and their checks. The connector
// checks everything again; these only say what is missing before a box is opened.
import type { AccessProfile, AccessSettings, AuthMethod, SshMethod, Transport } from '../../api/connector';

export const TRANSPORT_NAMES: Record<Transport, string> = {
	direct: 'Direct connection (including over a VPN)',
	ssh: 'SSH tunnel through a bastion',
};
export const AUTH_NAMES: Record<AuthMethod, string> = {
	password: 'MySQL username and password',
	aws_iam: 'AWS IAM (RDS and Aurora MySQL)',
	azure_entra: 'Microsoft Entra (Azure Database for MySQL)',
};
export const SSH_METHOD_NAMES: Record<SshMethod, string> = {
	key: 'Private key file', agent: 'SSH agent', password: 'SSH password',
};

export interface AccessForm {
	name: string; username: string; transport: Transport; auth: AuthMethod;
	sshHost: string; sshPort: string; sshUser: string; sshMethod: SshMethod;
	keyPath: string; certPath: string; agentFingerprint: string;
	clientCert: string; clientKey: string; awsRegion: string; awsProfile: string;
}

export const accessForm = (p: AccessProfile | null): AccessForm => ({
	name: p?.name ?? '', username: p?.username ?? '', transport: p?.transport ?? 'direct', auth: p?.auth ?? 'password',
	sshHost: p?.ssh?.host ?? '', sshPort: String(p?.ssh?.port ?? 22), sshUser: p?.ssh?.user ?? '', sshMethod: p?.ssh?.method ?? 'key',
	keyPath: p?.ssh?.key_path ?? '', certPath: p?.ssh?.cert_path ?? '', agentFingerprint: p?.ssh?.agent_fingerprint ?? '',
	clientCert: p?.client_cert_path ?? '', clientKey: p?.client_key_path ?? '',
	awsRegion: p?.aws_region ?? '', awsProfile: p?.aws_profile ?? '',
});

const orNull = (value: string) => value.trim() || null;

// Only the fields of the chosen path and sign-in are sent.
export function accessSettings(f: AccessForm, timeout: number | null): AccessSettings {
	const aws = f.auth === 'aws_iam';
	return {
		name: f.name.trim(), username: f.username.trim(), transport: f.transport, auth: f.auth,
		ssh: f.transport === 'ssh' ? {
			host: f.sshHost.trim(), port: Number(f.sshPort), user: f.sshUser.trim(), method: f.sshMethod,
			key_path: f.sshMethod === 'key' ? f.keyPath.trim() : null,
			cert_path: f.sshMethod === 'key' ? orNull(f.certPath) : null,
			agent_fingerprint: f.sshMethod === 'agent' ? f.agentFingerprint : null,
		} : null,
		client_cert_path: orNull(f.clientCert), client_key_path: orNull(f.clientKey),
		aws_region: aws ? f.awsRegion.trim() : null, aws_profile: aws ? orNull(f.awsProfile) : null,
		timeout,
	};
}

export function accessProblem(f: AccessForm): string {
	if (!f.name.trim()) return 'Give the profile a name.';
	if (f.transport === 'ssh') {
		const port = Number(f.sshPort);
		if (!f.sshHost.trim() || !f.sshUser.trim()) return 'Enter the SSH server and SSH user.';
		if (!Number.isInteger(port) || port < 1 || port > 65535) return 'Enter an SSH port from 1 to 65535.';
		if (f.sshMethod === 'key' && !f.keyPath.trim()) return 'Enter the path of the private key file.';
		if (f.sshMethod === 'agent' && !f.agentFingerprint) return 'Choose a key from the SSH agent.';
	}
	if (f.auth !== 'password' && !f.username.trim()) return 'Token sign-in needs the MySQL username.';
	if (f.auth === 'aws_iam' && !f.awsRegion.trim()) return 'Enter the AWS region.';
	if (!f.clientCert.trim() !== !f.clientKey.trim()) return 'Give both the client certificate and its key, or neither.';
	return '';
}
