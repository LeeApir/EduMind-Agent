const catalog = [
  {
    id: 'stack-v2',
    lesson: stackLesson,
    terms: ['栈', '入栈', '出栈', '盘子', '后进先出', '先进后出', 'stack', 'push', 'pop', 'lifo'],
    preview: () => plateDiagram({ plates: 2, focus: 'top', tag: '栈顶' }),
  },
  {
    id: 'binary-search',
    lesson: binarySearchLesson,
    terms: ['查找', '二分', '折半', '搜索', '有序数组', '升序数组', 'binary search'],
    preview: () => binarySearchDiagram(course, 2),
  },
].map(entry => {
  const card = document.querySelector(`[data-course="${entry.id}"]`);
  return {
    ...entry,
    card,
    name: card.querySelector('h3').textContent,
    entryLink: card.querySelector('.course-entry'),
  };
});

const goalForm = document.querySelector('#goal-form');
const goalInput = document.querySelector('#learning-goal');
const language = document.querySelector('#code-language');
const search = document.querySelector('#course-search');
const input = document.querySelector('#course-keyword');
const feedback = document.querySelector('.search-feedback');
const recent = document.querySelector('#recent-course');
const dynamic = new URLSearchParams(location.search).get('mode') === 'dynamic';

function withMode(href) {
  const url = new URL(href);
  if (dynamic) url.searchParams.set('mode', 'dynamic');
  return url;
}

const selectWorkspacePage = mountWorkspaceSidebar(document.querySelector('#workspace-sidebar'), {
  homeUrl: withMode(location.href.split('#')[0]).href,
  dynamic,
});
selectWorkspacePage('home');
if (dynamic) {
  document.querySelectorAll('[data-workspace-link], .course-entry').forEach(link => {
    link.href = withMode(link.href).href;
  });
}

for (const entry of catalog) {
  entry.card.querySelector('.course-preview').innerHTML = entry.preview();
  entry.entryLink.addEventListener('click', () => {
    writeRecentCourse({ course: entry.id });
  });
}

function findCourses() {
  const goal = input.value.trim().normalize('NFKC').toLowerCase();
  const matches = catalog.filter(entry => entry.terms.some(term => goal.includes(term)));
  for (const entry of catalog) {
    entry.card.hidden = matches.length > 0 && !matches.includes(entry);
  }
  feedback.textContent = !goal ? '' : matches.length ?
    `找到 ${matches.length} 门相关课程。` : '暂时没有匹配的课程，可以从下面两门课开始。';
}

function incomingProgress(params) {
  const id = params.get('course');
  if (!catalog.some(entry => entry.id === id)) return null;

  const record = { course: id };
  const rawCue = params.get('cue');
  if (params.has('scene') && /^\d+$/.test(rawCue ?? '')) {
    record.scene = params.get('scene');
    record.cue = Number(rawCue);
  }
  writeRecentCourse(record);
  return record;
}

function clearBridgeFragment() {
  const cleanUrl = new URL(location.href);
  cleanUrl.hash = '';
  try {
    history.replaceState(null, '', cleanUrl);
  } catch {
    // Some browsers restrict history updates for local files.
  }
}

function showRecentCourse(saved) {
  const entry = catalog.find(item => item.id === saved?.course);
  recent.hidden = !entry;
  document.querySelector('#recent-empty').hidden = Boolean(entry);
  if (!entry) return;

  const scene = entry.lesson.scenes.find(item => item.id === saved.scene);
  const canResume = scene && Number.isInteger(saved.cue) && saved.cue >= 0 && saved.cue < scene.cues.length;
  const link = recent.querySelector('#recent-link');
  const destination = new URL(entry.entryLink.href);
  if (canResume) {
    destination.searchParams.set('scene', scene.id);
    destination.searchParams.set('cue', saved.cue);
  }
  recent.querySelector('#recent-course-name').textContent = canResume ? entry.name : '上次打开 · ' + entry.name;
  recent.querySelector('#recent-scene').textContent = canResume ? scene.title : '';
  link.href = destination.href;
  link.textContent = canResume ? '继续学习' : '再次打开';
}

search.addEventListener('submit', event => {
  event.preventDefault();
  findCourses();
});
input.addEventListener('input', () => {
  if (!input.value.trim()) findCourses();
});

goalForm.addEventListener('submit', event => {
  event.preventDefault();
  const goal = goalInput.value.trim();
  if (!goal) {
    goalInput.setCustomValidity('请先描述一个学习目标。');
    goalInput.reportValidity();
    return;
  }
  const destination = withMode(goalForm.action);
  destination.hash = 'plan?' + new URLSearchParams({ goal, language: language.value });
  location.assign(destination.href);
});
goalInput.addEventListener('input', () => goalInput.setCustomValidity(''));

function restoreHomeState() {
  const inbound = new URLSearchParams(location.hash.slice(1));
  const position = incomingProgress(inbound);
  if (inbound.has('goal')) {
    goalInput.value = inbound.get('goal').slice(0, goalInput.maxLength);
    language.value = inbound.get('language') === '' ? '' : 'c';
    language.closest('details').open = language.value === '';
  }
  if (position || inbound.has('goal')) clearBridgeFragment();
  showRecentCourse(position ?? readRecentCourse());
}

restoreHomeState();
window.addEventListener('hashchange', restoreHomeState);
window.addEventListener('pageshow', event => {
  if (event.persisted) restoreHomeState();
});
