// Use the same repair engine as OM parseJsonResponse, but return text.
// JSON.parse would discard duplicate keys before the handout admission check.
import { readFileSync } from 'node:fs';
import { jsonrepair } from 'jsonrepair';

try {
  process.stdout.write(jsonrepair(readFileSync(0, 'utf8')));
} catch {
  process.exitCode = 1;
}
