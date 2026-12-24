// Runs inside the opaque-origin OM export. Use its scene hash route to browse
// without triggering the native list item's select-and-close action.
const toggleSelector = 'header button[aria-expanded]';

function closeDirectory() {
  document.querySelector(toggleSelector + '[aria-expanded="true"]')?.click();
}

document.addEventListener('click', (event) => {
  const menu = document.querySelector('nav[aria-label]');
  if (!menu || !(event.target instanceof Element)) return;
  if (!menu.contains(event.target)) {
    if (!event.target.closest(toggleSelector)) closeDirectory();
    return;
  }

  const item = event.target.closest('li > button');
  if (!item) return;
  event.stopPropagation();
  const number = Array.from(menu.querySelectorAll('li > button')).indexOf(item) + 1;
  const hash = '#scene-' + number;
  if (location.hash === hash) {
    window.dispatchEvent(new HashChangeEvent('hashchange'));
  } else {
    location.replace(location.href.split('#')[0] + hash);
  }
}, true);

// Pointer events inside an interactive slide's nested frame do not bubble.
window.addEventListener('blur', () => {
  setTimeout(() => {
    if (document.activeElement instanceof HTMLIFrameElement) closeDirectory();
  }, 0);
});

window.addEventListener('message', (event) => {
  if (event.source === parent && event.data === 'edumind:close-scene-directory') closeDirectory();
});
