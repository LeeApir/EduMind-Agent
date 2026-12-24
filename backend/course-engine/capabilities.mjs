import { gameTypes, supportsGame } from './native-game.mjs';
import { supportsSkill } from './native-skill.mjs';
import { supportsThree } from './native-three.mjs';
import { supportsWidget } from './widgets.mjs';

const sceneTypes = new Set(['slide', 'quiz']);
const elementTypes = new Set(['text', 'shape', 'line', 'latex', 'image', 'code', 'table', 'chart']);

export function summarizeOutline(outline, gameProfile, threeProfile) {
  const { id, order, type, title, widgetType, widgetOutline } = outline;
  const summary = { id, order, type, title };
  if (typeof widgetType === 'string') summary.widget_type = widgetType;
  if (typeof widgetOutline?.language === 'string') summary.widget_language = widgetOutline.language;
  if (gameProfile && widgetType === 'game' && gameTypes.includes(widgetOutline?.gameType)) {
    summary.game_type = widgetOutline.gameType;
  }
  if (threeProfile && widgetType === "visualization3d" && supportsThree(outline)) summary.visualization_type = widgetOutline.visualizationType;
  return summary;
}

export function preflight(outlines, goal, legacyCode, gameProfile, threeProfile, skillProfile) {
  const issues = [];
  for (const outline of outlines) {
    const { order, type, widgetType, widgetOutline } = outline;
    const missing = new Set();
    const supportedWidget = type === 'interactive' && (widgetType === 'game'
      ? gameProfile && supportsGame(outline) : widgetType === 'visualization3d'
        ? threeProfile && supportsThree(outline) : widgetType === 'procedural-skill'
          ? skillProfile && supportsSkill(outline) : supportsWidget(outline, goal, legacyCode));
    if (!sceneTypes.has(type) && !supportedWidget) {
      missing.add([type, widgetType, widgetOutline?.language].filter(Boolean).join('/'));
    }
    for (const media of outline.mediaGenerations ?? []) {
      if (['image', 'video'].includes(media?.type)) missing.add(`generated-${media.type}`);
    }
    if (Array.isArray(outline.suggestedImageIds) && outline.suggestedImageIds.length) {
      missing.add('material-image');
    }
    if (Array.isArray(outline.requiredElements)) {
      for (const element of outline.requiredElements) {
        if (typeof element === 'string' && !elementTypes.has(element)) missing.add(element);
      }
    }
    for (const capability of missing) issues.push({ order, capability });
  }
  return issues;
}

// Keep the original requirement and OM templates intact.
export const planningContext = `

EduMind playback capabilities:
Plan slide, quiz and interactive scenes only. Interactive requires widgetType
and widgetOutline. Available: self-contained simulation, diagram, teaching game, and local 3D visualization.
Game outlines must include gameType (action, puzzle, strategy, or card) and
a player challenge. Use quiz scenes for multiple-choice knowledge checks.
Code widgets support Python or JavaScript with a single text input. Set
widgetOutline.language to python or javascript. For C and other languages use
slide code blocks or algorithm demonstrations without real execution.
No procedural-skill, PBL or external media.
Never present static examples as execution or silently substitute a requested activity.`;

export const autoSkillPlanningContext = planningContext.replace(
  'No procedural-skill, PBL or external media.',
  `EduMind procedural practice is available. Use widgetType "procedural-skill"
when the learning goal benefits from performing a procedure with observable
state changes, meaningful decisions, and feedback for incorrect actions.
Set widgetOutline.procedureType to repair, assembly, inspection, operation, or
custom. Include task and arrays of tools, ordered steps, observable
successCriteria, and realistic errorConsequences.
Choose the number and mix of scenes for the goal. Omit procedural-skill for
conceptual goals or where a simulation, code lab, or another scene fits better.
No PBL or external media.`,
);
