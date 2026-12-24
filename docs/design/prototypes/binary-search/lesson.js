// Narration follows the six recorded program frames, grouped by comparison round.
const binarySearchLesson = {
  goal: '用升序关系解释每次为什么能排除一段区间。',
  scenes: [
    {
      id: 'shrink-right',
      title: '第 1 轮 · 排除右段',
      caseTitle: '2.1 为什么可以排除下标 2–4？',
      codeRange: [4, 14],
      defaultFrame: 2,
      cues: [
        { frame: 0, say: '我们在升序数组里找 5。从下标 0 到 4 都有可能，先把两端都留在候选区间里。', ms: 4200 },
        { frame: 1, say: '第 1 轮先比中间的 8。数组是升序的，8 已经比 5 大，后面的 12 和 16 只会更大。', ms: 5200 },
        { frame: 2, say: '下标 2–4 都可以排除。right 移到 mid 的前一格，也就是 1。本轮用于比较的 mid 仍是 2。', ms: 5700, code: true },
      ],
    },
    {
      id: 'shrink-left',
      title: '第 2 轮 · 排除左端',
      caseTitle: '2.2 为什么可以排除下标 0？',
      codeRange: [5, 14],
      defaultFrame: 4,
      cues: [
        { frame: 3, say: '进入下一轮，在 [0,1] 里重算中点。整数除法向下取整，所以 mid 是 0。这次比到的是 2，比目标 5 小。', ms: 4900 },
        { frame: 4, say: '升序数组里，中点及其左边的值都不会比中点大。这一轮左边已经到头，只需排除下标 0。left 移到 1，mid 仍是 0。', ms: 5700, code: true },
      ],
    },
    {
      id: 'found',
      title: '第 3 轮 · 找到目标',
      caseTitle: '2.3 为什么返回 1？',
      codeRange: [5, 8],
      defaultFrame: 5,
      cues: [
        { frame: 5, say: '区间 [1,1] 只剩下标 1。第 3 轮算出 mid = 1，那里正好是 5，于是程序返回它的下标 1。', code: true },
      ],
    },
  ],
};
