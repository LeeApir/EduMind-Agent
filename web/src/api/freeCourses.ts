import { parse, type DefaultTreeAdapterTypes } from 'parse5';
import type { CodeLanguage, PublicTest } from '../code-lab/localRunner';
import type { FetchLike } from './catalog';
export interface CourseSummary { course_id: string; original_goal: string; course_kind: 'ai_draft'; endorsement: 'unendorsed'; head_version: number | null; created_at: string; om_classroom_title?: string }
export interface SceneBinding { scene_id: string; title: string; scene_version_id: string | null }
export interface Manifest { course_id: string; version: number; plan_id: string; created_at: string; complete: boolean; scenes: SceneBinding[]; node_links: { scene_id: string | null; node_id: string; graph_version: string; relation: string; source: string }[] }
interface ClassroomSceneMetadata {
  id: string;
  stageId: string;
  title: string;
  order: number;
  actions: unknown[];
}
interface ClassroomSlide extends ClassroomSceneMetadata {
  type: 'slide';
  content: { type: 'slide'; canvas: { elements: unknown[] } };
}
interface ClassroomQuizQuestion {
  question: string;
  analysis?: string;
  options?: { value: string; label: string }[];
}
interface ClassroomQuiz extends ClassroomSceneMetadata {
  type: 'quiz';
  content: { type: 'quiz'; questions: ClassroomQuizQuestion[] };
}
type SimulationVariable = {
  name: string; label: string; min: number; max: number; default: number; unit: string;
} | {
  name: string; label: string; default: string; options: { value: string; label: string }[];
};
export type SimulationHtml = {
  kind: 'simulation_html';
  html: string;
  targets: string[];
  eventHashes: string[];
  variables: SimulationVariable[];
};
export type NativeWidget = Pick<SimulationHtml, 'html' | 'targets' | 'eventHashes'> & {
  kind: 'widget_html'; version: 1; sha256: string;
} & ({
  assetSet: 'inline-v1'; messageProfile: 'diagram-v1'; config: (Omit<Diagram, 'kind'> & { type: 'diagram' }) | null;
} | {
  assetSet: 'inline-v1'; messageProfile: 'game-v1'; config: {
    type: 'game'; gameType: 'action' | 'puzzle' | 'strategy' | 'card'; description: string;
    gameConfig: { controls: string[]; successCondition: string; targets?: unknown[];
      initialConditions?: Record<string, unknown>; levels?: unknown[] };
    scoring?: { completionPoints?: number; accuracyBonus?: string; timeBonus?: boolean };
    achievements?: { id: string; name: string; description: string; icon?: string }[];
  };
} | {
  assetSet: 'inline-v1'; messageProfile: 'skill-v1'; config: {
    type: 'procedural-skill'; task: string; description: string; tools: string[];
    successCriteria: string[]; errorConsequences: string[];
    steps: { id: string; title: string; description: string; tools: string[]; successCriteria: string[] }[];
  };
} | {
  assetSet: 'three-0.160.0-inline-v1'; messageProfile: 'three-v1';
  config: { type: 'visualization3d'; visualizationType: string; description: string;
    objects: { id: string; type: string }[]; interactions: { type: string }[]; presets?: unknown[] };
});
export type CodeLab = {
  kind: 'code_lab'; version: 1; language: CodeLanguage; runtimeId: 'pyodide-0.27.7' | 'browser-js-v1';
  sha256: string; starterCode: string; description: string; tests: PublicTest[]; hints: string[];
};
export const codeLabTargets = ['#code-editor', '#code-input', '#code-tests', '#code-hints', '#code-output'];
export type ClassroomWidgetData = CodeLab | NativeWidget | Diagram | { kind: 'head_insertion'; values: number[] } | SimulationHtml | {
  kind: 'simulation';
  concept: string;
  description: string;
  variables: SimulationVariable[];
  presets: { name: string; variables: Record<string, number | string> }[];
  comparison?: { label: string; unit: string; note: string; input: string; choice: string; rates: number[] };
};
type Diagram = {
  kind: 'diagram';
  nodes: { id: string; label: string; icon: string; details: string }[];
  edges: { from: string; to: string; label: string }[];
  revealOrder: string[];
};
interface ClassroomInteractive extends ClassroomSceneMetadata {
  type: 'interactive';
  content: { type: 'interactive'; widgetType: 'code' | 'simulation' | 'diagram' | 'game' | 'visualization3d' | 'procedural-skill'; data: ClassroomWidgetData };
}

const widgetTarget = /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/;
const eventHash = /^[A-Za-z0-9+/]{43}=$/;

function validDiagram(data: Extract<NativeWidget, { messageProfile: 'diagram-v1' }>, actions: unknown[]) {
  const { config, targets, eventHashes } = data;
  if (targets.length > 256 || new Set(targets).size !== targets.length
    || targets.some(target => typeof target !== 'string' || !widgetTarget.test(target))
    || eventHashes.length > 128 || new Set(eventHashes).size !== eventHashes.length
    || eventHashes.some(hash => typeof hash !== 'string' || !eventHash.test(hash))) return false;
  if (config !== null && (config?.type !== 'diagram' || !Array.isArray(config.nodes)
    || !Array.isArray(config.edges) || !Array.isArray(config.revealOrder)
    || config.nodes.some(node => !node || typeof node.id !== 'string' || typeof node.label !== 'string'
      || typeof node.icon !== 'string' || typeof node.details !== 'string' || !targets.includes('node-' + node.id))
    || config.edges.some(edge => !edge || typeof edge.from !== 'string' || typeof edge.to !== 'string'
      || typeof edge.label !== 'string')
    || config.revealOrder.some(id => typeof id !== 'string' || !config.nodes.some(node => node.id === id)))) return false;
  return actions.every(item => {
    if (!item || typeof item !== 'object') return false;
    const action = item as { id?: unknown; type?: unknown; text?: unknown; target?: unknown; state?: unknown };
    if (typeof action.id !== 'string' || !action.id) return false;
    switch (action.type) {
      case 'speech': return typeof action.text === 'string' && !!action.text.trim();
      case 'widget_highlight':
      case 'widget_annotation':
      case 'widget_reveal':
        return typeof action.target === 'string' && action.target.startsWith('#')
          && targets.includes(action.target.slice(1));
      case 'widget_setState': {
        if (!action.state || typeof action.state !== 'object' || Array.isArray(action.state)) return false;
        const entries = Object.entries(action.state);
        return !!entries.length && entries.every(([id, value]) =>
          typeof value === 'boolean' && (config === null || config.revealOrder.includes(id)));
      }
      default: return false;
    }
  }) && actions.some(action => (action as { type: string }).type === 'speech');
}

async function diagramDigest(value: string) {
  return new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(value)));
}

async function matchesDiagramSource(data: Extract<NativeWidget, { messageProfile: 'diagram-v1' }>) {
  const digest = await diagramDigest(data.html);
  if (Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('') !== data.sha256) return false;
  // Read the manifest from inert markup. Backend admission and the two playback
  // sandboxes continue to enforce the HTML and script policy.
  const pending: DefaultTreeAdapterTypes.ChildNode[] = [...parse(data.html).childNodes];
  const ids = new Set<string>();
  const targets = new Set<string>();
  const handlers = new Set<string>();
  while (pending.length) {
    const node = pending.pop()!;
    if (!('tagName' in node)) continue;
    for (const { name, value } of node.attrs) {
      if (name === 'id') {
        if (ids.has(value)) return false;
        ids.add(value);
        if (!['meta', 'script', 'style'].includes(node.tagName) && widgetTarget.test(value)) targets.add(value);
      }
      if (/^on[a-z]+$/.test(name) && value.trim()) handlers.add(value);
    }
    for (const child of node.childNodes) pending.push(child);
  }
  if (targets.size !== data.targets.length || data.targets.some(id => !targets.has(id))
    || handlers.size !== data.eventHashes.length) return false;
  const hashes = await Promise.all([...handlers].map(async value => btoa(String.fromCharCode(...await diagramDigest(value)))));
  return hashes.every(hash => data.eventHashes.includes(hash));
}

export function isBasicNativeDiagram(scene: ClassroomScene | undefined) {
  if (scene?.type !== 'interactive') return false;
  const { data } = scene.content;
  return data.kind === 'widget_html' && data.messageProfile === 'diagram-v1' && data.config === null;
}

function validWidget(scene: ClassroomInteractive, planned: PlannedClassroomScene): boolean {
  const content = scene.content;
  const data = content?.data;
  if (content?.type !== 'interactive' || content.widgetType !== planned.widget_type) return false;
  if (data?.kind === 'widget_html') {
    if (data.version !== 1
        || typeof data.html !== 'string' || !data.html || data.html.length > 524288
        || typeof data.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(data.sha256) || !Array.isArray(data.targets)
        || !Array.isArray(data.eventHashes)) return false;
    if (data.messageProfile === 'three-v1') {
      const config = data.config;
      return content.widgetType === 'visualization3d' && data.assetSet === 'three-0.160.0-inline-v1'
        && config?.type === 'visualization3d' && config.visualizationType === planned.visualization_type
        && typeof config.description === 'string' && Array.isArray(config.objects) && config.objects.length > 0
        && Array.isArray(config.interactions) && config.interactions.length > 0;
    }
    if (data.assetSet !== 'inline-v1') return false;
    if (data.messageProfile === 'skill-v1') {
      const config = data.config;
      return content.widgetType === 'procedural-skill' && config?.type === 'procedural-skill'
        && typeof config.task === 'string' && typeof config.description === 'string'
        && Array.isArray(config.tools) && Array.isArray(config.successCriteria) && Array.isArray(config.errorConsequences)
        && Array.isArray(config.steps) && config.steps.length > 0
        && config.steps.every(step => typeof step.id === 'string' && data.targets.includes(step.id + '-control'));
    }
    if (data.messageProfile === 'game-v1') {
      const config = data.config;
      return content.widgetType === 'game' && config?.type === 'game'
        && ['action', 'puzzle', 'strategy', 'card'].includes(config.gameType)
        && config.gameType === planned.game_type
        && typeof config.description === 'string' && config.description.length > 0
        && typeof config.gameConfig?.successCondition === 'string'
        && Array.isArray(config.gameConfig.controls) && config.gameConfig.controls.length > 0
        && config.gameConfig.controls.every(control => typeof control === 'string')
        && data.targets.length > 0 && data.targets.length <= 256
        && data.targets.every(target => typeof target === 'string' && /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/.test(target))
        && data.eventHashes.length <= 128
        && data.eventHashes.every(hash => typeof hash === 'string' && /^[A-Za-z0-9+/]{43}=$/.test(hash));
    }
    return content.widgetType === 'diagram' && data.messageProfile === 'diagram-v1'
      && validDiagram(data, scene.actions);
  }
  if (content.widgetType === 'diagram') {
    return data?.kind === 'diagram' && Array.isArray(data.nodes) && Array.isArray(data.edges)
      && Array.isArray(data.revealOrder);
  }
  if (content.widgetType === 'simulation') {
    if (data?.kind === 'simulation_html') {
      return typeof data.html === 'string' && data.html.length > 0 && data.html.length <= 512 * 1024
        && Array.isArray(data.eventHashes) && data.eventHashes.length <= 128
        && data.eventHashes.every(hash => typeof hash === 'string' && /^[A-Za-z0-9+/]{43}=$/.test(hash));
    }
    return data?.kind === 'simulation' && typeof data.concept === 'string'
      && typeof data.description === 'string' && Array.isArray(data.variables) && Array.isArray(data.presets);
  }
  if (data?.kind === 'code_lab') {
    return content.widgetType === 'code' && data.version === 1
      && (data.language === 'python' || data.language === 'javascript')
      && data.language === planned.widget_language?.toLowerCase()
      && data.runtimeId === (data.language === 'python' ? 'pyodide-0.27.7' : 'browser-js-v1')
      && /^[a-f0-9]{64}$/.test(data.sha256)
      && typeof data.starterCode === 'string' && data.starterCode.length > 0 && data.starterCode.length <= 16384
      && typeof data.description === 'string' && data.description.length <= 2000
      && Array.isArray(data.hints) && data.hints.length <= 8
      && data.hints.every(hint => typeof hint === 'string' && hint.length <= 1000)
      && Array.isArray(data.tests) && data.tests.length >= 1 && data.tests.length <= 12
      && new Set(data.tests.map(test => test?.id)).size === data.tests.length
      && data.tests.every(test => test && typeof test.id === 'string' && /^[A-Za-z0-9_-]{1,40}$/.test(test.id)
        && typeof test.input === 'string' && test.input.length <= 4096 && !/[\r\n]/.test(test.input)
        && typeof test.expected === 'string' && test.expected.length <= 4096
        && typeof test.description === 'string' && test.description.length <= 200);
  }
  return content.widgetType === 'code' && data?.kind === 'head_insertion'
    && Array.isArray(data.values) && data.values.length >= 1 && data.values.length <= 8
    && data.values.every(value => Number.isInteger(value) && value >= -2147483648 && value <= 2147483647);
}
export interface PlannedClassroomScene {
  id: string;
  title: string;
  type: string;
  order: number;
  widget_type?: string | null;
  widget_language?: string | null;
  game_type?: string | null;
  visualization_type?: string | null;
}
export type ClassroomScene = (ClassroomSlide | ClassroomQuiz | ClassroomInteractive) & { outlineId: string };
export type GeneratedClassroom = {
  title: string;
  language_directive: string;
} & ({ scene: ClassroomSlide; outlines?: never; scenes?: never } |
  { outlines: PlannedClassroomScene[]; scenes: ClassroomScene[]; scene?: never });
export interface Course { course_id: string; original_goal: string; teaching_language: 'zh-CN'; code_language: 'c' | null; course_kind: 'ai_draft'; endorsement: 'unendorsed'; head: Manifest | null; om_classroom?: GeneratedClassroom }
export class FreeCourseError extends Error {
  constructor(readonly status: number, readonly code: string) {
    super(code === 'CLIENT_UPGRADE_REQUIRED' ? '请重新打开页面以更新课堂。' : status === 401 || status === 403 || status === 404 ? '无法访问此内容，请重新读取。' : code === 'FREE_COURSE_DISABLED' ? '当前只开放签核课程，目标已保留。' : status === 409 ? '课程状态已变化，请重新读取后确认。' : '请求未能确认，请保留输入并重试同一请求。');
  }
}
export async function courseRequest<T>(path: string, init: RequestInit = {}, fetchImpl: FetchLike = fetch): Promise<T> {
  const response = await fetchImpl(`/api/free-courses${path}`, { credentials: 'same-origin', cache: 'no-store', ...init });
  if (!response.ok) {
    let code = ''; try { const data = await response.json(); code = typeof data.code === 'string' ? data.code : ''; } catch { /* Never show arbitrary server output. */ }
    throw new FreeCourseError(response.status, code);
  }
  return await response.json() as T;
}
export function command(csrf: string, key: string, body: unknown): RequestInit {
  return { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'Idempotency-Key': key }, body: JSON.stringify(body) };
}
export function validManifest(value: Manifest): boolean {
  return Boolean(value && typeof value.course_id === 'string' && Number.isInteger(value.version) && value.version > 0 && typeof value.complete === 'boolean' && Array.isArray(value.scenes) && value.scenes.every(s => typeof s.scene_id === 'string' && typeof s.title === 'string' && (s.scene_version_id === null || typeof s.scene_version_id === 'string')) && Array.isArray(value.node_links));
}
export async function listCourses(cursor = '', signal?: AbortSignal): Promise<{ items: CourseSummary[]; next_cursor: string | null }> {
  const data = await courseRequest<{ items: CourseSummary[]; next_cursor: string | null }>(`?limit=20${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`, { signal });
  if (!data || !Array.isArray(data.items) || !data.items.every(c => typeof c.course_id === 'string' && typeof c.original_goal === 'string' && c.course_kind === 'ai_draft' && c.endorsement === 'unendorsed' && (c.head_version === null || Number.isInteger(c.head_version) && c.head_version > 0)) || !(data.next_cursor === null || typeof data.next_cursor === 'string')) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  return data;
}
export function validGeneratedClassroom(artifact: GeneratedClassroom, id: string, partial = false): boolean {
  if (!artifact || typeof artifact.title !== 'string' || typeof artifact.language_directive !== 'string') return false;
  const validSlide = (scene: ClassroomSlide) => scene.type === 'slide' && scene.content?.type === 'slide'
    && Array.isArray(scene.content.canvas?.elements);
  if (artifact.scene) return !artifact.scenes && !artifact.outlines
    && artifact.scene.stageId === id && Array.isArray(artifact.scene.actions) && validSlide(artifact.scene);
  if (!Array.isArray(artifact.outlines) || !Array.isArray(artifact.scenes) || !artifact.outlines.length
    || (partial ? artifact.scenes.length > artifact.outlines.length : artifact.outlines.length !== artifact.scenes.length)) return false;
  return artifact.scenes.every((scene, index) => {
    const planned = artifact.outlines[index];
    return scene && planned && planned.order === index + 1 && scene.order === planned.order
      && scene.outlineId === planned.id && scene.stageId === id && scene.type === planned.type
      && scene.title === planned.title && Array.isArray(scene.actions)
      && (scene.type === 'slide' ? validSlide(scene)
        : scene.type === 'quiz' ? scene.content?.type === 'quiz' && Array.isArray(scene.content.questions)
          : scene.type === 'interactive' && validWidget(scene, planned));
  });
}

export async function verifiedClassroom(artifact: GeneratedClassroom, id: string, partial = false): Promise<boolean> {
  if (!validGeneratedClassroom(artifact, id, partial)) return false;
  try {
    for (const scene of artifact.scenes ?? []) {
      if (scene.type !== 'interactive') continue;
      const { data } = scene.content;
      if (data.kind === 'widget_html' && data.messageProfile === 'diagram-v1'
        && !await matchesDiagramSource(data)) return false;
    }
    return true;
  } catch {
    return false;
  }
}

export async function readCourse(id: string, signal?: AbortSignal): Promise<Course> {
  const value = await courseRequest<Course>(`/${encodeURIComponent(id)}`, { signal });
  if (!value || value.course_id !== id || typeof value.original_goal !== 'string' || value.course_kind !== 'ai_draft' || value.endorsement !== 'unendorsed' || value.head !== null && (!validManifest(value.head) || value.head.course_id !== id)) throw new FreeCourseError(502, 'INVALID_RESPONSE');
  const artifact = value.om_classroom;
  if (artifact !== undefined && (value.head !== null || !await verifiedClassroom(artifact, id))) {
    throw new FreeCourseError(502, 'INVALID_RESPONSE');
  }
  return value;
}
export function readStored<T>(key: string): T | null { try { const value = sessionStorage.getItem(key); return value ? JSON.parse(value) as T : null; } catch { return null; } }
export function writeStored(key: string, value: unknown): boolean { try { sessionStorage.setItem(key, JSON.stringify(value)); return true; } catch { return false; } }
export interface OperationStep { step_key: string; scene_id: string | null; state: 'pending' | 'blocked_dependency' | 'running' | 'ready' | 'failed' | 'invalidated' | 'cancelled'; reason_code: string | null }
export interface Operation { course_id: string; operation_id: string; kind: string; state: string; base_head_version: number | null; head_version: number | null; last_event_id: number; deadline_at: string; reason_code: string | null; clarification_questions: string[]; steps: OperationStep[]; budget: { max_attempts: number; max_seconds: number; [key: string]: unknown } | null; execution_mode?:"finite_head_foreground"|"finite_stack_foreground"|"finite_queue_foreground"|"finite_binary_search_foreground"; request_id: string }
export function coursePath(id: string): string { return `/${encodeURIComponent(id)}`; }
export const terminalOperation = (state: string): boolean => ['succeeded','partially_succeeded','awaiting_clarification','failed','cancelled','timed_out'].includes(state);
export async function readOperation(course: string, id: string, signal?: AbortSignal): Promise<Operation> {
  const value = await courseRequest<Operation>(`${coursePath(course)}/operations/${encodeURIComponent(id)}`, { signal });
  if (!value || value.course_id !== course || value.operation_id !== id || !['queued','running','cancel_requested','succeeded','partially_succeeded','awaiting_clarification','failed','cancelled','timed_out'].includes(value.state) || !Number.isInteger(value.last_event_id) || value.last_event_id < 0 || !Array.isArray(value.steps) || !value.steps.every(s => typeof s.step_key === 'string' && ['pending','blocked_dependency','running','ready','failed','invalidated','cancelled'].includes(s.state)) || !Array.isArray(value.clarification_questions) || !value.clarification_questions.every(q => typeof q === 'string')) throw new FreeCourseError(502,'INVALID_RESPONSE');
  return value;
}
export async function cancelOperation(course: string, id: string, csrf: string, key: string): Promise<Operation> {
  return courseRequest<Operation>(`${coursePath(course)}/operations/${encodeURIComponent(id)}/cancel`, command(csrf,key,{}));
}
export interface HeadReplayFrame {frame_id:string;state_index:number;fact_id:string;kind:string;title:string;note:string;code_anchor:string;line:number|null;locals_scope:'active'|'inactive';state:{phase:string;attempt:number|null;caller_head:string|null;local_head:string|null;p:string|null;returned:string|null;code_line:number|null;nodes:Record<string,{data:number|'indeterminate';next:string|null}>}}
export interface StackCourseFrame {frame_id:string;code_anchor:string;line:number;popped:number|null;note:string}
export interface QueueCourseFrame extends Omit<StackCourseFrame, 'popped'> {dequeued:number|null}
export interface BinarySearchFrame extends Omit<StackCourseFrame, 'popped'> {
  phase: 'initial' | 'compare' | 'narrowed' | 'found'
  left: number
  right: number
  mid: number | null
  target: number
  comparison: 'less' | 'equal' | 'greater' | null
  iteration?: number | null
  comparison_frame_id?: string | null
  recomputed_mid?: boolean
  updated_endpoint?: 'left' | 'right' | null
  returned?: number | null
}
export interface VisualStep {caption:string;elements?:unknown[];highlight_ids?:string[];head_frame?:HeadReplayFrame;stack_frame?:StackCourseFrame;queue_frame?:QueueCourseFrame;binary_search_frame?:BinarySearchFrame}
export interface ReplaySource {mapping_version:string;origin:'existing_real_candidate_replay';batch:string;slot:string;candidate_digest:string;candidate_file_sha256:string;parent_digest:string|null;model:string;prompt_version:string}
export interface TrialReplaySource extends Omit<ReplaySource, "slot" | "candidate_file_sha256"> {
  mapping_version: "sealed-course-trial-replay-v1"
  topic: "head" | "stack"
  plan_source: "model_planned" | "fixed_outline"
  historical_stage: "authorized_citation_revision" | "first_draft"
  new_provider_calls: 0
  plan_digest: string
  materials_digest: string
}
export interface BinaryFramesSource extends Omit<TrialReplaySource, "mapping_version" | "topic" | "plan_source" | "historical_stage" | "parent_digest"> {
  mapping_version: "binary-search-program-frames-v1"
  topic: "binary-search"
  plan_source: "fixed_outline"
  historical_stage: "first_draft_teaching_failed"
  parent_digest: string
  source_request_sha256: string
  source_response_sha256: string
  original_materials_digest: string
  review_sha256: string
}
export type SceneBlock = {kind:'text';anchor_id:string;markdown:string} | {kind:'code';anchor_id:string;language:'c';source:string} | {kind:'exercise';anchor_id:string;exercise_id:string;exercise_version_id:string;question:string;items:{question_id:string;question:string;input_type:'short_text'|'json_integer_array'|'integer'}[]} | {kind:'exercise_unavailable';anchor_id:string;exercise_id:string;exercise_version_id:string;reason_code:string} | {kind:'visualization';anchor_id:string;text_alternative:string;visualization_type:string;steps:VisualStep[]};
export interface GenerationSource {unknown_echoes?:string[];origin:"head_goal_model_generation";batch:string;candidate_digest:string;parent_digest:string|null;model:string;prompt_version:string;stem_prompt_version?:"course-question-stem-v2";revision_version?:"shared-trial-limited-revision-v1";plan_source?:"model_planned"|"fixed_outline";plan_digest:string;materials_digest:string;evidence_kind:"actual_provider_response"|"offline_fixture"|"program_format_recovery"|"targeted_fact_revision"|"reviewed_paragraph_revision"|"evidence_bound_local_revision";teaching_evidence_version?:string;teaching_evidence_digest?:string;teaching_review?:{verdict:"pending"|"pass"|"needs_revision";independent_evaluator:string};format_recovery?:{rule_version:string;source_batch:string;original_raw_sha256:string;original_text_sha256:string;derived_output_sha256:string;original_request_sha256:string;duplicates:Array<{path:string[];removed_member_index:number;occurrence:number;value_sha256:string}>;new_provider_calls:0;model_first_structure_pass:false;assistant_text_edits:0}}
export interface FixedCourseSource extends Omit<GenerationSource, "origin" | "evidence_kind"> {
  origin: "stack_lifo_model_generation" | "queue_fifo_model_generation" | "binary_search_model_generation"
  evidence_kind: "actual_provider_response" | "evidence_bound_local_revision" | "offline_fixture"
  learner_case?: "array-first" | "operations-known"
}
export interface StackBoundariesSource extends Omit<FixedCourseSource, "origin" | "plan_source"> {
  origin: "stack_boundaries_model_generation"
  plan_source: "model_planned" | "fixed_outline" | "goal_selected"
  scene_key: "normal" | "rejections"
  review_sha256: string
  source_request_sha256: string
  source_response_sha256: string
}
export interface ArchivedResponseSource extends Omit<GenerationSource, "origin" | "model" | "evidence_kind"> {
  origin: "reviewed_archived_response_import"
  evidence_kind: "reviewed_archived_response_import"
  requested_model: "gpt-6.1-sol"
  reported_model: null | "gpt-6.1-sol"
  reported_store: null | false
  strict_wire_verdict: "AIAPI_ENVELOPE" | "HEAD_AIAPI_ENVELOPE"
  new_provider_calls: 0
}
export interface SceneProjection {course_id:string;course_version:number;scene_id:string;scene_version_id:string;blocks:SceneBlock[];actions:unknown[];replay_source?:ReplaySource | TrialReplaySource | BinaryFramesSource;generation_source?:GenerationSource | ArchivedResponseSource | FixedCourseSource | StackBoundariesSource}
export async function readScene(course: string, version: number, scene: string, signal?: AbortSignal): Promise<SceneProjection> {
  const value = await courseRequest<SceneProjection>(`${coursePath(course)}/versions/${version}/scenes/${encodeURIComponent(scene)}`,{signal});
  if (!value || value.course_id !== course || value.course_version !== version || value.scene_id !== scene || typeof value.scene_version_id !== 'string' || !Array.isArray(value.actions) || !Array.isArray(value.blocks) || !value.blocks.every(b => typeof b.anchor_id === 'string' && ['text','code','exercise','exercise_unavailable','visualization'].includes(b.kind))) throw new FreeCourseError(502,'INVALID_RESPONSE');
  return value;
}
export async function readManifest(course: string, version: number, signal?: AbortSignal): Promise<Manifest> {
  const value = await courseRequest<Manifest>(`${coursePath(course)}/versions/${version}`,{signal});
  if (!validManifest(value) || value.course_id !== course || value.version !== version) throw new FreeCourseError(502,'INVALID_RESPONSE');
  return value;
}
export async function listVersions(course: string, cursor = '', signal?: AbortSignal): Promise<{items:{version:number;created_at:string}[];next_cursor:string|null}> {
  const value = await courseRequest<{items:{version:number;created_at:string}[];next_cursor:string|null}>(`${coursePath(course)}/versions?limit=20${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`,{signal});
  if (!value || !Array.isArray(value.items) || !value.items.every(v=>Number.isInteger(v.version)&&v.version>0) || !(value.next_cursor===null || typeof value.next_cursor==='string')) throw new FreeCourseError(502,'INVALID_RESPONSE');
  return value;
}
