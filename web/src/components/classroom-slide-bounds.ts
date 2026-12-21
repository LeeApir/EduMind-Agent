const foreground = new Set(['text', 'latex', 'table', 'chart', 'code', 'image', 'audio', 'video']);

interface SlideCanvas {
  elements: unknown[];
  viewportSize?: number;
  viewportRatio?: number;
}

interface ElementBox {
  type?: unknown;
  left?: unknown;
  top?: unknown;
  width?: unknown;
  height?: unknown;
  rotate?: unknown;
  text?: { content?: unknown };
}

function isCoordinate(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && Math.abs(value) <= 10_000;
}

function foregroundBounds(value: unknown) {
  if (!value || typeof value !== 'object') return;
  const { type, left, top, width, height, rotate, text } = value as ElementBox;
  const labeledShape = type === 'shape' && typeof text?.content === 'string' && text.content.trim();
  if (!(typeof type === 'string' && (foreground.has(type) || labeledShape))) return;
  if (!isCoordinate(left) || !isCoordinate(top) || !isCoordinate(width) || !isCoordinate(height)
    || width <= 0 || height <= 0) return;

  const angle = isCoordinate(rotate) ? (rotate % 360) * Math.PI / 180 : 0;
  const halfWidth = (Math.abs(Math.cos(angle)) * width + Math.abs(Math.sin(angle)) * height) / 2;
  const halfHeight = (Math.abs(Math.sin(angle)) * width + Math.abs(Math.cos(angle)) * height) / 2;
  return {
    left: left + width / 2 - halfWidth,
    right: left + width / 2 + halfWidth,
    top: top + height / 2 - halfHeight,
    bottom: top + height / 2 + halfHeight,
  };
}

export function expandedSlideBounds({ elements, viewportSize = 1000, viewportRatio = .5625 }: SlideCanvas) {
  const height = viewportSize * viewportRatio;
  if (!isCoordinate(viewportSize) || !isCoordinate(height) || viewportSize <= 0 || height <= 0) return;

  let left = 0;
  let top = 0;
  let right = viewportSize;
  let bottom = height;
  for (const element of elements) {
    const box = foregroundBounds(element);
    if (!box) continue;
    left = Math.min(left, box.left);
    top = Math.min(top, box.top);
    right = Math.max(right, box.right);
    bottom = Math.max(bottom, box.bottom);
  }

  // Keep the original framing along edges that already fit. Allow for floating-point rounding.
  const padding = 15;
  const offsetX = left < -.5 ? padding - Math.floor(left) : 0;
  const offsetY = top < -.5 ? padding - Math.floor(top) : 0;
  const extraRight = right > viewportSize + .5 ? Math.ceil(right) - viewportSize + padding : 0;
  const extraBottom = bottom > height + .5 ? Math.ceil(bottom) - height + padding : 0;
  if (!offsetX && !offsetY && !extraRight && !extraBottom) return;
  return { offsetX, offsetY, width: viewportSize + offsetX + extraRight, height: height + offsetY + extraBottom };
}
