import { courses, levels } from './data.js';
import { courseOf, grade, question, quizResult, records, save, state, topicEvidence } from './model.js';

export const timeRanges = [['7','近 7 天'],['30','近 30 天'],['90','近 90 天'],['all','全部时间']];
export const activityTypes = {
  quiz:'完成基础测验', classroom:'学习课堂', handout:'阅读讲义', review:'完成错题巩固', practice:'完成个性化练习',
};
const defaultFilters = () => ({ range:'7', profileCourse:'banker', course:'', type:'', historyRange:'30' });
export const learningFilters = defaultFilters();
export function resetLearningFilters() { Object.assign(learningFilters,defaultFilters()); }

export function localDay(date) {
  const local = new Date(date);
  const month = String(local.getMonth()+1).padStart(2,'0');
  const day = String(local.getDate()).padStart(2,'0');
  return `${local.getFullYear()}-${month}-${day}`;
}
function offsetDay(days) {
  const date = new Date();
  date.setHours(0,0,0,0);
  date.setDate(date.getDate()+days);
  return date;
}
export function dayLabel(day) {
  if (day===localDay(offsetDay(0))) return '今天';
  if (day===localDay(offsetDay(-1))) return '昨天';
  return day.replace(/^(\d{4})-(\d{2})-(\d{2})$/, '$1 年 $2 月 $3 日');
}
export function lessonRoute(type,course,topic) {
  return [type,...(course==='banker'?[]:[course]),topic].filter(Boolean).join('/');
}
export function courseAnalysisRoute(course,topic) { return lessonRoute('analysis',course,topic); }
export function lessonTopic(course,topic) {
  return Object.hasOwn(courses[course].topics,topic) ? topic : course==='banker'?'request':Object.keys(courses[course].topics)[0];
}
export function noteLesson(type,course,topic) {
  const position = lessonTopic(course,topic);
  state.lessonVisits.push({ type,course,topic:position,at:new Date().toISOString() });
  save();
}

export function loadAnalysisSample() {
  if (state.analysisSampleLoaded) return;
  const samples = [
    [-45,'p-state','1','smart'],[-38,'p-boundary','0','smart'],
    [-6,'p-data','0','smart'],[-6,'p-need','0','weak'],
    [-4,'p-stack-order','2','smart'],[-4,'p-stack-peek','0','smart'],[-4,'p-stack-match','1','custom'],
    [-3,'p-request','0','smart'],[-3,'p-request-deep','1','challenge'],[-3,'p-safety','1','smart'],
    [-3,'p-safety-deep','0','challenge'],[-3,'p-state','1','smart'],[-3,'p-limits','0','challenge'],
    [-2,'p-ordered','0','smart'],[-2,'p-ordered-variant','0','challenge'],[-2,'p-boundary-variant','0','weak'],
    [-1,'p-stack-match','0','redo'],[-1,'p-request','1','redo'],[-1,'p-safety','1','similar'],
    [-1,'p-boundary','1','weak',true],
  ];
  const sampleTime = (day,minute) => new Date(offsetDay(day).setHours(12,minute)).toISOString();
  for (const [index,[day,id,value,kind,hinted=false]] of samples.entries()) {
    const item = question(id);
    if (!item) continue;
    state.attempts.push({ id:'sample-'+index, question:id, value, kind, hinted, result:grade(item,value), at:sampleTime(day,index+10) });
  }
  state.lessonVisits.push(
    { type:'handout',course:'banker',topic:'request',at:sampleTime(-1,44) },
    { type:'classroom',course:'banker',topic:'need',at:sampleTime(-1,48) },
    { type:'classroom',course:'banker',topic:'safety',at:sampleTime(-1,52) },
    { type:'classroom',course:'banker',topic:'request',at:sampleTime(-1,56) },
  );
  state.analysisSampleLoaded = true;
  save();
}
export function learningActivities() {
  const attempts = records().filter(entry => entry.kind!=='quiz');
  const entries = [...state.lessonVisits, ...attempts.map(entry => ({
    course:courseOf(entry.item), type:['redo','similar'].includes(entry.kind)?'review':'practice', at:entry.at, entry,
  }))];
  if (state.quiz) entries.push({course:'banker',type:'quiz',at:state.quiz.at,quiz:quizResult()});
  return entries.sort((a,b) => a.at.localeCompare(b.at));
}
function inRange(at, range) {
  return range==='all' || new Date(at)>=offsetDay(1-Number(range));
}
function practiceCount(event) {
  if (event.quiz) return event.quiz.filter(entry=>entry.result!=='blank').length;
  return event.entry ? 1 : 0;
}
export function overviewData() {
  const all = learningActivities();
  const events = all.filter(event=>inRange(event.at,learningFilters.range));
  const days = new Map();
  for (const event of events) {
    const day = localDay(event.at);
    if (!days.has(day)) days.set(day,{});
    const counts = days.get(day);
    counts[event.course] = (counts[event.course] ?? 0) + practiceCount(event);
  }
  const firstDay = learningFilters.range==='all' && events.length
    ? localDay(events[0].at) : localDay(offsetDay(1-(Number(learningFilters.range)||7)));
  const lastDay = localDay(offsetDay(0));
  const bars = [];
  const day = new Date(firstDay+'T00:00:00');
  while (localDay(day)<=lastDay) {
    const key = localDay(day);
    const counts = days.get(key) ?? {};
    bars.push({ day:key,counts,total:Object.values(counts).reduce((sum,value)=>sum+value,0) });
    day.setDate(day.getDate()+1);
  }
  const courseRows = Object.entries(courses).map(([course,details]) => {
    const distribution = levels.map(()=>0);
    Object.keys(details.topics).forEach(topic => distribution[topicEvidence(course,topic).level]++);
    return { course, name:details.name, distribution, total:Object.keys(details.topics).length,
      practices:events.filter(event=>event.course===course).reduce((sum,event)=>sum+practiceCount(event),0),
      latest:all.findLast(event=>event.course===course)?.at };
  });
  return { bars, courseRows, days:days.size, activeCourses:new Set(events.map(event=>event.course)).size,
    completed:events.reduce((sum,event)=>sum+practiceCount(event),0), reviewed:events.filter(event=>event.type==='review').length };
}
export function historyGroups() {
  const merged = [];
  for (const event of learningActivities()) {
    const last = merged.at(-1);
    if (['classroom','handout'].includes(event.type) && last?.course===event.course && last.type===event.type) merged[merged.length-1] = event;
    else merged.push(event);
  }
  const groups = new Map();
  for (const event of merged.reverse()) {
    if (!inRange(event.at,learningFilters.historyRange) ||
        (learningFilters.course && event.course!==learningFilters.course) ||
        (learningFilters.type && event.type!==learningFilters.type)) continue;
    const day = localDay(event.at);
    if (!groups.has(day)) groups.set(day,[]);
    groups.get(day).push(event);
  }
  return groups;
}

const abilityNames = ['概念理解','逻辑推理','错误诊断','过程追踪','综合应用','知识迁移'];
const abilitiesByQuestion = {
  q1:[0], q2:[1,2], q3:[0,1], q4:[0,3], q5:[1,3], q6:[2,3], q7:[0,3],
  'p-data':[0], 'p-need':[0,3], 'p-request':[1,2], 'p-request-deep':[1,4,5],
  'p-safety':[1,3], 'p-safety-deep':[1,3,4,5], 'p-state':[0,2], 'p-limits':[2,5],
  'p-ordered':[0,1], 'p-boundary':[2,3], 'p-ordered-variant':[1,5], 'p-boundary-variant':[2,3],
  'p-stack-order':[0,3], 'p-stack-peek':[0,3], 'p-stack-match':[1,2],
};
export function profileData(course) {
  const attempts = records().filter(entry=>courseOf(entry.item)===course);
  const reviews = attempts.filter(entry=>['redo','similar'].includes(entry.kind));
  const hinted = attempts.filter(entry=>entry.hinted);
  const firstAttempts = new Map();
  for (const entry of attempts) {
    if (entry.hinted || ['redo','similar'].includes(entry.kind) || !['right','wrong'].includes(entry.result)) continue;
    if (!firstAttempts.has(entry.item.id)) firstAttempts.set(entry.item.id,entry);
  }
  const independent = [...firstAttempts.values()];
  const axes = abilityNames.map((name,index) => {
    const proof = independent.filter(entry=>(abilitiesByQuestion[entry.item.id] ?? []).includes(index));
    const right = proof.filter(entry=>entry.result==='right').length;
    return { name,proof,right,score:proof.length>=2?right/proof.length:null };
  });
  return { attempts,independent,reviews,hinted,axes,topics:new Set(attempts.flatMap(entry=>entry.item.topics)).size,
    latestRight:independent.findLast(entry=>entry.result==='right'),latestWrong:independent.findLast(entry=>entry.result==='wrong') };
}
