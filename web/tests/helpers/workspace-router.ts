import { createMemoryHistory } from 'vue-router';
import { createWorkspaceRouter } from '../../src/router';

export async function workspaceRouter(path = '/') {
  const router = createWorkspaceRouter(createMemoryHistory());
  // JSDOM does not implement scrolling; Playwright covers real history and scrolling.
  router.options.scrollBehavior = undefined;
  await router.push(path);
  return router;
}
