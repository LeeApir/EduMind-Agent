const course = {
  "frames": [
    {
      "frame_id": "f0",
      "line": 22,
      "operation": "初始化空栈",
      "popped": null,
      "top": null,
      "values": []
    },
    {
      "frame_id": "f1",
      "line": 24,
      "operation": "push(3)",
      "popped": null,
      "top": 3,
      "values": [
        3
      ]
    },
    {
      "frame_id": "f2",
      "line": 25,
      "operation": "push(8)",
      "popped": null,
      "top": 8,
      "values": [
        3,
        8
      ]
    },
    {
      "frame_id": "f3",
      "line": 26,
      "operation": "pop()",
      "popped": 8,
      "top": 3,
      "values": [
        3
      ]
    },
    {
      "frame_id": "f4",
      "line": 27,
      "operation": "push(5)",
      "popped": null,
      "top": 5,
      "values": [
        3,
        5
      ]
    }
  ],
  "source": "#include <stdbool.h>\n#include <stddef.h>\n\nenum { CAP = 3 };\ntypedef struct { int data[CAP]; size_t count; } Stack;\n\nstatic bool push(Stack *s, int value) {\n    if (s->count == CAP) return false;\n    s->data[s->count] = value;\n    ++s->count;\n    return true;\n}\n\nstatic bool pop(Stack *s, int *out) {\n    if (s->count == 0) return false;\n    --s->count;\n    *out = s->data[s->count];\n    return true;\n}\n\nint main(void) {\n    Stack s = {{0}, 0};\n    int value;\n    if (!push(&s, 3)) return 1;\n    if (!push(&s, 8)) return 1;\n    if (!pop(&s, &value)) return 1;\n    if (!push(&s, 5)) return 1;\n    return 0;\n}\n",
  "paragraphs": [
    {
      "fact_ids": [
        "order",
        "lifo",
        "boundary"
      ],
      "text": "栈是一种后进先出（LIFO）的结构：最近仍在栈中的入栈元素先出栈。程序用 data[0..count) 保存有效元素，数组按栈底到栈顶排列，非空时栈顶就是 data[count-1]。count 表示有效元素个数，所以只有 count 大于 0 时 data[count-1] 才是栈顶；count 为 0 时没有栈顶。data 中 data[0..count) 之外的字节不属于栈元素，即使里面残留旧值也无效。"
    },
    {
      "fact_ids": [
        "push",
        "pop",
        "boundary"
      ],
      "text": "push 先检查满栈：若 count 等于容量 3 就返回 false，状态不变；否则把新值写到 data[count]，再增加 count，返回 true。因此新元素总是成为新的栈顶。pop 先检查空栈：若 count 为 0 就返回 false，状态不变且不写 *out；否则先减小 count，再把原栈顶 data[count] 通过 *out 写入调用者变量，返回 true。两个函数都返回 bool 表示成功与否，而 *out 只在 pop 成功时携带被移除的值。"
    },
    {
      "fact_ids": [
        "boundary"
      ],
      "text": "本例容量固定为 3，不扩容。满栈 push 或空栈 pop 会返回 false 且状态不变，失败的 pop 不写 *out，并要求有效的 s 与 out 指针。主例只包含初始化与四个成功操作，没有进入失败分支，所以这些拒绝情形由代码说明而非在帧中演示。"
    },
    {
      "fact_ids": [
        "f0",
        "f1",
        "f2",
        "push"
      ],
      "text": "帧 f0 在第 22 行初始化空栈：values 为空，count 为 0，top 为 null。帧 f1 在第 24 行执行 push(3)：3 写入 data[0]，count 变为 1，栈内容从栈底到栈顶为 [3]，栈顶为 3。帧 f2 在第 25 行执行 push(8)：8 写入 data[1]，count 变为 2，栈内容为 [3,8]，栈顶为 8。"
    },
    {
      "fact_ids": [
        "f3",
        "f4",
        "pop",
        "push"
      ],
      "text": "帧 f3 在第 26 行执行 pop()：count 从 2 减为 1，原栈顶 8 通过 *out 写入 value，popped 为 8，栈内容变为 [3]，当前栈顶为 3。这里要区分：被移除的值是 8，而这一帧结束后的当前栈顶是 3。帧 f4 在第 27 行执行 push(5)：5 写入 data[1]，count 变为 2，栈内容为 [3,5]，栈顶为 5。"
    },
    {
      "fact_ids": [
        "lifo",
        "f2",
        "f3",
        "f4"
      ],
      "text": "整个序列体现了后进先出：先入 3 后入 8，第一次出栈取走的是较晚入栈的 8，3 仍留在栈中；随后入栈的 5 又成为新的栈顶。"
    }
  ],
  "questions": {
    "after_push": {
      "explanation": "push(-4)、push(6)、push(2) 后栈为 [-4,6,2]；第一次 pop 移除 2，栈变为 [-4,6]；再 push(9) 把 9 写到 data[2]，count 变为 3，栈内容从栈底到栈顶为 [-4,6,9]。",
      "stem": "参考下面的代码，按栈底到栈顶记录栈内容，第一次 pop 之后再执行 push(9)，此时栈内容是什么（用 JSON 整数数组表示，从栈底到栈顶）？"
    },
    "final_top": {
      "explanation": "三次 pop 依次取走 2、9、6，最后栈中只剩 -4，count 为 1，非空时栈顶为 data[count-1]，即 -4，所以答案是 -4。",
      "stem": "参考下面的代码，按栈底到栈顶记录栈内容，最后一次 pop 之后当前栈顶的值是多少（只填一个整数）？"
    },
    "first_pop": {
      "explanation": "依次 push(-4)、push(6)、push(2) 后栈内容从栈底到栈顶为 [-4,6,2]，栈顶是 2；第一次 pop 减小 count 并把原栈顶 2 写入 value，所以答案是 2。",
      "stem": "参考下面的代码，按栈底到栈顶记录栈内容，第一次 pop 写入 value 的值是多少（只填一个整数）？"
    },
    "pop_order": {
      "explanation": "初始依次入栈 -4、6、2，栈为 [-4,6,2]。第一次 pop 取走 2，栈为 [-4,6]；push(9) 后栈为 [-4,6,9]；第二次 pop 取走 9，栈为 [-4,6]；第三次 pop 取走 6，栈为 [-4]。所以三次写入 value 的值依次为 [2,9,6]。",
      "stem": "参考下面的代码，按栈底到栈顶记录栈内容，三次 pop 各自写入 value 的值按发生顺序是什么（用 JSON 整数数组表示）？"
    }
  },
  "step_notes": [
    {
      "frame_id": "f0",
      "note": "第 22 行初始化空栈：count 为 0，values 为空，没有栈顶，top 为 null。"
    },
    {
      "frame_id": "f1",
      "note": "第 24 行 push(3)：3 写到 data[0]，count 变为 1，栈内容 [3]，栈顶为 3。"
    },
    {
      "frame_id": "f2",
      "note": "第 25 行 push(8)：8 写到 data[1]，count 变为 2，栈内容 [3,8]，栈顶为 8。"
    },
    {
      "frame_id": "f3",
      "note": "第 26 行 pop()：count 从 2 减为 1，原栈顶 8 写入 value，popped 为 8，栈内容 [3]，当前栈顶为 3。"
    },
    {
      "frame_id": "f4",
      "note": "第 27 行 push(5)：5 写到 data[1]，count 变为 2，栈内容 [3,5]，栈顶为 5。"
    }
  ],
  "summary": "栈用 data[0..count) 按栈底到栈顶保存有效元素，非空时栈顶为 data[count-1]。push 先查满栈再写入并增加 count；pop 先查空栈再减小 count 并把原栈顶经 *out 返回。本例容量固定为 3，主例只展示成功操作；序列 push(3)、push(8)、pop()、push(5) 得到出栈值 8，最终栈内容 [3,5]、栈顶 5，清楚体现后进先出。",
  "transfer": {
    "questions": {
      "after_push": {
        "input_type": "json_integer_array",
        "private_answer": [
          -4,
          6,
          9
        ],
        "target": "push(9) 后栈内容（从栈底到栈顶）"
      },
      "final_top": {
        "input_type": "integer",
        "private_answer": -4,
        "target": "最后一次 pop 后当前栈顶的值"
      },
      "first_pop": {
        "input_type": "integer",
        "private_answer": 2,
        "target": "第一次 pop 写入 value 的值"
      },
      "pop_order": {
        "input_type": "json_integer_array",
        "private_answer": [
          2,
          9,
          6
        ],
        "target": "三次 pop 各自写入 value 的值（按发生顺序）"
      }
    },
    "source": "#include <stdbool.h>\n#include <stddef.h>\n\nenum { CAP = 3 };\ntypedef struct { int data[CAP]; size_t count; } Stack;\n\nstatic bool push(Stack *s, int value) {\n    if (s->count == CAP) return false;\n    s->data[s->count] = value;\n    ++s->count;\n    return true;\n}\n\nstatic bool pop(Stack *s, int *out) {\n    if (s->count == 0) return false;\n    --s->count;\n    *out = s->data[s->count];\n    return true;\n}\n\nint main(void) {\n    Stack s = {{0}, 0};\n    int value;\n    if (!push(&s, -4)) return 1;\n    if (!push(&s, 6)) return 1;\n    if (!push(&s, 2)) return 1;\n    if (!pop(&s, &value)) return 1;\n    if (!push(&s, 9)) return 1;\n    if (!pop(&s, &value)) return 1;\n    if (!pop(&s, &value)) return 1;\n    return 0;\n}\n"
  }
};
