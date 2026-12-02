import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { validateScene } from '@openmaic/dsl';
import {
  buildCompleteScene,
  generateSceneActions,
  generateSceneContent,
  generateSceneOutlinesFromRequirements,
  loadPrompt,
} from '@openmaic/generation';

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

function send(message) {
  process.stdout.write(`${JSON.stringify(message)}\n`);
}

function hasText(value) {
  return typeof value === 'string' && value.trim().length > 0;
}

async function generate() {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const lines = input[Symbol.asyncIterator]();
  const read = async () => JSON.parse((await lines.next()).value ?? 'null');
  let stage = 'input';
  let modelCallbackFailed = false;
  let answeredStage;

  const askModel = async (system, user) => {
    try {
      send({ type: 'model_request', stage, system, user });
      const response = await read();
      if (response?.type !== 'model_response' || response.stage !== stage || !hasText(response.text)) {
        throw new Error('Model callback failed');
      }
      answeredStage = stage;
      return response.text;
    } catch (error) {
      modelCallbackFailed = true;
      throw error;
    }
  };

  try {
    const request = await read();
    if (request?.type !== 'generate' || !hasText(request.goal) || !hasText(request.stageId)) {
      throw new Error('Invalid generation request');
    }

    stage = 'outline';
    const result = await generateSceneOutlinesFromRequirements(
      { requirement: request.goal },
      undefined,
      undefined,
      askModel,
    );
    if (!result.success || !result.data) {
      throw new Error('Outline generation failed');
    }
    const { outlines, languageDirective, courseTitle } = result.data;
    const pageIndex = outlines.findIndex((item) => item.type === 'slide');
    const outline = outlines[pageIndex];
    if (!outline || !hasText(outline.title)) {
      throw new Error('No slide outline');
    }

    stage = 'scene-content';
    const content = await generateSceneContent(outline, askModel, { languageDirective });
    if (!content?.elements?.length) {
      throw new Error('Empty slide content');
    }

    stage = 'scene-actions';
    const actions = await generateSceneActions(outline, content, askModel, {
      languageDirective,
      ctx: {
        pageIndex: pageIndex + 1,
        totalPages: outlines.length,
        allTitles: outlines.map((item) => item.title),
        previousSpeeches: [],
      },
    });
    if (answeredStage !== stage) {
      throw new Error('Slide actions were not generated');
    }

    stage = 'assembly';
    const scene = buildCompleteScene(outline, content, actions, request.stageId);
    const elementTypes = new Map(content.elements.map(({ id, type }) => [id, type]));
    const targetedActions = actions.filter(
      ({ type }) => type === 'spotlight' || type === 'laser' || type === 'play_video',
    );
    if (
      !validateScene(scene).valid
      || !actions.some((action) => action.type === 'speech' && hasText(action.text))
      || targetedActions.some(({ type, elementId }) => (
        type === 'play_video' ? elementTypes.get(elementId) !== 'video' : !elementTypes.has(elementId)
      ))
    ) {
      throw new Error('Invalid assembled scene');
    }
    send({
      type: 'result', courseTitle: courseTitle ?? outline.title, languageDirective, outline, scene,
    });
  } catch {
    const code = modelCallbackFailed ? 'model_callback_failed' : 'generation_failed';
    send({ type: 'error', stage, code });
    process.exitCode = 1;
  } finally {
    input.close();
  }
}

try {
  switch (process.argv[2]) {
    case 'check':
      send(checkInstallation());
      break;
    case 'generate':
      await generate();
      break;
    default:
      throw new Error('Usage: node engine.mjs check|generate');
  }
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
