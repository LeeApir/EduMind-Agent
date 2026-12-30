import { createRouter, type RouterHistory } from 'vue-router';

const workspace = () => import('./ProductApp.vue');
const pages = {
  learning: '/',
  graph: '/graph',
  history: '/history',
  mistakes: '/mistakes',
  tests: '/history/test-courses',
  catalog: '/catalog',
  connections: '/settings/models',
  preferences: '/settings/preferences',
  legacy: '/legacy',
};

export function courseLocation(courseId: string, view?: 'outline' | 'classroom' | 'reading' | 'practice' | 'analysis') {
  if (view === 'outline') return { name: 'outline', params: { courseId } };
  if (view) return { name: 'course', params: { courseId, view } };
  return { name: 'course-entry', params: { courseId } };
}

export function createWorkspaceRouter(history: RouterHistory) {
  const router = createRouter({
    history,
    routes: [
      ...Object.entries(pages).map(([name, path]) => ({ name, path, component: workspace })),
      { path: '/profile', name: 'profile', redirect: '/learning-analysis/profile' },
      { path: '/learning-analysis', redirect: '/learning-analysis/overview' },
      { path: '/learning-analysis/:view(overview|profile|history)', name: 'learning-analysis', component: workspace },
      { path: '/courses/:courseId', name: 'course-entry', component: workspace },
      { path: '/courses/:courseId/outline', name: 'outline', component: workspace },
      { path: '/courses/:courseId/:view(classroom|reading|practice|analysis)', name: 'course', component: workspace },
      { path: '/:pathMatch(.*)*', name: 'not-found', component: workspace },
    ],
    scrollBehavior(to, from, saved) {
      if (to.name === 'learning-analysis' && to.params.view === 'history') return;
      if (saved) return saved;
      if (to.params.courseId && to.params.courseId === from.params.courseId) return;
      return { top: 0 };
    },
  });
  router.beforeEach(to => {
    if (to.name === 'catalog' && !['release', 'anchor', 'course_version'].some(key => key in to.query)) {
      return { name: 'learning', query: { library: 'shared' }, replace: true };
    }
    if (to.params.courseId && 'version' in to.query) {
      const query = { ...to.query };
      delete query.version;
      return { path: to.path, query, hash: to.hash, replace: true };
    }
  });
  return router;
}
