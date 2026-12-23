import type { CourseGenerationJob } from "../api/courseGenerationJobs";

export const generationPhases = {
  outline: '规划课程大纲',
  'scene-content': '生成课堂画面',
  'scene-actions': '编排讲解与动作',
  assembly: '组装课堂',
};
export const generationLabels = { queued: '排队中', running: '生成中', succeeded: '课堂已就绪', failed: '生成失败' };
export const generationFailureMessages: Record<string, string> = {
  SKILL_DISABLED: '操作练习服务未开放，保存的课程仍可学习。',
  REQUIRED_TEMPLATE_UNAVAILABLE: '当前所需的大纲或课件模板缺失，请恢复本地引擎模板。',

  INTERRUPTED: '生成过程中断，已就绪场景仍可学习。',
  GENERATION_TIMEOUT: '生成超时，已就绪场景仍可学习。',
  PROVIDER_RATE_LIMITED: '模型服务请求过多，请稍后重试。',
  PROVIDER_TIMEOUT: '模型服务响应超时，请稍后重试。',
  PROVIDER_TEMPORARILY_UNAVAILABLE: '模型服务暂时不可用，请稍后重试。',
  PROVIDER_CONFIGURATION_MISSING: '模型服务尚未配置。',
  PROVIDER_AUTHENTICATION_FAILED: '模型服务认证失败。',
  PROVIDER_INVALID_TARGET: '当前模型服务地址不可用，请检查服务端配置。',
  PROVIDER_CAPABILITY_UNAVAILABLE: '当前模型服务无法处理此生成任务。',
  PROVIDER_INVALID_OUTPUT: '模型返回的内容未通过格式检查。',
  ENGINE_UNAVAILABLE: '课堂引擎暂时不可用。',
  ENGINE_EXITED: '课堂引擎意外退出。',
  ENGINE_PROTOCOL_ERROR: '课堂引擎返回的进度信息无效。',
  ENGINE_REJECTED_OUTPUT: '课堂引擎未能组装模型返回的内容。',
  SIMULATION_HTML_INVALID: '旧版校验拒绝了这幕仿真 HTML，记录里没有具体失败项。',
  SIMULATION_HTML_INCOMPLETE: '仿真 HTML 缺失，或在标签、注释或脚本结束前中断。',
  SIMULATION_INLINE_SCRIPT_MISSING: '仿真 HTML 缺少可在沙箱运行的内联脚本或事件处理。',
  SIMULATION_JS_SYNTAX_ERROR: '仿真 HTML 的内联 JavaScript 有语法错误。',
  SIMULATION_OUTPUT_TRUNCATED: '模型回复达到输出长度上限，仿真 HTML 尚未输出完整。',
  SIMULATION_SCRIPT_IMPORT_UNSUPPORTED: '仿真脚本导入了其他资源，课堂沙箱需要自包含脚本。',
  SIMULATION_HTML_LIMIT_EXCEEDED: '仿真的元素标识或内联事件处理数量超过限制。',
  SIMULATION_CONFIG_MISSING: '模型返回的内容缺少互动仿真配置。',
  SIMULATION_CONFIG_INVALID: '互动仿真配置的格式无法读取。',
  SIMULATION_VARIABLE_INVALID: '互动仿真的变量范围、默认值或选项无效。',
  SIMULATION_PRESET_INVALID: '互动仿真的预设引用了未知变量或无效取值。',
  SIMULATION_COMPARISON_INVALID: '互动仿真的对比结果与变量或选项不匹配。',
  ARTIFACT_REJECTED: '课件未通过播放检查，历史记录缺少具体失败项，原因未知。',
  UNSUPPORTED_SCENE_TYPE: '当前播放器暂不支持这个场景类型。',
  MODEL_BUDGET_EXHAUSTED: '本次模型调用额度已用完。',
  MODEL_INPUT_BUDGET_EXHAUSTED: '下一步的提示词会超过本次输入预算。',
  GENERATION_FAILED: '课程生成遇到内部错误，请稍后重试。',
};

const playbackReasons: Record<string, string> = {
  INVALID_FIELDS: '课件字段格式或类型无效',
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
  INVALID_ACTION_TARGET: '教师动作目标不存在或类型不匹配',
  INVALID_ACTION_STATE: '教师动作的变量或状态值无效',
  INVALID_ACTION_FIELDS: '教师动作字段或类型无效',
  INVALID_WIDGET: '互动课件配置无效',
  SCENE_BINDING: '场景与课程或大纲绑定不一致',
  COURSE_STRUCTURE: '整课顺序或标识不一致',
  SIZE_LIMIT: '课件超过保存大小限制',
};

export function generationFailure(job: CourseGenerationJob): string {
  if (job.task_engine_mode && job.error_code === 'MODEL_BUDGET_EXHAUSTED' && job.budget
    && job.budget.remaining_calls < job.budget.classroom_minimum_calls) {
    return '剩余模型请求额度不足以完成整份课堂大纲。';
  }
  const issue = job.diagnostic;
  const reason = issue && Object.hasOwn(playbackReasons, issue.reason) && playbackReasons[issue.reason];
  if (!issue || !reason) return generationFailureMessages[job.error_code ?? ''] ?? '课程生成未能完成。';
  const position = [
    issue.element && `元素 ${issue.element}`,
    issue.row && `第 ${issue.row} 行`,
    issue.cell && `第 ${issue.cell} 个单元格`,
    issue.action && `动作 ${issue.action}`,
    issue.action_type,
    issue.field && `字段 ${issue.field}`,
  ].filter(Boolean).join(' · ');
  return position ? `${reason}（${position}）。` : reason + '。';
}

export const resumeBlockerMessages: Record<string, string> = {
  SKILL_DISABLED: "操作练习服务未开放。",
  CALL_BUDGET: '剩余请求数不足以完成剩余课堂，无法续做。',
  INPUT_BUDGET: '输入字节额度已用尽，无法续做。',
  UNKNOWN_RESULT: '任务中断或上次请求结果尚未确认，当前无法安全续做。',
  GENERATION_DISABLED: '当前生成服务未开放。',
  CHECKPOINT_MISSING: '缺少可续做的原始大纲。',
  CHECKPOINT_INVALID: '保存的生成检查点不完整。',
  UNSUPPORTED_OUTLINE: '大纲仍含当前播放器无法承接的能力。',
  RESUME_LIMIT: '已达到手动续做次数上限。',
  FAILURE_NOT_RESUMABLE: '当前失败状态无法安全续做。',
};
