// Each cue pairs one line of teaching with the material state it points to.
const stackLesson = {
  goal: '看懂栈顶如何随入栈、出栈而变化。',
  scenes: [
    {
      id: 'plates',
      title: '从一摞盘子认识栈',
      material: 'plates',
      cues: [
        { say: '桌上已经有一只盘子。再放一只，只能叠在它上面。', plates: 1, focus: 'base', ms: 4200 },
        { say: '第二只盖住第一只。拿盘子时，手最先碰到刚放上去的这只。', plates: 2, focus: 'top', motion: 'place', ms: 4400 },
        { say: '上面的盘子拿走后，下面那只才露出来。这就是「后进先出」。', plates: 1, focus: 'removed', motion: 'lift', tag: '后进先出', ms: 5000 },
      ],
    },
    {
      id: 'operations',
      title: '认识栈顶、入栈、出栈',
      material: 'plates',
      cues: [
        { say: '现在露在最上面、可以直接拿到的那只盘子，就是栈顶。', plates: 1, focus: 'top', tag: '栈顶', ms: 4400 },
        { say: '把新盘子放到栈顶叫入栈。新放上去的盘子成了栈顶。', plates: 2, focus: 'top', motion: 'place', tag: 'push · 入栈', ms: 4600 },
        { say: '从同一端取走最上面的盘子叫出栈。下面的盘子随即成为栈顶。', plates: 1, focus: 'removed', motion: 'lift', tag: 'pop · 出栈', ms: 4800 },
      ],
    },
    {
      id: 'pop',
      title: '从栈顶取出 8',
      material: 'stack',
      topic: 'pop',
      cues: [
        { say: '换成数字来看。先放 3，再把 8 放在它上面，所以此刻栈顶是 8。', frame: 2, focus: 'top', tag: 'pop() 前', ms: 4500 },
        { say: '执行 pop()，把最上面的 8 取走。下方的 3 留在原位，成为新栈顶。', frame: 3, focus: 'removed', motion: 'lift', ms: 4800 },
        { say: '取出的 8 已经交给 value。现在栈里只剩 3，count 从 2 变成了 1。', frame: 3, focus: 'removed', code: true, ms: 6500 },
      ],
    },
    {
      id: 'push',
      title: '把 5 放入栈顶',
      material: 'stack',
      topic: 'push',
      cues: [
        { say: '出栈后只剩 3。接下来把 5 放到 3 的上面。', frame: 3, focus: 'top', tag: 'push(5) 前', ms: 3900 },
        { say: '执行 push(5)，5 成为新的栈顶，原来的 3 仍在栈底。', frame: 4, focus: 'top', motion: 'place', ms: 4200 },
        { say: '从栈底向上读，结果是 [3, 5]。现在可以换一组数练一练。', frame: 4, focus: 'top', code: true, practice: true },
      ],
    },
  ],
};

const explanationTopics = [
  { id: 'top', title: '怎么知道哪个值是栈顶？' },
  { id: 'limits', title: '空栈和满栈时，会发生什么？' },
  { id: 'pop', title: '2.2 出栈后，3 成为新栈顶', operation: 'pop()', line: 26, frame: 3, range: [14, 19], highlights: [16, 17] },
  { id: 'push', title: '2.3 把 5 放入栈顶', operation: 'push(5)', line: 27, frame: 4, range: [7, 12], highlights: [9, 10] },
];
