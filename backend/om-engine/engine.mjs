import { readFileSync } from 'node:fs';
import { loadPrompt } from '@openmaic/generation';

const templateRevision = '959909c5e20f22c85b759312b29d53135a0c59c6';

function checkInstallation() {
  const packageUrl = new URL('../package.json', import.meta.resolve('@openmaic/generation'));
  const { name, version } = JSON.parse(readFileSync(packageUrl, 'utf8'));
  const templates = ['requirements-to-outlines', 'slide-content', 'slide-actions'];

  for (const id of templates) {
    const prompt = loadPrompt(id);
    if (!prompt?.systemPrompt || !prompt.userPromptTemplate) {
      throw new Error(`Incomplete OpenMAIC template: ${id}`);
    }
  }

  return { name, version, templateRevision, node: process.version, templates };
}

try {
  if (process.argv[2] !== 'check') {
    throw new Error('Usage: node engine.mjs check');
  }
  console.log(JSON.stringify(checkInstallation()));
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
