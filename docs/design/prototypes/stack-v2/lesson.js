// Each cue pairs one line of teaching with the material state it points to.
const lesson = {
  goal: '用栈顶预测下一次入栈、出栈的结果。',
  scenes: [
    {
      id: 'plates',
      title: '从一摞盘子认识栈',
      material: 'plates',
      cues: [
        { say: '刚放上去的盘子，为什么最先被拿走？先把第一只放上桌。', plates: 1, focus: 'base', motion: 'place', ms: 4200 },
        { say: '第二只盖在第一只上面。现在伸手拿，最先够到的是哪一只？', plates: 2, focus: 'top', motion: 'place', ms: 4400 },
        { say: '先拿走上面那只，下面那只才露出来。我们把这个顺序叫作「后进先出」。', plates: 1, focus: 'removed', motion: 'lift', tag: '后进先出', ms: 5000 },
      ],
    },
    {
      id: 'operations',
      title: '认识栈顶、入栈、出栈',
      material: 'plates',
      cues: [
        { say: '把盘子摞起来时，手只从上方接近。现在能直接拿到的那一只，就是栈顶。', plates: 1, focus: 'top', tag: '栈顶', ms: 4800 },
        { say: '新盘子盖上来，栈顶跟着换了一只。这个把新元素放到栈顶的动作叫入栈。', plates: 2, focus: 'top', motion: 'place', tag: 'push · 入栈', ms: 5000 },
        { say: '取的时候，手仍然从同一端伸过去。上面那只离开，下面那只就重新成了栈顶。', plates: 1, focus: 'removed', motion: 'lift', tag: 'pop · 出栈', ms: 5000 },
      ],
    },
    {
      id: 'predict-pop',
      title: '预测一次出栈',
      material: 'stack',
      topic: 'pop',
      cues: [
        { say: '现在用数字代替盘子。3 最先放进去，先占住最底下的位置。', frame: 1, focus: 'top', motion: 'place', ms: 4000 },
        { say: '8 叠在 3 上面。先记住现在的栈顶，下一步会从这里取。', frame: 2, focus: 'top', motion: 'place', ms: 3900 },
        { say: '先停在出栈之前。想一想，伸手取走的是谁？取完后，留在最上面的又是谁？', frame: 2, focus: 'top', check: [
          { label: '取出的值', answer: '8' },
          { label: '取出后的栈顶', answer: '3' },
        ] },
        { say: '8 是取之前站在顶端的值，取走它以后 3 才露出来。两个答案看的是同一个位置在两个时刻的值。', frame: 3, focus: 'removed', motion: 'lift', reveal: true, ms: 5700 },
      ],
    },
    {
      id: 'predict-push',
      title: '看懂，再举一反三',
      material: 'stack',
      topic: 'push',
      cues: [
        { say: '现在只剩下 3。5 放进去后，从栈底到栈顶会是什么？先把顺序写下来。', frame: 3, focus: 'top', check: [
          { label: '从底到顶（JSON 整数数组）', answer: '[3,5]' },
        ] },
        { say: '3 留在底下，5 占据它上方的位置。沿着从底到顶的方向读，就得到你刚预测的顺序。', frame: 4, focus: 'top', motion: 'place', reveal: true, practice: true },
      ],
    },
  ],
};

const explanationTopics = [
  { id: 'top', title: '怎么知道哪个值是栈顶？', frame: 2, blocks: [0, 3] },
  { id: 'pop', title: '为什么出栈后，数组里还留着 8？', frame: 3, blocks: [4, 5] },
  { id: 'push', title: '5 入栈时写到哪个槽位？', frame: 4, blocks: [1] },
  { id: 'limits', title: '空栈和满栈时，会发生什么？', frame: 0, blocks: [2, 6] },
];
