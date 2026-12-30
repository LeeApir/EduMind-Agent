# ADR0087 · 正式账号的模型设置与派发授权

状态：T215 定向修订，2026-12-30 用户已确认 A–C，T216 独立复核已通过。依据 [PRD](../PRD.md) §3.8、§9.1、[设置决策 62](../design/phase-3-learning/settings.md)、[ADR0008](0008-provider-credentials-and-egress-boundary.md)、[ADR0072](0072-unified-accounts.md)、[ADR0086](0086-daily-5218.md)。已确认五页布局、本人 Key、默认及七项覆盖、北京时间自然月、旧凭据期限，以及四种操作分开。用户随后确认[设置决策 66](../design/phase-3-learning/settings.md)，用量和授权按以下修订执行。

## A. 复用与隔离

| 现有入口及实现 | 日常站承接 |
|---|---|
| [OpenAPI](../api/openapi.yaml) 的 `/api/providers/catalog`、`/api/providers/connections`、连接详情、temporary-credentials、test、models 和 models/refresh。 | 预设允许读取同一公开目录。旧接口只保留原权限内 GET（含本地缓存）与 DELETE 连接撤销，撤销继续检查原会话及数字 If-Match。停止新增、修改、提交临时凭据、刷新模型和测试。正式账号入口另设资源命名空间，共用校验、规范化、信封、网关和错误清洗。缓存模型清单只作输入帮助，读取不出站。首版手工配置模型 ID，免去隐式远端枚举。 |
| [model_preferences.py](../../backend/app/api/model_preferences.py) 和旧 `/api/model-preferences/{task_profile}` 按档位绑定版本并可含 fallback、consent。 | 只保留 GET 列表，停用 PUT。旧记录可作为本人只读参考，绝不自动转成七项映射、启用或实际费用授权。新页面使用产品用途而非内部档位。 |
| [出站门禁](../../backend/app/services/provider_connection_dispatch.py) 和 [provider_target](../../backend/app/core/provider_target.py) | 复用目标 Guard、发送围栏、用量及结算。后台新增独立账号权限解析，不能伪造发起会话。 |
| [真实路由](../../web/src/router.ts) 的 `/settings/models` 和 `/settings/preferences` | 只显示一套新版设置。两个旧链接分别映射到提供方和后台任务模型，表单编号经本账号校验。新设置分区保留安全的站内返回目标，按 owner 隔离，切号同步清空加载结果、表单、费用和返回位置。访客按现有登录引导。 |

上述停用的旧方法在原鉴权和写入保护后统一返回 410 LEGACY_SETTINGS_RETIRED，不写入、不外发，也不自动转交新接口。

正式账号 Key 使用独立账号域的可版本化信封，沿用 ADR0008 加密与 KEK 管理。AAD 明确绑定 owner、连接 ID、规范化目标、提供方与协议、凭据代次；旧会话信封原样保留原 AAD、原期限和撤销途径，旧持久模式仍是会话限时，临时 handle 仍单次且不得进入后台。不复制或重包成账号 Key。系统服务端密钥独立，账号路由缺配置或失败时不代用。读响应只返状态及版本，不返密文、片段或指纹。密钥只在此次提交内存，发送表单后清空；失败也不回显。换号、退出及取消清空敏感输入，退出结束当前登录会话，保留账号 Key，已获账号授权的后台任务可继续。本人可单独撤销账号 Key。

后台持久化仅存 owner、课程/证据版本、用途、配置和授权引用、阶段及收据。本人授权的新任务入队时冻结解析出的目标及授权代次；每次发前按正式账号仍有效、现行归属、权限、当时保存的路由、Key 版本、能力和取消状态原子核验，临时解密后按原有首字节围栏派发。登出或同账号重登不借用新 session 给旧会话工作续权。账号闭锁/删除、撤销 Key、换目标、撤回许可、相关配置与实际绑定冲突时停止未派发和后续阶段，已派发继续结算，迟到结果不得越过发布围栏。配置改变时旧任务不自动改绑。本人按原业务继续时，经显式确认可在原版本、缺口及前序结算允许下接受新绑定，原收据及未决不变。新任务使用新分配。无有效 keyring、数据库或无法核实账号时发送失败关闭。

## B. API 契约

统一前缀 `/api/settings`。正式 session、服务端取 owner、同源及原 CSRF，敏感读写均 no-store。列表和详情不暴露其他账号对象，跨账号按不存在处理。资源修改与删除需按 GET 返回的 ETag 发送 If-Match，缺失 428，版本不符 412；并发删除引用对象需事务校验。清空字段用明确 null，省略表示不变。资源详情 GET 及创建、修改成功响应返回当前强 ETag。列表供定位，修改或删除前先读资源详情或沿用最近成功写入返回的 ETag。成功删除返回 204。缺少或不可用能力使用安全状态，错误正文不包含上游内容。响应使用 [固定样例](../api/account-model-settings.examples.json) 的蛇形字段与安全错误体。所有写入除已获准的一次测试外均为零出站。

| 方法与相对路径 | 请求、响应和约束 |
|---|---|
| GET/POST `/providers`，GET/PATCH/DELETE `/providers/{id}` | 提供方字段为名称、类型、base_url、协议及受限 timeout_ms；secret 仅写入。返回 id、配置版本、credential_state。换规范地址、类型或协议须先撤销原目标的凭据与授权；可明确提交一份新 secret 替换，原 Key 不发送到新目标。仅改显示名保留凭据。置空 secret 独立撤销。存在模型引用时删除返回 409 及本人关联模型。 |
| GET `/dispatch-scopes?purposes=…` | 只读返回 scopes，省略 purposes 查看全部用途。每个可授权项含 state=available、scope_id、本人所选提供方与版本、规范目标及协议、模型 ID 与版本、用途、外发数据类别、能力版本和 expires_at。不含报价。不可用项标明原因，不发请求。 |
| POST `/providers/{id}/test`，GET `/providers/{id}/test/{operation_id}` | 点击一次提交 operation_id 和 consent（accepted=true、config_version、model_id、data_categories 固定为 ["probe"]）。允许直接输入尚未保存的模型 ID。无需报价或二次确认。重复 operation_id 同内容只能读取原状态；异内容返回 409 OPERATION_CONFLICT。客户端对未决操作只 GET 原回执，不重发 POST 或换编号。结果包括连接状态与已核实能力范围，探针不携带课程、聊天或学生证据。测试不启用学习出站。 |
| GET/POST `/models`，GET/PATCH/DELETE `/models/{id}` | 请求含 provider_id、model_id、display_name、可空 context_limit、output_limit、能力偏好。能力偏好可禁用或收紧，用户输入不能扩大已验证能力。返回模型配置及按协议核实的有效能力、证据状态。引用中的默认或覆盖模型阻止删除并返回关联；先改选或清空。换关联提供方或实际模型请求 ID 后旧授权失效。 |
| GET/PUT `/model-routing` | 原子更新 default_model_id 与七项 overrides。null 跟随默认，全部恢复跟随写七个 null。每个用途只解析一次有效 ID，返回 inherited、resolved_model_id、state；缺默认、缺密钥、能力不足、未授权均分项反馈。不兼容的模型可保存作选择，但对应任务不能调用；禁止静默降级跨连接。 |
| GET/PATCH `/general` | home_view 为 null、recent 或 shared；locale 取已实现的语言标识，null 使用应用默认。首次未设置沿用原首页规则。默认模型展示读路由快照，不另存第二份。 |
| GET `/usage?month=YYYY-MM` | 当前账号的月度统计和该年每日活动，见 C。 |
| GET/PATCH `/budget` | 仅保留 paused 和 limits 数组，各币种 reminder_amount_micros 为正整数微单位，null 取消提醒，省略保持。仅按可估部分提醒，不限额。恢复派发仍须有效授权。 |
| GET/POST `/dispatch-permissions`，GET/DELETE `/dispatch-permissions/{id}` | POST 提交 accepted=true 和 scope_ids。事务校验本人、目标、用途、数据范围、版本与有效期，全部通过后返回授权记录与代次。过期或变化返回 409 SCOPE_EXPIRED 或 SCOPE_STALE，跨账号 404。授权本身无派发。保留读取与撤销。 |

七项键为 classroom、handout、basic_quiz、explanation、variant、personalized、evaluation。沿用 ADR0086 的业务触发。按现有步骤核对能力与外发类别，课堂依步骤需要合成课件、讲稿或结构化大纲；讲义按当前独立任务协议；测验三阶段及变式、个性化、评价成稿与独立审核需各自实际结构化能力；讲解按其现行请求形状。一个模型可以服务多项，审核仍是独立步骤，改变某项模型不变更其他项。有效输出窗口按 ADR0084 计算，与 UI 首选值取可用交集。生成和审核的每个实际目标都须在授权内。

## C. 一键测试与用量统计

保存、刷新和读取均不出站。展示已保存的提供方目标、模型及可能计费的提示。本人点击后直接发一次固定内容，不需要报价或弹窗确认。目标版本改变返回 409 CONFIG_STALE。只记录实际证实的能力，文本测试不代表支持结构化输出。已授权学习任务按原触发方式执行，授权确认快照的期限不作为日常许可期限。换目标、变更用途或扩大数据范围重新确认。

复用全 DNS 地址校验、固定目标连接及 TLS/Host 检查，默认拒绝本地、私网、链路本地或元数据地址；本机例外仍须管理员的既有精确白名单。无重定向、环境代理或降级。保存地址拒绝 URL 用户信息、查询中的凭据及片段。出站前重新核对目标绑定，不把任意用户填写值直接视为经过验证的提供方。

按本人、北京时间自然月及实际派发时间归集。以唯一请求收据去重，重放、迟到结算、重复读取不增加调用数，未知结果不重发。优先采用提供方返回的 Token，使用估计值时记录 estimated_calls，无法确定时保留缺失状态。用量统计不保存密钥、提示词和回答。各维度是同一批调用的不同视图，不叠加合计。

- month、time_zone、totals、models、courses、days、estimates、unpriced_calls 构成用量响应。totals、各模型行和各课程用途行共用 total_calls、prompt_tokens、completion_tokens、total_tokens、estimated_calls。模型行另含 provider_id、model_id。课程行另含 course_id、title、purpose，仅展示本人仍有权读取的课程，未关联课的测试不摊入课程。
- days 按所选月份所在年返回有活动的日期，每项包含 date、total_tokens、total_calls。无记录时返回空数组。其余维度按所选月统计。
- 仅对已知渠道和模型使用本地已有的单价。输入 Token 乘输入单价加输出 Token 乘输出单价，按单价单位换算。按请求保留原估算，estimates 按币种分列 currency 和 estimated_cost_micros。无法估计的调用计入 unpriced_calls，不借用其他模型价格，不将未知标成免费。仅作参考，实际以服务商账单为准。
- 不要求完整价格表，不联网核价，不弹涨价确认，暂不实现金额预算。缺价、价格变化、估算错误、达到提醒值均不阻断测试或学习。实际授权、目标、能力、并发和未决保护独立生效。

## D. T216 复核范围

1. 正式账号加密保存、独立撤销、已授权任务的退出后行为及换目标重新确认。
2. 单套新版设置、旧接口只读与撤销、版本及引用冲突、缺配置不代用系统凭据。
3. 一键固定探针、未知回执防重、自带 Key 渠道缺价可用、按决策 66 进行 Token 统计、分币种估算与提醒。

用户已确认以上规则。T216 已放行 T217 和 T212。本文与样例均未修改运行 OpenAPI、实现、实际授权或站点。
