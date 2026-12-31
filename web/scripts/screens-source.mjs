// A fingerprint of the application's code, apart from the homepage's own. It is stored with
// the captured screens, so that changing the application without capturing them again is
// noticed (tests/screens.test.mjs). Stylesheets are left out: the homepage uses them live.
import { createHash } from 'node:crypto';
import { readdirSync, readFileSync } from 'node:fs';

const SRC = new URL('../src/', import.meta.url);

export function screensSource() {
	const hash = createHash('sha256');
	const files = readdirSync(SRC, { recursive: true })
		.map(name => name.replaceAll('\\', '/'))
		.filter(name => /\.tsx?$/.test(name) && !name.startsWith('home/'))
		.sort();
	for (const name of files) hash.update(name + '\n' + readFileSync(new URL(name, SRC), 'utf8').replaceAll('\r\n', '\n'));
	return hash.digest('hex').slice(0, 16);
}
