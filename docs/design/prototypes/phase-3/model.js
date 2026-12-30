import { bank, courses, questions, sampleAnswers } from './data.js';

const key = 'edumind:phase3-prototype:v1';
const initial = () => ({
  draft:{}, quiz:null, attempts:[], mastered:{}, saved:{}, selfReviews:{},
  collapsed:false, visitor:false, lessonVisits:[], analysisSampleLoaded:false,
});
function read(visitor) {
  try { return { ...initial(), ...JSON.parse(localStorage.getItem(storageKey(visitor)) || '{}'), visitor }; }
  catch { return { ...initial(), visitor }; }
}
function storageKey(visitor) { return visitor ? key+':guest' : key; }
function visitorSession() {
  try { return sessionStorage.getItem(key+':identity') === 'guest'; }
  catch { return false; }
}
export const state = read(visitorSession());
export const settings = { course:'banker', topic:'', attrs:[2,3,2,1] };
export const filters = { course:'', topic:'', type:'', difficulty:'', mastery:'pending' };
export let persistenceAvailable = true;
export function save() {
  try { localStorage.setItem(storageKey(state.visitor), JSON.stringify(state)); }
  catch { persistenceAvailable = false; }
}
export function reset() {
  Object.assign(state, initial(), { visitor:state.visitor });
  Object.assign(settings, { course:'banker', topic:'', attrs:[2,3,2,1] });
  Object.assign(filters, { course:'', topic:'', type:'', difficulty:'', mastery:'pending' });
  save();
}
export function switchVisitor(visitor) {
  save();
  Object.assign(state, read(visitor));
  try { sessionStorage.setItem(key+':identity',visitor?'guest':'local'); }
  catch { /* The current page still retains its simulated identity. */ }
}
export function question(id) { return [...questions, ...bank].find(item => item.id === id); }
export function courseOf(item) { return item.course || 'banker'; }
export function hasAnswer(value) {
  return Array.isArray(value) ? value.length > 0 : String(value ?? '').trim().length > 0;
}
export function grade(item, value) {
  if (!hasAnswer(value)) return 'blank';
  if (item.type === 'essay') return 'self';
  const expected = Array.isArray(item.answer) ? item.answer.join(',') : item.answer;
  const actual = Array.isArray(value) ? [...value].sort().join(',') : String(value).trim().normalize('NFKC');
  return expected === actual ? 'right' : 'wrong';
}
export function quizResult() {
  if (!state.quiz) return [];
  return questions.map(item => ({ item, value:state.quiz.answers[item.id], result:grade(item, state.quiz.answers[item.id]), at:state.quiz.at, kind:'quiz' }));
}
export function tally(records) {
  const counts = { right:0, wrong:0, self:0, blank:0 };
  records.forEach(record => { counts[record.result]++; });
  return counts;
}
export function seedAnswers() { state.draft = structuredClone(sampleAnswers); save(); }
export function submitQuiz() {
  if (state.quiz) return;
  state.quiz = { answers:structuredClone(state.draft), at:new Date().toISOString() };
  save();
}
export function addAttempt(item, value, kind, origin = '') {
  const entry = { id:Date.now() + '-' + (state.attempts.length + 1), question:item.id, value, kind, origin, result:grade(item, value), at:new Date().toISOString() };
  state.attempts.push(entry);
  if (entry.result === 'wrong') delete state.mastered[item.id];
  save();
  return entry;
}
export function records() {
  return [...quizResult().filter(entry => entry.result !== 'blank'),
    ...state.attempts.map(entry => ({ ...entry, item:question(entry.question) })).filter(entry => entry.item)]
    .sort((a,b) => a.at.localeCompare(b.at));
}
export function mistakes() {
  const all = records();
  const ids = new Set(all.filter(entry => entry.result === 'wrong').map(entry => entry.item.id));
  Object.keys(state.saved).filter(id => state.saved[id]).forEach(id => ids.add(id));
  return Array.from(ids).map(id => {
    const history = all.filter(entry => entry.item.id === id).reverse();
    return { item:question(id), history, wrong:history.filter(entry => entry.result === 'wrong').length, mastered:Boolean(state.mastered[id]) };
  }).filter(entry => entry.item && entry.history.length);
}
export function topicEvidence(course, topic) {
  const relevant = records().filter(entry => courseOf(entry.item) === course && entry.item.topics.includes(topic));
  const independent = [];
  const seen = new Set();
  relevant.forEach(entry => {
    if (entry.hinted || ['redo','similar'].includes(entry.kind) || !['right','wrong'].includes(entry.result) || seen.has(entry.item.id)) return;
    seen.add(entry.item.id);
    independent.push(entry);
  });
  const { right, wrong } = tally(independent);
  // Prototype thresholds. Only distinct first attempts supply objective evidence.
  let level = 4;
  if (wrong >= 2 && right === 0) level = 3;
  else if (right >= 3 && wrong === 0 && independent.some(entry => entry.item.attrs[2] === 3)) level = 0;
  else if (right >= 2 && wrong === 0 && independent.some(entry => entry.item.attrs[0] >= 2)) level = 1;
  else if (right > 0) level = 2;
  return { level, relevant, independent, right, wrong };
}
export function choosePractice(mode, original) {
  const course = original ? courseOf(original) : settings.course;
  let pool = bank.filter(item => courseOf(item) === course && item.id !== original?.id);
  const topic = original ? original.topics[0] : settings.topic;
  if (original && !pool.some(item => item.topics.includes(topic)) && course === 'banker') {
    pool = [...pool, ...questions.filter(item => item.type !== 'essay' && item.topics.includes(topic))];
  }
  const desired = mode === 'custom' ? settings.attrs : mode === 'challenge' ? [3,3,3,3] : [2,3,2,2];
  const last = state.attempts.at(-1)?.question;
  const score = (item) => {
    const focus = item.topics[0];
    const match = topic && focus === topic ? 24 : 0;
    const feedback = topicEvidence(course, focus);
    const wrong = !topic && ['weak','smart'].includes(mode) ? feedback.wrong * (mode === 'weak' ? 7 : 4) : 0;
    const dimensions = item.attrs.reduce((sum, value, index) => sum + Math.abs(desired[index] - value), 0);
    return match + wrong - dimensions - Number(item.id === last);
  };
  return pool.sort((a,b) => score(b) - score(a))[0] ?? original;
}
export const topicName = (course, topic) => courses[course]?.topics[topic]?.[0] ?? '全部知识点';
