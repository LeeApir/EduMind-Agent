// Prototype-only progress. The return link also works when file URLs use separate storage.
const recentCourseKey = 'edumind.prototype.recent-course.v1';

function readRecentCourse() {
  try {
    return JSON.parse(localStorage.getItem(recentCourseKey));
  } catch {
    return null;
  }
}

function writeRecentCourse(record) {
  try {
    localStorage.setItem(recentCourseKey, JSON.stringify(record));
  } catch {
    // The return link still carries the classroom position.
  }
}

function trackClassroomProgress(id, homeLink) {
  if (new URLSearchParams(location.search).get('mode') === 'dynamic') {
    const destination = new URL(homeLink.href);
    destination.searchParams.set('mode', 'dynamic');
    homeLink.href = destination.href;
  }
  const saved = readRecentCourse();
  let current = saved?.course === id ? saved : { course: id };
  const remember = () => {
    if (window.top === window) writeRecentCourse(current);
    homeLink.hash = new URLSearchParams(current).toString();
  };
  remember();
  return player => {
    const scene = player.scene().id;
    const cue = player.cueIndex;
    if (current.scene === scene && current.cue === cue) return;
    current = { course: id, scene, cue };
    remember();
  };
}
