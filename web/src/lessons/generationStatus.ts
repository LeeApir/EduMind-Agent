import type { CourseGenerationJob } from "../api/courseGenerationJobs";

export const generationPhases = {
  outline: '规划课程大纲',
  'scene-content': '生成课堂画面',
  'scene-actions': '编排讲解与动作',
  assembly: '组装课堂',
};
export const generationLabels = { queued: '排队中', running: '生成中', succeeded: '课堂已就绪', failed: '生成失败' };
export const automaticHint = '自动恢复中，无需重复操作。';
export const pendingHint = '上次生成结果尚待核实，请稍后查看进度。';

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
  OUTPUT_TRUNCATED: '内容未生成完整。',
  SIMULATION_OUTPUT_TRUNCATED: '仿真演示尚未生成完整。',
  SIMULATION_VARIABLE_INVALID: '仿真演示的参数范围或选项有误。',
  SIMULATION_COMPARISON_INVALID: '仿真演示的对比结果与选项不匹配。',
  ARTIFACT_REJECTED: '课件未通过播放检查，具体原因未知。',
  UNSUPPORTED_SCENE_TYPE: '课堂暂不支持这类内容。',
  MODEL_BUDGET_EXHAUSTED: '本次生成无法完成整份大纲。',
  MODEL_INPUT_BUDGET_EXHAUSTED: '下一步需要处理的内容过长。',
  PROVIDER_CAPABILITY_UNAVAILABLE: '当前没有可用的模型配置。',
  CONTEXT_LIMIT: '本次生成需要处理的内容过长。',
  TRIAL_AUTHORIZATION_UNAVAILABLE: '当前没有生成权限。',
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

export function awaitingResult(job: CourseGenerationJob): boolean {
  return !job.continuation && job.status === 'failed' && (job.resume_blocker === 'UNKNOWN_RESULT' || job.error_code === 'UNKNOWN_RESULT');
}

export function generationFailure(job: CourseGenerationJob): string {
  if (awaitingResult(job)) return pendingHint;
  const issue = job.diagnostic;
  if (issue && Object.hasOwn(playbackReasons, issue.reason)) return playbackReasons[issue.reason] + '。';
  const code = job.error_code ?? '';
  if (Object.hasOwn(failureMessages, code)) return failureMessages[code]!;
  if (code.startsWith('SIMULATION_')) return '仿真演示无法正常播放。';
  if (code.startsWith('PROVIDER_')) return '生成服务暂不可用。';
  return '课堂生成未完成。';
}

export function needsCostConsent(job: CourseGenerationJob) {
  return job.continuation?.confirm_cost === true || job.continuation?.reason === 'cost_confirmation';
}

export function recoverySummary(job: CourseGenerationJob): string {
  const projection = job.continuation;
  if (!projection) return '';
  const { next, reason, retry_at } = projection;
  const scene = '第 ' + next?.scene_order + ' 幕';
  const step = next ? {
    outline: '从课程大纲开始',
    content: '从' + scene + '课件开始',
    actions: scene + '画面已保存，从讲解与动作继续',
    assemble: '从' + scene + '的组装与校验继续',
    publish: '全部课堂内容已保存，继续整课校验与发布',
  }[next.kind] + (next.kind === 'publish' ? '。' : '，自动完成至课尾并发布。') : '';
  const hint = reason ? {
    retry_backoff: '暂时中断，正在等待重试。',
    protection_wait: '上次请求结果尚未确认，请等待进度更新。',
    capacity_busy: '生成服务正忙，请稍后查看进度。',
    provider_cooling: '生成服务暂时限流，请稍后查看进度。',
    service_unavailable: '生成服务暂不可用，请联系管理员恢复服务后重新读取进度。',
    authorization_required: '需要重新确认生成授权。',
    cost_confirmation: '上次请求可能已计费，继续可能再次计费。',
    step_attention: canContinue(job) ? '可从中断处继续。' : '当前步骤需要处理，请稍后重新读取进度。',
  }[reason] : '';
  const time = retry_at ? '最早可重试时间为 ' + new Date(retry_at).toLocaleString('zh-CN') + '，以最新进度为准。' : '';
  const risk = needsCostConsent(job) && reason !== 'cost_confirmation' ? '上次请求可能已计费，继续可能再次计费。' : '';
  return step + hint + risk + time;
}

export function needsAccountBinding(job: CourseGenerationJob) {
  return job.scheduler_version === 2 && job.policy === 'step' && job.status === 'failed'
    && job.resume_available === false && job.continuation?.reason === 'authorization_required'
    && Boolean(job.continuation.next) && !job.auto_recovering
    && job.error_code !== 'UNKNOWN_RESULT' && (!job.resume_blocker || job.resume_blocker === 'OM_RESUME_UNAVAILABLE');
}

export function canContinue(job: CourseGenerationJob): boolean {
  if (job.continuation) {
    const { reason, next } = job.continuation;
    return job.status === 'failed' && job.resume_available === true && !!next
      && (!reason || reason === 'cost_confirmation' || reason === 'step_attention') && !job.resume_blocker;
  }
  return job.status === 'failed' && job.resume_available === true && !job.resume_blocker && !awaitingResult(job);
}

export function continuationHint(job: CourseGenerationJob, completed: number): string {
  const range = completed ? `可以先学习已完成的前 ${completed} 幕。` : '目前还没有可学习的课堂内容。';
  if (awaitingResult(job)) {
    return '重新读取进度只会查询状态。' + range;
  }
  if (canContinue(job)) return '可从中断处继续生成。' + range;
  if (job.resume_blocker === 'RETRY_AFTER') return '请稍后再继续生成。' + range;
  const reason = job.resume_blocker === 'CHECKPOINT_INVALID' || job.resume_blocker === 'CHECKPOINT_MISSING'
      ? '保存的进度不完整。'
      : job.resume_blocker?.startsWith('TRIAL_') && job.resume_blocker !== job.error_code
        ? failureMessages[job.resume_blocker] ?? '' : '';
  return reason + '课堂尚未完成，当前无法续做。' + range;
}
