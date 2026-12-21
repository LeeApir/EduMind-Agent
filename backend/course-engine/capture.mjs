import { capture, verify } from './prompt-check.mjs';

const records = await capture(process.argv[2] ?? import.meta.dirname);
if (process.argv[3] === 'marked') verify(records);
process.stdout.write(JSON.stringify(records));
