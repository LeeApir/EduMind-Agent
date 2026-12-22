import { parseExpressionAt } from 'acorn';

export class TableResponseError extends Error {
  constructor(reason, location) {
    super(reason);
    this.diagnostic = { reason, ...location };
  }
}

// Compare decimal *values*, not binary floating point arithmetic. For example,
// "1.2300" and "1.23" agree, but "1.0000000000000001" and "1" do not.
function decimalForm(token) {
  const [mantissa, exponent = '0'] = token.toLowerCase().split('e');
  const negative = mantissa.startsWith('-');
  const [integer, fraction = ''] = mantissa.replace(/^-/, '').split('.');
  const digits = (integer + fraction).replace(/^0+/, '');
  if (!digits) return negative ? '-0' : '0';
  const significant = digits.replace(/0+$/, '');
  const scale = BigInt(exponent) - BigInt(fraction.length) + BigInt(digits.length - significant.length);
  return `${negative ? '-' : ''}${significant}e${scale}`;
}

function exactNumber(token) {
  if (token.length > 2000) return false;
  const value = Number(token);
  return Number.isFinite(value) && decimalForm(token) === decimalForm(String(value));
}

function property(node, key) {
  return node?.properties?.find(item => item.key.value === key)?.value;
}

function checkTableNode(node, source, location, field = 'data') {
  if (node.type === 'ObjectExpression') {
    const keys = new Set();
    for (const item of node.properties) {
      const key = item.key.value;
      if (keys.has(key)) throw new TableResponseError('TABLE_SOURCE_AMBIGUOUS', { ...location, field });
      keys.add(key);
      checkTableNode(item.value, source, location, key === 'text' ? 'text' : field);
    }
  } else if (node.type === 'ArrayExpression') {
    for (const item of node.elements) checkTableNode(item, source, location, field);
  } else if (node.type === 'UnaryExpression' || typeof node.value === 'number') {
    if (!exactNumber(source.slice(node.start, node.end))) {
      throw new TableResponseError('TABLE_NUMBER_PRECISION', { ...location, field });
    }
  }
}

// Keep OM's normal JSON handling for other slides. For a table, allow exact
// JSON (optionally enclosed by one fence), since repair can silently change
// values, invent cells or discard duplicate fields before admission.
export function preserveTableResponse(response, authored) {
  const first = authored?.elements?.findIndex?.(item => item?.type === 'table') ?? -1;
  if (first < 0 && !/"type"\s*:\s*"table"/.test(response)) return response;
  const fallbackLocation = { ...(first >= 0 ? { element: first + 1 } : {}), field: 'data' };
  const trimmed = response.trim();
  const source = trimmed.match(/^```(?:json)?\s*([\s\S]*?)\s*```$/i)?.[1] ?? trimmed;
  let strict;
  let root;
  try {
    strict = JSON.parse(source);
    root = parseExpressionAt(source, 0, { ecmaVersion: 'latest' });
  } catch {
    throw new TableResponseError('TABLE_SOURCE_AMBIGUOUS', fallbackLocation);
  }
  if (JSON.stringify(strict) !== JSON.stringify(authored)
      || root.type !== 'ObjectExpression'
      || new Set(root.properties.map(item => item.key.value)).size !== root.properties.length
      || root.properties.filter(item => item.key.value === 'elements').length !== 1) {
    throw new TableResponseError('TABLE_SOURCE_AMBIGUOUS', fallbackLocation);
  }
  const elements = property(root, 'elements');
  if (elements?.type !== 'ArrayExpression') {
    throw new TableResponseError('TABLE_SOURCE_AMBIGUOUS', fallbackLocation);
  }
  for (const [index, element] of strict.elements.entries()) {
    const table = elements.elements[index];
    const declaredTable = table.properties?.some(item => item.key.value === 'type' && item.value.value === 'table');
    if (element?.type !== 'table' && !declaredTable) continue;
    const location = { element: index + 1 };
    if (element?.type !== 'table') {
      throw new TableResponseError('TABLE_SOURCE_AMBIGUOUS', { ...location, field: 'type' });
    }
    // Check the table's own fields first, then each cell at its exact position.
    const properties = table.properties;
    const names = new Set();
    for (const item of properties) {
      const key = item.key.value;
      if (names.has(key)) throw new TableResponseError('TABLE_SOURCE_AMBIGUOUS', { ...location, field: 'data' });
      names.add(key);
      if (key !== 'data') checkTableNode(item.value, source, location, 'data');
    }
    const rows = property(table, 'data');
    if (rows?.type !== 'ArrayExpression') continue; // Backend validates table structure.
    for (const [r, row] of rows.elements.entries()) {
      if (row.type !== 'ArrayExpression') continue;
      for (const [c, cell] of row.elements.entries()) {
        const cellLocation = { ...location, row: r + 1, cell: c + 1 };
        checkTableNode(cell, source, cellLocation);
        const value = property(cell, 'text');
        if (value?.type === 'UnaryExpression' || typeof value?.value === 'number') {
          const token = source.slice(value.start, value.end);
          // Preserve authored decimal notation after proving that its value
          // survives JS parsing within the existing safe-number bounds.
          if (Math.abs(Number(token)) > Number.MAX_SAFE_INTEGER) {
            throw new TableResponseError('TABLE_NUMBER_PRECISION', { ...cellLocation, field: 'text' });
          }
          element.data[r][c].text = token;
        }
      }
    }
  }
  return JSON.stringify(strict);
}
