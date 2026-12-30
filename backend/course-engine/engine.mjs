import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createInterface } from 'node:readline';
import { validateScene } from '@openmaic/dsl';
import { loadGeneration } from './prompt-loader.mjs';
import { withDiagramAdmission } from './diagram-admission.mjs';

import { skillContract, skillActionContract, nativeSkill } from './native-skill.mjs';
import { threeAssetSet, threeContract, threeActionContract, nativeThree } from './native-three.mjs';
import { gameContentContract, gameActionContract, nativeGame } from './native-game.mjs';
import { codeLabContract, codeLabProfile, readCodeLab } from './code-lab.mjs';
import { autoSkillPlanningContext, preflight, summarizeOutline, planningContext } from './capabilities.mjs';
import { preserveTableResponse, TableResponseError } from './table-response.mjs';
import { readSimulationResponse, simulationContract, SimulationOutputError } from './simulation.mjs';
import { checkWidgetActions, checkWidgetItems, diagramContract, nativeDiagramPrompt, NativeDiagramValidationError, nativeDiagram, safeDiagramActions, dataOnlyWidget, widgetActionInput, widgetData, WidgetActionError } from './widgets.mjs';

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

function checkInstallation(skillMode = false, autoSkill = false) {
  const packageUrl = new URL('../package.json', import.meta.resolve('@openmaic/generation'));
  const { name, version } = JSON.parse(readFileSync(packageUrl, 'utf8'));
  const templates = [
    'requirements-to-outlines', 'slide-content', 'slide-actions', 'quiz-content', 'quiz-actions',
    'code-content', 'simulation-content', 'diagram-content', 'game-content', 'visualization3d-content', 'interactive-actions',
  ];

  if (skillMode) templates.push('task-engine-outlines');
  if (skillMode || autoSkill) templates.push('procedural-skill-content');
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

async function makePlan(request, askModel, state) {
  state.stage = 'outline';
  const checkpoint = request.checkpoint;
  const skillMode = request.taskEngineMode === true;
  const autoSkill = !skillMode && request.autoProceduralSkill === true;
  if (checkpoint && !autoSkill && Boolean(checkpoint.skillProfile) !== skillMode) throw new Error('Skill mode mismatch');
  try { checkInstallation(skillMode, autoSkill); } catch {
    state.failure = 'required_template_unavailable';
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
      : askModel(system, user + (autoSkill ? autoSkillPlanningContext : planningContext), images),
  );
  if (!checkpoint && (!result.success || !result.data)) throw new Error('Outline generation failed');
  const { outlines, languageDirective, courseTitle } = checkpoint ?? result.data;
  const startOrder = checkpoint?.startOrder ?? 1;
  const previousSpeeches = checkpoint?.previousSpeeches ?? [];
  if (!Array.isArray(outlines) || !outlines.length
      || new Set(outlines.map(({ id }) => id)).size !== outlines.length
      || outlines.some(({ id, type, title, order }, index) =>
        !hasText(id) || !hasText(type) || !hasText(title) || order !== index + 1)
      || !Number.isInteger(startOrder) || startOrder < 1 || startOrder > outlines.length
      || !Array.isArray(previousSpeeches) || !previousSpeeches.every(hasText)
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
  const hasSkillScene = outlines.some(o => o.type === 'interactive' && o.widgetType === 'procedural-skill');
  const skillProfile = skillMode || (autoSkill && hasSkillScene) ? createHash('sha256').update(JSON.stringify([
    templateRevision, 'skill-v1', skillContract, skillActionContract,
    loadPrompt(skillMode ? 'task-engine-outlines' : 'requirements-to-outlines'),
    loadPrompt('procedural-skill-content'), loadPrompt('interactive-actions'),
    ...(autoSkill ? [autoSkillPlanningContext] : []),
  ])).digest('hex') : undefined;
  if (checkpoint && checkpoint.skillProfile !== skillProfile) throw new Error('Skill profile unavailable');
  const issues = preflight(outlines, request.goal, Boolean(checkpoint && !codeProfile), gameProfile, threeProfile, skillProfile);
  if (skillMode && !hasSkillScene) {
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
  return {
    type: 'plan',
    courseTitle: courseTitle ?? allTitles[0].trim().slice(0, 120),
    languageDirective,
    outlines: outlines.map(outline => summarizeOutline(outline, gameProfile, threeProfile)),
    generationOutlines: outlines, diagramProfile, codeProfile, gameProfile, threeProfile, skillProfile,
    issues,
  };
}

function profileFlags(outline, plan) {
  const { diagramProfile, codeProfile, gameProfile, threeProfile, skillProfile } = plan;
  const simulationScene = outline.type === 'interactive' && outline.widgetType === 'simulation';
  const diagramScene = diagramProfile && outline.type === 'interactive' && outline.widgetType === 'diagram';
  const codeScene = codeProfile && outline.type === 'interactive' && outline.widgetType === 'code';
  const gameScene = gameProfile && outline.type === 'interactive' && outline.widgetType === 'game';
  const threeScene = threeProfile && outline.widgetType === 'visualization3d' && outline.type === 'interactive';
  const skillScene = skillProfile && outline.type === 'interactive' && outline.widgetType === 'procedural-skill';
  return { simulationScene, diagramScene, codeScene, gameScene, threeScene, skillScene };
}

async function makeContent(outline, plan, goal, askModel, state) {
  state.stage = 'scene-content';
  const { languageDirective } = plan;
  const { simulationScene, diagramScene, codeScene, gameScene, threeScene, skillScene } =
    profileFlags(outline, plan);
  let native;
  let codeSource;
  let authoredElements;
  if (diagramScene) return makeDiagramContent(outline, languageDirective, askModel, state);
  const nativeContract = skillScene ? skillContract : threeScene ? threeContract : gameScene
    ? gameContentContract + '\nPlanned player challenge: ' + outline.widgetOutline.challenge
    : codeScene ? codeLabContract : simulationScene ? simulationContract : null;
  const generated = await generateSceneContent(outline, nativeContract ? async (system, user, images) => {
    const response = await askModel(system, user + nativeContract, images);
    try {
      if (codeScene) ({ data: native, source: codeSource } = readCodeLab(response, outline));
      else if (skillScene) native = nativeSkill(response, outline);
      else if (threeScene) native = nativeThree(response, outline);
      else if (gameScene) native = nativeGame(response, outline);
      else native = readSimulationResponse(response);
    } catch (error) {
      if (codeScene) state.diagnostic = { reason: 'INVALID_WIDGET', field: 'content' };
      else if (gameScene || threeScene || skillScene) state.diagnostic = {
        reason: 'INVALID_WIDGET', field: error.field ?? 'html',
      };
      else if (error instanceof SimulationOutputError) state.failure = error.code;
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
      if (error instanceof TableResponseError) state.diagnostic = error.diagnostic;
      throw error;
    }
  }, { languageDirective, allowProceduralSkill: Boolean(plan.skillProfile) });
  if (state.diagnostic) throw new Error('Rejected scene content');
  // The upstream normalizer can drop a malformed element or replace its
  // type. Refuse partial slides rather than silently losing teaching data.
  if (Array.isArray(authoredElements) && generated?.elements) {
    const changed = authoredElements.findIndex((element, index) =>
      !element || element.type !== generated.elements[index]?.type);
    if (changed >= 0 || authoredElements.length !== generated.elements.length) {
      state.diagnostic = { reason: 'INVALID_ELEMENT', field: 'elements',
        ...(changed >= 0 ? { element: changed + 1 } : {}) };
      throw new Error('Incomplete element projection');
    }
  }
  const data = outline.type === 'interactive'
    ? native ?? widgetData(outline, goal, generated) : null;
  const content = data ? widgetActionInput(data, outline.widgetType) : generated;
  if (!(data || content?.elements?.length || content?.questions?.length)) {
    state.diagnostic = { reason: 'EMPTY_CONTENT', field: 'content' };
    throw new Error('Empty scene content');
  }

  return { content, data, ...(codeSource ? { codeSource } : {}) };
}

async function makeDiagramContent(outline, languageDirective, askModel, state) {
  let data, response;
  try {
    const generated = await withDiagramAdmission(html => {
      data = nativeDiagram(html, outline);
    }, () => generateSceneContent(outline, async (system, user, images) => {
      response = await askModel(system, user + nativeDiagramPrompt, images);
      return response;
    }, { languageDirective }));
    if (!data || !generated) {
      // Classify known safety failures even if OM could not extract a document.
      if (response) nativeDiagram(response, outline);
      throw new NativeDiagramValidationError('DIAGRAM_HTML_INCOMPLETE', 'html');
    }
  } catch (error) {
    if (response === undefined) throw error;
    state.diagnostic = error instanceof NativeDiagramValidationError
      ? error.diagnostic : { reason: 'INVALID_WIDGET', field: error.field ?? 'content' };
    throw error;
  }
  return { content: widgetActionInput(data, outline.widgetType), data };
}

function invalidTargetFor(content) {
  const elementTypes = new Map((content.elements ?? []).map(({ id, type }) => [id, type]));
  return ({ type, elementId }) => (
    type === 'play_video' ? elementTypes.get(elementId) !== 'video'
      : ['spotlight', 'laser'].includes(type) && !elementTypes.has(elementId)
  );
}

function checkTargets(invalidAction, state) {
  if (invalidAction >= 0) {
    state.diagnostic = { reason: 'INVALID_ACTION_TARGET', action: invalidAction + 1, field: 'elementId' };
    throw new Error('Invalid action target');
  }
}

async function makeActions(outline, plan, { content, data }, previousSpeeches, askModel, state) {
  state.stage = 'scene-actions';
  const { languageDirective, generationOutlines: outlines } = plan;
  const allTitles = outlines.map(({ title }) => title);
  const sceneOrder = outline.order;
  const { simulationScene, diagramScene, codeScene, gameScene, threeScene, skillScene } =
    profileFlags(outline, plan);
  const invalidTarget = invalidTargetFor(content);
  let invalidParsedAction = -1;
  let generatedSpeech = false;
  let rawWidgetActions;
  let parsedWidgetActions;
  const actions = await generateSceneActions(outline, content, async (system, user) => {
    const text = await askModel(system, skillScene ? user + skillActionContract : threeScene ? user + threeActionContract : gameScene ? user + gameActionContract : codeScene
      ? user + '\nUse only widget_highlight and widget_annotation with the listed #IDs. No execution, state changes or reveal actions.'
      : diagramScene
      ? user + (data.config === null
        ? '\nThis diagram can be operated by the student. Return only teacher narration as text items.'
        : diagramActionContract)
      : simulationScene
      ? user + '\nFor widget targets use only actual #IDs. '
        + (data.variables.length
          ? 'Only use widget_setState for validated variables listed in the configuration above.'
          : 'No teacher state variables are available. Do not return a widget_setState action.')
      : user);
    const reply = diagramScene ? JSON.stringify(safeDiagramActions(text, data)) : text;
    let parsed;
    try {
      parsed = parseActionsFromStructuredOutput(reply, data ? undefined : outline.type);
    } catch (error) {
      if (data) checkWidgetItems(text);
      throw error;
    }
    if (data) {
      rawWidgetActions = reply;
      parsedWidgetActions = parsed;
    }
    if (!data) invalidParsedAction = parsed.findIndex(invalidTarget);
    generatedSpeech = hasSpeech(parsed);
    return reply;
  }, {
    languageDirective,
    ctx: { pageIndex: sceneOrder, totalPages: outlines.length, allTitles, previousSpeeches },
  });
  if (!generatedSpeech || !hasSpeech(actions)) {
    state.diagnostic = { reason: 'MISSING_NARRATION', field: 'actions' };
    throw new Error('Missing generated narration');
  }

  state.stage = 'assembly';
  if (data) checkWidgetActions(data, parsedWidgetActions, rawWidgetActions);
  // Reject the model's original target before upstream fallbacks can hide it.
  checkTargets(invalidParsedAction >= 0 ? invalidParsedAction : actions.findIndex(invalidTarget), state);
  return actions;
}

function assemble(outline, { content, data, codeSource }, actions, stageId, state, stable) {
  state.stage = 'assembly';
  if (!Array.isArray(actions) || !hasSpeech(actions)) throw new Error('Invalid actions');
  checkTargets(actions.findIndex(invalidTargetFor(content)), state);
  const scene = buildCompleteScene(outline, content, actions, stageId, stable && { sceneId: stable.sceneId });
  if (stable && scene) {
    if (scene.content.canvas) scene.content.canvas.id = stable.canvasId;
    scene.createdAt = scene.updatedAt = stable.timestamp;
  }
  if (!scene || !validateScene(scene).valid) {
    state.diagnostic = { reason: 'INVALID_FIELDS' };
    throw new Error('Invalid assembled scene');
  }
  return { scene: data ? dataOnlyWidget(scene, data) : scene, ...(codeSource ? { codeSource } : {}) };
}

function errorFrame(state, error) {
  const { stage, sceneOrder, failure } = state;
  const diagnostic = error instanceof WidgetActionError ? error.diagnostic : state.diagnostic;
  return { type: 'error', stage, sceneOrder, code: failure, ...(diagnostic ? { diagnostic } : {}) };
}

async function generate() {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const lines = input[Symbol.asyncIterator]();
  const read = async () => JSON.parse((await lines.next()).value ?? 'null');
  const state = { stage: 'input', sceneOrder: null, failure: 'generation_failed' };

  const askModel = async (system, user, images) => {
    try {
      if (images?.length) throw new Error('Unexpected model input images');
      send({ type: 'model_request', stage: state.stage, sceneOrder: state.sceneOrder, system, user });
      const response = await read();
      if (response?.type !== 'model_response' || response.stage !== state.stage
          || response.sceneOrder !== state.sceneOrder || !hasText(response.text)) {
        throw new Error('Model callback failed');
      }
      return response.text;
    } catch (error) {
      state.failure = 'model_callback_failed';
      throw error;
    }
  };

  try {
    const request = await read();
    if (request?.type !== 'generate' || !hasText(request.goal) || !hasText(request.stageId)) {
      throw new Error('Invalid generation request');
    }

    const plan = await makePlan(request, askModel, state);
    send(plan);
    if (plan.issues.length) {
      state.failure = 'unsupported_scene_type';
      throw new Error('Unsupported outline');
    }
    const startOrder = request.checkpoint?.startOrder ?? 1;
    let previousSpeeches = request.checkpoint?.previousSpeeches ?? [];
    for (const outline of plan.generationOutlines.slice(startOrder - 1)) {
      state.sceneOrder = outline.order;
      const content = await makeContent(outline, plan, request.goal, askModel, state);
      const actions = await makeActions(outline, plan, content, previousSpeeches, askModel, state);
      send({ type: 'scene', ...assemble(outline, content, actions, request.stageId, state) });
      previousSpeeches = actions.filter(({ type }) => type === 'speech').map(({ text }) => text);
    }
    send({ type: 'result', sceneCount: plan.generationOutlines.length });
  } catch (error) {
    send(errorFrame(state, error));
    process.exitCode = 1;
  } finally {
    input.close();
  }
}

const bindingFields = ['v', 'job', 'stageId', 'epoch', 'plan', 'order', 'outlineId', 'kind',
  'revision', 'attempt', 'inputDigest'];
const stepStages = {
  outline: 'outline', preflight: 'outline', content: 'scene-content', actions: 'scene-actions', assemble: 'assembly',
};
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;
const digest = value => createHash('sha256').update(value).digest('hex');
const integer = (value, min) => Number.isSafeInteger(value) && value >= min;
const wireLimit = 1024 * 1024;
const artifactLimit = 512 * 1024;

function frameText(frame, field, limit) {
  const encoded = frame[field + "Base64"];
  if (typeof frame[field] === 'string' && encoded === undefined) {
    if (Buffer.byteLength(frame[field]) > limit) throw new Error('Decoded field too large');
    return frame[field];
  }
  if (frame[field] !== undefined || typeof encoded !== 'string') throw new Error('Invalid frame field');
  const bytes = Buffer.from(encoded, 'base64');
  if (bytes.length > limit || bytes.toString('base64') !== encoded) throw new Error('Invalid frame field');
  return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
}

async function runStep() {
  const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
  const lines = input[Symbol.asyncIterator]();
  const read = async () => {
    const { value } = await lines.next();
    if (value === undefined || Buffer.byteLength(value) + 1 > wireLimit) throw new Error('Invalid frame size');
    return JSON.parse(value);
  };
  const localSteps = new Set(['assemble', 'preflight']);
  let binding;
  let sent = 0;
  const state = { stage: 'input', sceneOrder: null, failure: 'generation_failed' };
  function frame(value, seq) {
    const output = { ...binding, seq, ...value };
    if (Buffer.byteLength(JSON.stringify(output)) + 1 > wireLimit) {
      state.failure = value.type === 'model_request' ? 'input_size_limit' : 'output_size_limit';
      throw new Error('Frame too large');
    }
    send(output);
  }
  const ask = async (system, user, images) => {
    try {
      if (sent || localSteps.has(binding.kind) || images?.length) throw new Error('Unexpected callback');
      frame({ type: 'model_request', stage: state.stage, sceneOrder: state.sceneOrder, system, user }, 1);
      sent += 1;
      const reply = await read();
      if (reply?.type !== 'model_response' || reply.seq !== 2
          || !bindingFields.every(field => reply[field] === binding[field])) {
        throw new Error('Invalid model reply');
      }
      const answer = frameText(reply, 'text', artifactLimit);
      if (!hasText(answer)) throw new Error('Invalid model reply');
      return answer;
    } catch (error) {
      if (state.failure !== 'input_size_limit') state.failure = 'model_callback_failed';
      throw error;
    }
  };

  try {
    const request = await read();
    if (!request || request.type !== 'step' || request.seq !== 0
        || request.v !== 2 || ![request.job, request.stageId, request.attempt].every(id => uuid.test(id))
        || !integer(request.epoch, 0) || !integer(request.plan, 1) || !integer(request.revision, 1)
        || !integer(request.order, 0) || !Object.hasOwn(stepStages, request.kind)
        || (['outline', 'preflight'].includes(request.kind) ? request.order !== 0 || request.outlineId !== null
          : request.order < 1 || !hasText(request.outlineId))
        ) {
      throw new Error('Invalid step binding');
    }
    binding = Object.fromEntries(bindingFields.map(field => [field, request[field]]));
    state.stage = stepStages[binding.kind];
    state.sceneOrder = binding.order || null;
    const rawInputs = frameText(request, 'inputs', wireLimit);
    if (request.inputDigest !== digest(rawInputs)) throw new Error('Invalid step input digest');
    const inputs = JSON.parse(rawInputs);
    if (!inputs || !hasText(inputs.goal) || typeof inputs.taskEngineMode !== 'boolean') {
      throw new Error('Invalid step inputs');
    }
    let artifact;
    if (['outline', 'preflight'].includes(binding.kind)) {
      if (Boolean(inputs.checkpoint) !== (binding.kind === 'preflight')) {
        throw new Error('Unexpected checkpoint');
      }
      artifact = await makePlan(inputs, ask, state);
    } else {
      const plan = inputs.plan;
      const outlines = plan?.generationOutlines;
      if (!Array.isArray(outlines) || !Array.isArray(plan.issues) || plan.issues.length
          || !hasText(plan.languageDirective) || Boolean(plan.skillProfile) !== inputs.taskEngineMode
          || new Set(outlines.map(o => o.id)).size !== outlines.length
          || !outlines.every((o, i) => hasText(o.id) && hasText(o.type) && hasText(o.title) && o.order === i + 1)
          || outlines[binding.order - 1]?.id !== binding.outlineId) throw new Error('Invalid step outline');
      const outline = outlines[binding.order - 1];
      if (binding.kind === 'content') {
        artifact = await makeContent(outline, plan, inputs.goal, ask, state);
      } else if (binding.kind === 'actions') {
        const previous = inputs.previousSpeeches;
        if (!Array.isArray(previous) || !previous.every(hasText) ||
            (binding.order === 1 ? previous.length : !previous.length)) {
          throw new Error('Missing ordered narration context');
        }
        artifact = { actions: await makeActions(outline, plan, inputs.content, previous, ask, state) };
      } else {
        const stableId = purpose => digest(JSON.stringify([
          purpose, binding.stageId, binding.plan, binding.order, binding.outlineId, binding.revision,
        ])).slice(0, 20);
        if (!integer(inputs.timestamp, 0)) throw new Error('Invalid assembly timestamp');
        artifact = assemble(outline, inputs.content, inputs.actions, binding.stageId, state, {
          sceneId: stableId('scene'), canvasId: stableId('canvas'), timestamp: inputs.timestamp,
        });
      }
    }
    if (sent !== Number(!localSteps.has(binding.kind))) throw new Error('Invalid step result');
    if (Buffer.byteLength(JSON.stringify(artifact)) > artifactLimit) {
      state.failure = 'output_size_limit';
      throw new Error('Result too large');
    }
    frame({ type: 'result', artifact }, sent ? 3 : 1);
  } catch (error) {
    if (binding) frame(errorFrame(state, error), sent ? 3 : 1);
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
    case 'step':
      await runStep();
      break;
    default:
      throw new Error('Usage: node engine.mjs check|generate|step');
  }
} catch (error) {
  console.error(error.message);
  process.exitCode = 1;
}
