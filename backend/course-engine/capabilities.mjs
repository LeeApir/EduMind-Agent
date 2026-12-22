import { supportsWidget } from './widgets.mjs';

const sceneTypes = new Set(['slide', 'quiz']);
const elementTypes = new Set(['text', 'shape', 'line', 'latex', 'image', 'code', 'table', 'chart']);

export function summarizeOutline(outline) {
  const { id, order, type, title, widgetType, widgetOutline } = outline;
  const summary = { id, order, type, title };
  if (typeof widgetType === 'string') summary.widget_type = widgetType;
  if (typeof widgetOutline?.language === 'string') summary.widget_language = widgetOutline.language;
  return summary;
}

export function preflight(outlines, goal) {
  const issues = [];
  for (const outline of outlines) {
    const { order, type, widgetType, widgetOutline } = outline;
    const missing = new Set();
    const supportedWidget = type === 'interactive' && supportsWidget(outline, goal);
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
and widgetOutline. Available: self-contained simulation and diagram.
The only code widget is a C head-insertion state demonstration with explicit
integer inputs. No student code execution. Use slide text for code examples.
No game, visualization3d, procedural-skill, PBL or external media.
Never present static examples as execution or silently substitute a requested activity.`;
