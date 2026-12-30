export function visibleOptions(options: { id: string; label: string }[]) {
  return options.map(({ id, label }, index) => {
    const letter = (index >= 26 ? 'A' : '') + String.fromCharCode(65 + index % 26);
    // A spaced ASCII marker or a full-width list marker can repeat the current letter.
    const prefix = /^([A-Z]{1,2})(?:[.)][ \t]+|[．、）][ \t]*)(\S[\s\S]*)$/.exec(label);
    return { id, letter, label: prefix?.[1] === letter ? prefix[2]! : label };
  });
}
