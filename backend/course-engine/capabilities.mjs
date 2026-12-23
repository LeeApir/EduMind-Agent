import { gameTypes, supportsGame } from './native-game.mjs';
import { supportsWidget } from './widgets.mjs';

const sceneTypes = new Set(['slide', 'quiz']);
const elementTypes = new Set(['text', 'shape', 'line', 'latex', 'image', 'code', 'table', 'chart']);

export function summarizeOutline(outline, gameProfile) {
  const { id, order, type, title, widgetType, widgetOutline } = outline;
  const summary = { id, order, type, title };
  if (typeof widgetType === 'string') summary.widget_type = widgetType;
  if (typeof widgetOutline?.language === 'string') summary.widget_language = widgetOutline.language;
  if (gameProfile && widgetType === 'game' && gameTypes.includes(widgetOutline?.gameType)) {
    summary.game_type = widgetOutline.gameType;
  }
  return summary;
}

export function preflight(outlines, goal, legacyCode, gameProfile) {
  const issues = [];
  for (const outline of outlines) {
    const { order, type, widgetType, widgetOutline } = outline;
    const missing = new Set();
    const supportedWidget = type === 'interactive' && (widgetType === 'game'
      ? gameProfile && supportsGame(outline) : supportsWidget(outline, goal, legacyCode));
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
and widgetOutline. Available: self-contained simulation, diagram, and teaching game.
Game outlines must include gameType (action, puzzle, strategy, or card) and
a player challenge. Use quiz scenes for multiple-choice knowledge checks.
Code widgets support Python or JavaScript with a single text input. Set
widgetOutline.language to python or javascript. For C and other languages use
slide code blocks or algorithm demonstrations without real execution.
No visualization3d, procedural-skill, PBL or external media.
Never present static examples as execution or silently substitute a requested activity.`;
