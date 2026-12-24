import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { buildPrompt } from './prompt-loader.mjs';

const input = JSON.parse(readFileSync(0, 'utf8'));
const hash = createHash('sha256');
for (const file of ['system', 'user']) {
  hash.update(readFileSync(new URL(`./prompts/templates/course-handout/${file}.md`, import.meta.url)));
  hash.update('\0');
}
const prompt = buildPrompt('course-handout', { input });
process.stdout.write(JSON.stringify({ ...prompt, template: hash.digest('hex') }));
