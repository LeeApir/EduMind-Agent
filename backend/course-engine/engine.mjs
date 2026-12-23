import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { validateScene } from '@openmaic/dsl';
import { loadGeneration } from './prompt-loader.mjs';

import { skillContract, skillActionContract, nativeSkill } from './native-skill.mjs';
import { threeAssetSet, threeContract, threeActionContract, nativeThree } from './native-three.mjs';
import { gameContentContract, gameActionContract, nativeGame } from './native-game.mjs';
import { codeLabContract, codeLabProfile, readCodeLab } from './code-lab.mjs';
import { preflight, summarizeOutline, planningContext } from './capabilities.mjs';
import { preserveTableResponse, TableResponseError } from './table-response.mjs';
import { readSimulationResponse, simulationContract, SimulationOutputError } from './simulation.mjs';
import { checkWidgetActions, checkWidgetItems, diagramContract, nativeDiagram, dataOnlyWidget, widgetActionInput, widgetData, WidgetActionError } from './widgets.mjs';

const {
  buildCompleteScene,
  buildPrompt,
  generateSceneActions,
  generateSceneContent,
  generateSceneOutlinesFromRequirements,
  loadPrompt,
  parseActionsFromStructuredOutput,
  parseJsonResponse,
} = await loadGeneration();

const diagramActionContract = '\nOnly use listed #IDs. widget_setState maps up to eight node IDs to boolean visibility.';
const templateRevision = '959909c5e20f22c85b759312b29d53135a0c59c6';

function checkInstallation(skillMode = false) {
  const packageUrl = new URL('../package.json', import.meta.resolve('@openmaic/generation'));
  const { name, version } = JSON.parse(readFileSync(packageUrl, 'utf8'));
  const templates = [
    'requirements-to-outlines', 'slide-content', 'slide-actions', 'quiz-content', 'quiz-actions',
    'code-content', 'simulation-content', 'diagram-content', 'game-content', 'visualization3d-content', 'interactive-actions',
  ];

  if (skillMode) templates.push('task-engine-outlines', 'procedural-skill-content');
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

function hasSpeech(actions) {
  return actions.some((action) => action.type === 'speech' && hasText(action.text));
}

async function generate() {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const lines = input[Symbol.asyncIterator]();
  const read = async () => JSON.parse((await lines.next()).value ?? 'null');
  let stage = 'input';
  let sceneOrder = null;
  let failure = 'generation_failed';
  let diagnostic;

  const askModel = async (system, user, images) => {
    try {
      if (images?.length) throw new Error('Unexpected model input images');
      send({ type: 'model_request', stage, sceneOrder, system, user });
      const response = await read();
      if (response?.type !== 'model_response' || response.stage !== stage
          || response.sceneOrder !== sceneOrder || !hasText(response.text)) {
        throw new Error('Model callback failed');
      }
      return response.text;
    } catch (error) {
      failure = 'model_callback_failed';
      throw error;
    }
  };

  try {
    const request = await read();
    if (request?.type !== 'generate' || !hasText(request.goal) || !hasText(request.stageId)) {
      throw new Error('Invalid generation request');
    }

    stage = 'outline';
    const checkpoint = request.checkpoint;
    const skillMode = request.taskEngineMode === true;
    if (checkpoint && Boolean(checkpoint.skillProfile) !== skillMode) throw new Error('Skill mode mismatch');
    try { checkInstallation(skillMode); } catch {
      failure = 'required_template_unavailable';
      throw new Error('Required template unavailable');
    }
    const vocational = skillMode && !checkpoint ? buildPrompt('task-engine-outlines', {
      requirement: request.goal, userProfile: '', pdfContent: 'None', availableImages: 'No images available',
      researchContext: 'None', teacherContext: '',
    }) : null;
    const result = checkpoint ? null : await generateSceneOutlinesFromRequirements(
      { requirement: request.goal },
      undefined,
      undefined,
      (system, user, images) => vocational
        ? askModel(vocational.system, vocational.user + planningContext.replace('No procedural-skill,', 'Procedural-skill is enabled for operational practice. No'), images)
        : askModel(system, user + planningContext, images),
    );
    if (!checkpoint && (!result.success || !result.data)) throw new Error('Outline generation failed');
    const { outlines, languageDirective, courseTitle } = checkpoint ?? result.data;
    const startOrder = checkpoint?.startOrder ?? 1;
    const priorNarration = checkpoint?.previousSpeeches ?? [];
    if (!Array.isArray(outlines) || !outlines.length
        || new Set(outlines.map(({ id }) => id)).size !== outlines.length
        || outlines.some(({ id, type, title, order }, index) =>
          !hasText(id) || !hasText(type) || !hasText(title) || order !== index + 1)
        || !Number.isInteger(startOrder) || startOrder < 1 || startOrder > outlines.length
        || !Array.isArray(priorNarration) || !priorNarration.every(hasText)
        || (checkpoint && (!hasText(languageDirective) || !hasText(courseTitle)))) {
      throw new Error('Invalid course outline');
    }
    const allTitles = outlines.map(({ title }) => title);
    const codeProfile = checkpoint ? checkpoint.codeProfile
      : outlines.some(outline => outline.type === 'interactive' && outline.widgetType === 'code')
      ? codeLabProfile : undefined;
    if (codeProfile && codeProfile !== codeLabProfile) throw new Error('Code profile unavailable');
    const gameProfile = outlines.some(o => o.type === 'interactive' && o.widgetType === 'game')
      && (!checkpoint || checkpoint.gameProfile)
      ? createHash('sha256').update(JSON.stringify([
        templateRevision, 'widget_html/v1', 'inline-v1', 'game-v1', gameContentContract, gameActionContract,
        loadPrompt('game-content'), loadPrompt('interactive-actions'),
      ])).digest('hex') : undefined;
    if (checkpoint && checkpoint.gameProfile !== gameProfile) throw new Error('Game profile unavailable');
    const threeProfile = outlines.some(o => o.type === 'interactive' && o.widgetType === 'visualization3d')
      && (!checkpoint || checkpoint.threeProfile)
      ? createHash('sha256').update(JSON.stringify([
        templateRevision, threeAssetSet, 'three-v1', threeContract, threeActionContract,
        loadPrompt('visualization3d-content'), loadPrompt('interactive-actions'),
      ])).digest('hex') : undefined;
    if (checkpoint && checkpoint.threeProfile !== threeProfile) throw new Error('3D profile unavailable');
    const skillProfile = skillMode ? createHash('sha256').update(JSON.stringify([
      templateRevision, 'skill-v1', skillContract, skillActionContract,
      loadPrompt('task-engine-outlines'), loadPrompt('procedural-skill-content'), loadPrompt('interactive-actions'),
    ])).digest('hex') : undefined;
    if (checkpoint && checkpoint.skillProfile !== skillProfile) throw new Error('Skill profile unavailable');
    const issues = preflight(outlines, request.goal, Boolean(checkpoint && !codeProfile), gameProfile, threeProfile, skillProfile);
    if (skillMode && !outlines.some(o => o.type === 'interactive' && o.widgetType === 'procedural-skill')) {
      issues.push({ order: 1, capability: 'procedural-skill-required' });
    } else if (skillMode && (outlines.length < 10 || outlines.length > 14 || outlines[0].type !== 'slide')) {
      issues.push({ order: 1, capability: 'procedural-skill-outline-shape' });
    }
    // A missing profile on an old checkpoint denotes the data-only renderer.
    const diagramProfile = outlines.some(o => o.widgetType === 'diagram')
      && (!checkpoint || checkpoint.diagramProfile)
      ? createHash('sha256').update(JSON.stringify([
        templateRevision, 'widget_html/v1', 'inline-v1', 'diagram-v1', diagramContract, diagramActionContract,
        loadPrompt('diagram-content'), loadPrompt('interactive-actions'),
      ])).digest('hex') : undefined;
    if (checkpoint && checkpoint.diagramProfile !== diagramProfile) {
      throw new Error('Diagram profile unavailable');
    }
    send({
      type: 'plan',
      courseTitle: courseTitle ?? allTitles[0].trim().slice(0, 120),
      languageDirective,
      outlines: outlines.map(outline => summarizeOutline(outline, gameProfile, threeProfile)),
      generationOutlines: outlines, diagramProfile, codeProfile, gameProfile, threeProfile, skillProfile,
      issues,
    });
    if (issues.length) {
      failure = 'unsupported_scene_type';
      throw new Error('Unsupported outline');
    }

    let previousSpeeches = priorNarration;
    for (const outline of outlines.slice(startOrder - 1)) {
      sceneOrder = outline.order;
      stage = 'scene-content';
      let native;
      let codeSource;
      let authoredElements;
      const simulationScene = outline.type === 'interactive' && outline.widgetType === 'simulation';
      const diagramScene = diagramProfile && outline.type === 'interactive' && outline.widgetType === 'diagram';
      const codeScene = codeProfile && outline.type === 'interactive' && outline.widgetType === 'code';
      const gameScene = gameProfile && outline.type === 'interactive' && outline.widgetType === 'game';
      const threeScene = threeProfile && outline.widgetType === 'visualization3d' && outline.type === 'interactive';
      const skillScene = skillProfile && outline.type === 'interactive' && outline.widgetType === 'procedural-skill';
      const nativeContract = skillScene ? skillContract : threeScene ? threeContract : gameScene
        ? gameContentContract + '\nPlanned player challenge: ' + outline.widgetOutline.challenge
        : codeScene ? codeLabContract
        : diagramScene ? diagramContract : simulationScene ? simulationContract : null;
      const generated = await generateSceneContent(outline, nativeContract ? async (system, user, images) => {
        const response = await askModel(system, user + nativeContract, images);
        try {
          if (codeScene) ({ data: native, source: codeSource } = readCodeLab(response, outline));
          else if (skillScene) native = nativeSkill(response, outline);
          else if (threeScene) native = nativeThree(response, outline);
          else if (gameScene) native = nativeGame(response, outline);
          else native = diagramScene ? nativeDiagram(response, outline) : readSimulationResponse(response);
        } catch (error) {
          if (codeScene) diagnostic = { reason: 'INVALID_WIDGET', field: 'content' };
          else if (diagramScene || gameScene || threeScene || skillScene) diagnostic = {
            reason: 'INVALID_WIDGET', field: error.field ?? 'html',
          };
          else if (error instanceof SimulationOutputError) failure = error.code;
          throw error;
        }
        // The native widget is validated as the browser will receive it. Keep the
        // upstream prompt and assembly without its separate classic-only parser.
        return '<!doctype html><html><body></body></html>';
      } : async (system, user, images) => {
        const text = await askModel(system, user, images);
        if (outline.type !== 'slide') return text;
        const authored = parseJsonResponse(text);
        authoredElements = authored?.elements;
        try {
          return preserveTableResponse(text, authored);
        } catch (error) {
          if (error instanceof TableResponseError) diagnostic = error.diagnostic;
          throw error;
        }
      }, { languageDirective, allowProceduralSkill: skillMode });
      if (diagnostic) throw new Error('Rejected scene content');
      // The upstream normalizer can drop a malformed element or replace its
      // type. Refuse partial slides rather than silently losing teaching data.
      if (Array.isArray(authoredElements) && generated?.elements) {
        const changed = authoredElements.findIndex((element, index) =>
          !element || element.type !== generated.elements[index]?.type);
        if (changed >= 0 || authoredElements.length !== generated.elements.length) {
          diagnostic = { reason: 'INVALID_ELEMENT', field: 'elements',
            ...(changed >= 0 ? { element: changed + 1 } : {}) };
          throw new Error('Incomplete element projection');
        }
      }
      const data = outline.type === 'interactive'
        ? native ?? widgetData(outline, request.goal, generated) : null;
      const content = data ? widgetActionInput(data, outline.widgetType) : generated;
      if (!(data || content?.elements?.length || content?.questions?.length)) {
        diagnostic = { reason: 'EMPTY_CONTENT', field: 'content' };
        throw new Error('Empty scene content');
      }

      stage = 'scene-actions';
      const elementTypes = new Map((content.elements ?? []).map(({ id, type }) => [id, type]));
      const invalidTarget = ({ type, elementId }) => (
        type === 'play_video' ? elementTypes.get(elementId) !== 'video'
          : ['spotlight', 'laser'].includes(type) && !elementTypes.has(elementId)
      );
      let invalidParsedAction = -1;
      let generatedSpeech = false;
      let rawWidgetActions;
      let parsedWidgetActions;
      const actions = await generateSceneActions(outline, content, async (system, user) => {
        const text = await askModel(system, skillScene ? user + skillActionContract : threeScene ? user + threeActionContract : gameScene ? user + gameActionContract : codeScene
          ? user + '\nUse only widget_highlight and widget_annotation with the listed #IDs. No execution, state changes or reveal actions.'
          : diagramScene
          ? user + diagramActionContract
          : simulationScene
          ? user + '\nFor widget targets use only actual #IDs. '
            + (data.variables.length
              ? 'Only use widget_setState for validated variables listed in the configuration above.'
              : 'No teacher state variables are available. Do not return a widget_setState action.')
          : user);
        let parsed;
        try {
          parsed = parseActionsFromStructuredOutput(text, data ? undefined : outline.type);
        } catch (error) {
          if (data) checkWidgetItems(text);
          throw error;
        }
        if (data) {
          rawWidgetActions = text;
          parsedWidgetActions = parsed;
        }
        if (!data) invalidParsedAction = parsed.findIndex(invalidTarget);
        generatedSpeech = hasSpeech(parsed);
        return text;
      }, {
        languageDirective,
        ctx: { pageIndex: sceneOrder, totalPages: outlines.length, allTitles, previousSpeeches },
      });
      if (!generatedSpeech || !hasSpeech(actions)) {
        diagnostic = { reason: 'MISSING_NARRATION', field: 'actions' };
        throw new Error('Missing generated narration');
      }

      stage = 'assembly';
      if (data) checkWidgetActions(data, parsedWidgetActions, rawWidgetActions);
      const scene = buildCompleteScene(outline, content, actions, request.stageId);
      // Check the model's targets before the upstream generator can replace
      // an unknown spotlight target with the first element.
      const invalidAction = invalidParsedAction >= 0 ? invalidParsedAction : actions.findIndex(invalidTarget);
      if (invalidAction >= 0) {
        diagnostic = { reason: 'INVALID_ACTION_TARGET', action: invalidAction + 1, field: 'elementId' };
        throw new Error('Invalid action target');
      }
      if (!scene || !validateScene(scene).valid) {
        diagnostic = { reason: 'INVALID_FIELDS' };
        throw new Error('Invalid assembled scene');
      }
      send({ type: 'scene', scene: data ? dataOnlyWidget(scene, data) : scene,
        ...(codeSource ? { codeSource } : {}) });
      previousSpeeches = actions.filter(({ type }) => type === 'speech').map(({ text }) => text);
    }
    send({ type: 'result', sceneCount: outlines.length });
  } catch (error) {
    if (error instanceof WidgetActionError) diagnostic = error.diagnostic;
    send({ type: 'error', stage, sceneOrder, code: failure, ...(diagnostic ? { diagnostic } : {}) });
    process.exitCode = 1;
  } finally {
    input.close();
  }
}

try {
  switch (process.argv[2]) {
    case 'check':
      send(checkInstallation(process.argv.includes("--task-engine")));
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
