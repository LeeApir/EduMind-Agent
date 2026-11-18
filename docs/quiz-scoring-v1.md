# 测验精确文本评分规则 v1（现行）

`quiz_schema_version = 1`、`rule_version = quiz-exact-text-v1`。当前 `quiz_scoring.exercise_is_qualified` 接受生成来源的 `learning-resources-v1` 以及人工签核目录来源的 `catalog-content-v1`；均须为已发布且当前owner可读取的`exercise`资源。资源 ID 与版本由服务端读取；客户端提供的题干、标准答案、解释、分数、正确性和错误模式一律不作为评分依据。

## 题目和作答

- 资源内容为 `{"items": [...]}`，包含 2–4 道题。每道题严格包含 `id`、`question`、`answer`、`explanation` 四个非空字符串；`id` 在资源内唯一且不超过 128 字符。标准答案是被审核资源中的 `answer`，而不是请求字段。
- 请求作答为 1–10 个 `{question_id, answer}` 对象；`answer` 必须是长度不超过 500 字符的字符串。未知题目 ID、重复题目 ID、额外字段或非字符串答案均拒绝。未提交的题目按未答处理，不因只提交正确题而抬高得分。
- 现有 v1 练习是固定短答案题，不能用 LLM 作语义判断。题目必须在审核时保证标准答案适合精确匹配；主观题和需要同义改写判断的题目不属于本规则支持的客观题。

## 确定性计算

对作答和标准答案分别做 Unicode NFKC、大小写折叠、首尾及连续空白归一化，然后进行完全相等比较。不做模糊匹配、同义词推断或模型复判。逐题按资源顺序返回 `correct`、已审核的 `explanation` 和错误模式：未答/空白为 `blank_answer`，非空但不相等为 `answer_mismatch`，正确为空列表。总分为正确题数除以资源中全部题数；同一资源版本、规则版本和作答得到相同结果。

评分结果同时携带资源 ID/版本、schema 版本、规则版本、正确题数和总题数，由`quiz_submissions.py`在owner鉴权后写入只追加证据并维护幂等；评分与[掌握度准入](mastery-rules-v1.md#评分与证据准入边界)分别判断。未来新增选择题、接受多个标准答案或更复杂的错误模式时，必须发布新 schema/规则版本，不得静默修改 v1 含义。

## 自由课程兼容边界

`free_course_answers.py`的短文本比较复用本规则的归一化函数与标识；存在非`short_text`题目时使用独立的`free-course-typed-json-v1`规则。私有答案版本、类型化比较与曝光/首次完整作答记录属于自由课程契约，不将多种题型静默纳入本页v1资源schema。可学习、可判卷与可计掌握度是不同资格，详见[掌握度规则](mastery-rules-v1.md#评分与证据准入边界)。
