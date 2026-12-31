// What a connection test result says. Fixed wording: a stage is "passed" only when the
// connector reports that it completed.
import { CONNECTOR_ERROR_MESSAGES } from '../../api/messages';
import type { TestResult } from '../../api/connector';

export const STAGE_NAMES: Record<string, string> = {
	dns: 'DNS lookup matches the approved addresses',
	trust: 'Trusted certificates loaded',
	token: 'Sign-in token from the cloud tool',
	ssh_host: 'SSH server reached and its host key matches',
	ssh_auth: 'SSH sign-in',
	tcp: 'TCP connection',
	handshake: 'MySQL server handshake',
	tls: 'TLS and certificate verification',
	authentication: 'Sign-in',
};

export const STAGE_STATES: Record<string, string> = { passed: 'Passed', failed: 'Failed', not_reached: 'Not reached' };

export function testHeadline(result: TestResult): string {
	if (result.ok) return 'Signed in over verified ' + (result.tls_version ?? 'TLS') + '.';
	const failed = result.stages.find(s => s.status === 'failed');
	return 'Failed at: ' + (STAGE_NAMES[failed?.stage ?? ''] ?? 'an unknown stage') + '.';
}

export const testAdvice = (result: TestResult) => result.ok
	? 'Only the sign-in was checked. Databases, privileges and read-only access were not. No SQL was sent.'
	: (result.code && CONNECTOR_ERROR_MESSAGES[result.code]) || 'The connection could not be completed.';

export const testTime = (result: TestResult) => new Date(result.at * 1000).toLocaleString();
