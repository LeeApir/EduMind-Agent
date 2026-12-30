import { registerHooks } from 'node:module';
import { fileURLToPath } from 'node:url';

const directory = fileURLToPath(new URL('./prompts/', import.meta.url));
const entry = import.meta.resolve('@openmaic/generation');
const loader = new URL('./prompts/loader.js', entry).href;
const upstream = await import(loader);

// OM 0.3.28 imports its loader through prompts/index.js. Redirect only that
// edge, before evaluating generation, leaving the original loader callable.
const index = new URL('./prompts/index.js', entry).href;
const sceneGenerator = new URL('./scene-generator.js', entry).href;
const scriptValidator = new URL('./interactive-script-validator.js', entry).href;
const diagramAdmission = new URL('./diagram-admission.mjs', import.meta.url).href;
export const { interpolateVariables, processConditionalBlocks } = upstream;
export const loadSnippet = id => upstream.loadSnippet(id, directory);
export const processSnippets = text => upstream.processSnippets(text, directory);

export function loadPrompt(id) {
  if (!/^[a-z0-9-]+$/.test(id)) throw new Error('Invalid prompt ID');
  const prompt = upstream.loadPrompt(id, directory);
  if (!prompt?.systemPrompt || !prompt.userPromptTemplate) {
    throw new Error(`Incomplete EduMind template: ${id}`);
  }
  return prompt;
}

export function buildPrompt(id, variables) {
  const prompt = upstream.buildPrompt(id, variables, directory);
  if (!prompt?.system || !prompt.user) throw new Error(`Incomplete EduMind template: ${id}`);
  return prompt;
}

export async function loadGeneration() {
  const hook = registerHooks({
    resolve(specifier, context, nextResolve) {
      const result = nextResolve(specifier, context);
      if (context.parentURL === index && result.url === loader) {
        return { ...result, url: import.meta.url };
      }
      if (context.parentURL === sceneGenerator && result.url === scriptValidator) {
        return { ...result, url: diagramAdmission };
      }
      return result;
    },
  });
  try {
    const generation = await import('@openmaic/generation');
    if (generation.loadPrompt !== loadPrompt || generation.buildPrompt !== buildPrompt) {
      throw new Error('OpenMAIC prompt loader binding failed');
    }
    return generation;
  } finally {
    hook.deregister();
  }
}
