import type { CourseGenerationJob } from "../api/courseGenerationJobs";

export const generationPhases = {
  outline: '规划课程大纲',
  'scene-content': '生成课堂画面',
  'scene-actions': '编排讲解与动作',
  assembly: '组装课堂',
};
export const generationLabels = { queued: '排队中', running: '生成中', succeeded: '课堂已就绪', failed: '生成失败' };
const failureMessages: Record<string, string> = {
  SKILL_DISABLED: '操作练习服务暂未开放。',
  REQUIRED_TEMPLATE_UNAVAILABLE: '本课需要的课件模板暂不可用。',
  INTERRUPTED: '课堂生成中断。',
  UNKNOWN_RESULT: '课堂生成中断，结果尚未确认。',
  RESULT_MISSING: '课堂生成已返回，但结果未能保存。',
  TAKEOVER_LIMIT: '课堂多次中断，已暂停生成。',
  GENERATION_TIMEOUT: '课堂生成超时。',
  PROVIDER_RATE_LIMITED: '生成服务正忙。',
  PROVIDER_TIMEOUT: '生成服务响应超时。',
  PROVIDER_TEMPORARILY_UNAVAILABLE: '生成服务暂不可用。',
  PROVIDER_INVALID_OUTPUT: '生成的内容不完整或格式有误。',
  ENGINE_UNAVAILABLE: '课堂生成服务暂不可用。',
  ENGINE_EXITED: '课堂生成意外中断。',
  ENGINE_REJECTED_OUTPUT: '生成的课件无法播放。',
  SIMULATION_HTML_INCOMPLETE: '仿真演示内容不完整。',
  SIMULATION_OUTPUT_TRUNCATED: '仿真演示尚未生成完整。',
  SIMULATION_VARIABLE_INVALID: '仿真演示的参数范围或选项有误。',
  SIMULATION_COMPARISON_INVALID: '仿真演示的对比结果与选项不匹配。',
  ARTIFACT_REJECTED: '课件未通过播放检查，具体原因未知。',
  UNSUPPORTED_SCENE_TYPE: '课堂暂不支持这类内容。',
  MODEL_BUDGET_EXHAUSTED: '本次生成无法完成整份大纲。',
  MODEL_INPUT_BUDGET_EXHAUSTED: '下一步需要处理的内容过长。',
  TRIAL_AUTHORIZATION_UNAVAILABLE: '本次试验的生成授权已失效。',
  TRIAL_CALL_LIMIT: '本次试验的授权请求次数已用完。',
  TRIAL_INPUT_LIMIT: '下一步超出本次试验授权的输入量。',
  TRIAL_TOKEN_LIMIT: '下一步超出本次试验授权的模型用量。',
};

const playbackReasons: Record<string, string> = {
  INVALID_FIELDS: '课件格式有误',
  EMPTY_CONTENT: '课堂画面缺少可播放内容',
  MISSING_NARRATION: '缺少有效的教师讲稿',
  INVALID_ELEMENT: '元素无法通过格式检查',
  DUPLICATE_ELEMENT_ID: '重复的元素标识',
  INVALID_TABLE_LAYOUT: '表格列宽或行结构无效',
  TABLE_MISSING_COLUMNS: '表格行缺少单元格，无法覆盖声明的列',
  DUPLICATE_CELL_ID: '表格单元格标识重复',
  INVALID_CELL: '表格单元格内容或合并范围无效',
  TABLE_SOURCE_AMBIGUOUS: '表格原始数据存在歧义，无法确认无损',
  TABLE_NUMBER_PRECISION: '表格数值精度无法无损保留',
  TABLE_OVERLAP: '表格合并单元格互相重叠',
  INVALID_CHART: '图表数据维度、类型或颜色无效',
  INVALID_CODE: '代码块字段或行标识无效',
  INVALID_IMAGE: '图片不是允许的内联图片',
  INVALID_ACTION_TARGET: '教师演示找不到对应的画面内容',
  INVALID_ACTION_STATE: '教师演示无法切换到指定状态',
  INVALID_ACTION_FIELDS: '教师演示步骤有误',
  INVALID_WIDGET: '互动课件配置无效',
  SCENE_BINDING: '场景与课程或大纲绑定不一致',
  COURSE_STRUCTURE: '整课顺序或标识不一致',
  SIZE_LIMIT: '课件超过保存大小限制',
};

export function generationFailure(job: CourseGenerationJob): string {
  const issue = job.diagnostic;
  if (issue && Object.hasOwn(playbackReasons, issue.reason)) return playbackReasons[issue.reason] + '。';
  const code = job.error_code ?? '';
  if (Object.hasOwn(failureMessages, code)) return failureMessages[code]!;
  if (code.startsWith('SIMULATION_')) return '仿真演示无法正常播放。';
  if (code.startsWith('PROVIDER_')) return '生成服务暂不可用。';
  return '课堂生成未完成。';
}

export function canContinue(job: CourseGenerationJob): boolean {
  return job.status === 'failed' && job.resume_available === true && !job.resume_blocker;
}

export function continuationHint(job: CourseGenerationJob, completed: number): string {
  const range = completed ? `可以先学习已完成的前 ${completed} 幕。` : '目前还没有可学习的课堂内容。';
  if (canContinue(job)) return '可从中断处继续生成。' + range;
  if (job.resume_blocker === 'RETRY_AFTER') return '请稍后再继续生成。' + range;
  const reason = job.resume_blocker === 'UNKNOWN_RESULT' ? '上次生成结果尚未确认。'
    : job.resume_blocker === 'CHECKPOINT_INVALID' || job.resume_blocker === 'CHECKPOINT_MISSING'
      ? '保存的进度不完整。'
      : job.resume_blocker?.startsWith('TRIAL_') && job.resume_blocker !== job.error_code
        ? failureMessages[job.resume_blocker] ?? '' : '';
  return reason + '课堂尚未完成，当前无法续做。' + range;
}
