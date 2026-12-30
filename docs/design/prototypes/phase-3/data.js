export const courses = {
  banker: { name: '银行家算法', subject: '操作系统', topics: {
    state: ['安全状态', '区分安全、不安全与已经发生死锁的状态。', '第 2 幕 · 从安全状态到安全序列'],
    data: ['资源数据结构', '识别 Max、Allocation、Available 和 Need 在算法中的角色。', '第 3 幕 · 资源分配表'],
    need: ['Need 矩阵计算', '根据 Max 与 Allocation 计算进程尚需资源。', '第 4 幕 · 计算剩余需求'],
    safety: ['安全性算法', '用 Work 模拟进程完成与资源释放，验证安全序列。', '第 5 幕 · 寻找安全序列'],
    request: ['资源请求算法', '逐项检查请求量，试分配并重新判断系统是否安全。', '第 6 幕 · 请求、试分配与回滚'],
    limits: ['算法局限性', '分析最大需求未知或频繁变化时算法为何难以应用。', '第 8 幕 · 使用前提与局限'],
  }},
  binary: { name: '二分查找', subject: '数据结构', topics: {
    ordered: ['有序性与查找区间', '解释有序性如何支持排除一半区间。', '第 1 幕 · 折半的依据'],
    boundary: ['边界更新', '维护闭区间并正确处理查找失败。', '第 2 幕 · 更新左右边界'],
  }},
  stack: { name: '栈与后进先出', subject: '数据结构', topics: {
    lifo: ['后进先出', '根据入栈顺序推断下一次出栈的元素。', '第 1 幕 · 栈顶与栈底'],
    operations: ['入栈与出栈', '区分 push、pop 和 peek，并识别空栈。', '第 2 幕 · 基本操作'],
    matching: ['括号匹配', '用栈保存未配对的左括号。', '第 3 幕 · 括号匹配'],
  }},
};

export const typeNames = { single: '单选题', multiple: '多选题', judge: '判断题', fill: '填空题', essay: '简答题' };
export const levels = [
  ['熟练掌握', '#328365', '#e2f2eb'],
  ['基本掌握', '#4674a8', '#e8eff9'],
  ['初步掌握', '#a26a24', '#f8eedc'],
  ['尚未掌握', '#b5534a', '#f9e9e6'],
  ['待评估', '#69768e', '#edf0f5'],
];
export const dimensions = [
  ['难度', '基础理解', '常规应用', '深入推理'],
  ['重要度', '拓展', '重点', '核心'],
  ['创新度', '课堂同类题', '条件变式', '新情境迁移'],
  ['综合度', '单知识点', '多知识点结合', '综合应用'],
];
export const modes = [
  ['smart', '智能推荐', '根据近期作答推荐下一道题', 'spark'],
  ['weak', '薄弱点强化', '优先复习待巩固的知识点', 'target'],
  ['challenge', '进阶挑战', '尝试更复杂的应用场景', 'layers'],
  ['custom', '自定义练习', '按需调整题目的四维属性', 'sliders'],
];

export const questions = [
  { id:'q1', type:'single', topics:['state'], title:'银行家算法属于以下哪一种策略？',
    options:['死锁预防','死锁避免','死锁检测','死锁解除'], answer:'1', attrs:[1,3,1,1],
    explanation:'银行家算法在批准资源请求之前预测试分配后的安全性。若无法保证所有进程有序完成，就推迟该次请求，因此属于死锁避免。' },
  { id:'q2', type:'single', topics:['request','safety'], title:'请求量未超过 Need 和 Available，能否立即批准？',
    options:['可以立即批准','还需试分配并检查安全性'], answer:'1', attrs:[2,3,1,2],
    explanation:'先检查 Request ≤ Need 和 Request ≤ Available，再试分配并运行安全性算法。找不到安全序列时撤销试分配，让该进程等待。' },
  { id:'q3', type:'judge', topics:['state'], title:'系统处于安全状态时，至少存在一个能让所有进程完成的顺序。',
    options:['正确','错误'], answer:'0', attrs:[1,3,1,1],
    explanation:'安全状态要求存在至少一条安全序列。不同的完成顺序可能都可行，算法无需证明每种顺序均安全。' },
  { id:'q4', type:'fill', topics:['need','data'], title:'P₁ 的 Max 为 6，Allocation 为 2。它还可能需要多少个该类资源？',
    answer:'4', attrs:[1,3,1,2], explanation:'Need = Max − Allocation，代入得到 6 − 2 = 4。这里计算的是剩余最大需求。' },
  { id:'q5', type:'single', topics:['safety'], title:'下表中系统可用资源为 1，哪个进程顺序是一条安全序列？',
    table:{ headers:['进程','已分配 Allocation','剩余需求 Need'], rows:[['P₀',2,2],['P₁',2,1],['P₂',1,3]] },
    options:['P₀ → P₁ → P₂','P₁ → P₂ → P₀','P₂ → P₁ → P₀','P₀ → P₂ → P₁'], answer:'1', attrs:[2,3,2,2],
    explanation:'Work 初始为 1，只有 P₁ 的 Need 不超过 Work。P₁ 完成后释放 2，Work 为 3，可运行 P₂，再运行 P₀。' },
  { id:'q6', type:'multiple', topics:['data','need'], title:'向 Pᵢ 试分配向量 Request 后，哪些更新是正确的？',
    options:['Available 减去 Request','Allocationᵢ 加上 Request','Needᵢ 加上 Request','Needᵢ 减去 Request'], answer:['0','1','3'], attrs:[2,3,2,3],
    explanation:'试分配会减少可用资源并增加该进程已获分配，同时降低其剩余需求。三项变更应一起应用，也应一起撤销。' },
  { id:'q7', type:'judge', topics:['safety','state'], title:'在安全性模拟中，一个进程完成后，Work 应加上该进程的 Allocation。',
    options:['正确','错误'], answer:'0', attrs:[2,2,1,2],
    explanation:'进程最终会释放已有分配。模拟中补给 Need 后再全部收回，净增加量恰好等于初始 Allocation。' },
  { id:'q8', type:'essay', topics:['state','limits'], title:'为什么不安全状态不一定已经发生死锁？请结合最大需求说明。',
    answer:'不安全表示无法保证所有进程按最大需求完成。实际申请可能低于最大需求，若有进程能先完成并释放资源，系统仍可能继续运行。',
    attrs:[3,2,2,2], explanation:'自评要点 · 是否区分了“无法保证完成”与“已经互相等待”，是否说明进程实际需求可以低于上限。' },
];

function practice(id, topic, title, options, answer, explanation, attrs, course = 'banker') {
  return { id, course, topics:[topic], type:'single', title, options, answer, explanation, attrs };
}

export const bank = [
  practice('p-request','request','某个请求已满足两项数量检查。试分配后找不到安全序列，应如何处理？',
    ['保留试分配，等待其他进程释放资源','撤销试分配，让请求进程等待','只还原 Available'], '1',
    '不安全的试分配必须完整撤销，恢复 Available、Allocation 和 Need，随后等待更多资源。', [2,3,2,2]),
  practice('p-request-deep','request','仓库有 3 个叉车预约名额。甲已获 1 个、还需 2 个，乙已获 1 个、还需 1 个。乙此时再申请 1 个，应如何判断？',
    ['不能批准，试分配使可用名额变为 0','可以批准，乙完成后可释放 2 个名额，甲也能完成','必须先将名额分给甲'], '1',
    '可用资源初始为 1。试分给乙后，乙剩余需求为 0，可先完成并释放 2，正好满足甲的剩余需求。', [3,3,3,3]),
  practice('p-safety','safety','Work = 2。P₀ 的 Need = 3、Allocation = 1，P₁ 的 Need = 2、Allocation = 2。安全性算法应该先选谁？',
    ['P₀','P₁','两者都能先完成'], '1', '只有 P₁ 的 Need ≤ Work。它完成后 Work 变为 4，足以满足 P₀。', [2,3,2,2]),
  practice('p-safety-deep','safety','Work = (1, 0)。甲的 Need = (1, 1)，乙的 Need = (1, 0)，乙的 Allocation = (0, 2)。谁能先完成？',
    ['甲能先完成','乙先完成，随后甲也能完成','两者都不能完成'], '1', '按资源逐分量比较。乙可先完成并释放 2 个第二类资源，此时 Work = (1, 2)，甲也能完成。', [3,3,3,3]),
  practice('p-need','need','Max = (7, 5)，Allocation = (2, 1)。Need 等于多少？',
    ['(5, 4)','(5, 6)','(9, 6)'], '0', '分别用每类资源的最大需求减去已分配量，得到 (5, 4)。', [1,3,2,1]),
  practice('p-data','data','系统共有 10 个同类资源，已分别给三个进程 2、3、1 个。哪个量为 4？',
    ['Available','任一进程的 Need','任一进程的 Max'], '0', 'Available 是系统当前未分配的资源，即 10 − (2 + 3 + 1) = 4。', [1,2,2,1]),
  practice('p-state','state','一次分配后找不到安全序列，能否直接断定进程已经死锁？',
    ['能，找不到安全序列就等于死锁','不能，进程未必会申请到申报的最大需求'], '1', '不安全说明按最大需求不能保证所有进程完成，死锁仍取决于实际请求与等待关系。', [2,3,2,1]),
  practice('p-limits','limits','任务通常无法预先声明最大所需内存。直接用银行家算法控制所有内存分配，会遇到什么问题？',
    ['缺少可靠的 Max，无法计算可信的 Need','只需要把所有 Need 当成 0','不影响算法，因为只比较 Available'], '0', '可靠的最大需求是银行家算法的前提，缺少它就无法基于 Need 证明安全性。', [3,1,3,2]),
  practice('p-ordered','ordered','对 [1, 4, 8, 12, 16] 查找 12，已知中点元素为 8，下一步应搜索哪里？',
    ['只搜索右半区间','只搜索左半区间','继续搜索整个数组'], '0', '数组递增，左半及中点都小于目标，因此可以排除。', [1,3,1,1], 'binary'),
  practice('p-boundary','boundary','闭区间二分中，a[mid] 小于目标时应如何更新？',
    ['令 right = mid − 1','令 left = mid + 1','令 left = mid 并保留中点'], '1',
    '中点及左边均可排除。left = mid + 1 也确保区间缩小，避免死循环。', [2,3,2,2], 'binary'),
  practice('p-ordered-variant','ordered','对递减数组 [20, 15, 10, 5] 查找 20，若中点为 15，应保留哪一侧？',
    ['保留左侧','保留右侧','两侧都不能排除'], '0',
    '递减数组中，比中点更大的值只可能在左侧，有序性仍能支持排除另一半。', [3,3,3,2], 'binary'),
  practice('p-boundary-variant','boundary','闭区间只剩下下标 4，a[4] 大于目标。更新边界后如何判断？',
    ['right = 3，left > right，查找失败','right = 4，应再次检查同一元素'], '0',
    '排除中点后 right = 3，闭区间为空，应结束查找。', [2,2,2,1], 'binary'),
  practice('p-stack-order','lifo','依次将 A、B、C 入栈，首次出栈得到什么？',
    ['A','B','C'], '2', '最后压入的 C 位于栈顶，最先出栈。', [1,3,1,1], 'stack'),
  practice('p-stack-peek','operations','栈顶是 7。执行一次 peek 后，再执行 pop，分别得到什么？',
    ['7 和 7','7 和下一个元素','peek 无法读取'], '0', 'peek 只读取栈顶。pop 读取并移除同一个元素。', [2,3,2,1], 'stack'),
  practice('p-stack-match','matching','扫描到右括号，栈当前为空。应该如何判断？',
    ['存在缺少配对的右括号','先把右括号入栈','跳过右括号继续'], '0', '空栈说明没有尚未匹配的左括号，当前右括号无法配对。', [2,3,2,2], 'stack'),
];

export const lessonExamples = {
  state: ['判断安全状态', '系统只需找到一条能让所有进程依次完成的安全序列。安全性模拟可以假设进程用完最大申报需求，再释放全部已持有资源。', '若暂时找不到安全序列，只能说不能保证所有进程按最大需求完成。实际申请少于上限时，可能仍有进程先完成。'],
  data: ['区分四个资源量', 'Max 是进程申报的最大需求，Allocation 是当前已分配量，Need 是剩余最大需求，Available 是系统目前可直接分配的资源。', '总量为 10，已分给三个进程 2、3、1，则 Available = 4。Need 还必须查看各进程的 Max。'],
  need: ['逐项计算 Need', 'Need = Max − Allocation。对每个进程和每种资源分别做减法。', 'Max = (7, 5)，Allocation = (2, 1)，于是 Need = (5, 4)。对请求也要逐类比较，不能把不同资源的数量加总后判断。'],
  safety: ['逐步更新 Work', '从 Work = Available 开始，每次找一个尚未完成且 Need ≤ Work 的进程，模拟其完成时执行 Work += Allocation。', '表中 Work 初始为 1。先处理 P₁，资源释放后 Work 变为 3，接着可处理 P₂ 和 P₀。这是一条安全序列。'],
  request: ['判断一次请求能否分配', '逐项比较 Request 与 Need、Available。两项均满足后，暂时更新系统状态，再找一条能让所有进程完成的顺序。', '若试分配后找不到安全序列，恢复 Available、Allocation 和 Need 的原值，让请求进程等待。'],
  limits: ['检查适用前提', '银行家算法需要在开始前拿到每个进程可信的最大资源需求，并能跟踪当前分配与剩余资源。', '任务无法预报最大的内存或设备需求时，算法缺少可靠的 Max。把未知需求当作零会让安全判断失真。'],
  ordered: ['折半的依据', '有序数组的中点可以同时排除一侧的所有元素。', '在递增数组中，若中点为 8，目标 12 只能出现在中点右边。'],
  boundary: ['更新左右边界', '闭区间查找时排除已经比较过的中点。', '中点小于目标时更新 left = mid + 1。left > right 时查找结束。'],
  lifo: ['识别栈顶', '栈只在栈顶插入或移除元素。', '依次压入 A、B、C 后，顶部的 C 最先弹出。'],
  operations: ['区分三种操作', 'push 压入新元素，peek 仅读栈顶，pop 读取并移除栈顶。', '栈顶为 7 时先 peek 再 pop，两次都读到 7，只有 pop 改变栈。'],
  matching: ['维护未匹配的左括号', '遇到左括号就入栈，遇到右括号就检查栈顶能否与它配对。', '遇到右括号时栈为空，或扫描结束后栈仍有元素，括号都不匹配。'],
};

export const sampleAnswers = { q1:'1', q2:'0', q3:'0', q4:'4', q5:'0', q6:['0','1','3'], q7:'0', q8:'实际请求可能比申报的最大需求少。' };
export const recommendations = [
  { title:'死锁检测与解除', status:'进行中', position:'第 3 幕', button:'继续学习', reason:'延续本课的死锁避免，学习如何在死锁已经出现时识别环路并恢复系统。', preview:'第 3 幕 · 从等待图判断死锁' },
  { title:'银行家算法的程序实现', status:'新主题', button:'生成课程', reason:'把 Need 更新、试分配与回滚实现为可测试的函数，检查不安全请求前后的资源状态。', preview:'模拟课程大纲 · 构造状态 → 验证安全序列 → 请求与回滚测试' },
  { title:'操作系统的资源分配基础', status:'已有课程', position:'第 1 幕', button:'进入课堂', reason:'复习进程持有、等待和释放资源的基本概念，为理解安全性模拟补足前置知识。', preview:'第 1 幕 · 进程与资源类型' },
];
