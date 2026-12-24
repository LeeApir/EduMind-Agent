// T131 v2 teaching content and program-owned frames. See the prototype README for provenance.
const course = {
  "source": "#include <stdio.h>\n\nstatic int binary_search(const int values[], int length, int target) {\n    int left = 0, right = length - 1;\n    while (left <= right) {\n        int mid = left + (right - left) / 2;\n        if (values[mid] == target) {\n            return mid;\n        }\n        if (values[mid] < target) {\n            left = mid + 1;\n        } else {\n            right = mid - 1;\n        }\n    }\n    return -1;\n}\n\nint main(void) {\n    const int values[] = {2, 5, 8, 12, 16};\n    printf(\"%d\\n\", binary_search(values, 5, 5));\n    return 0;\n}\n",
  "values": [
    2,
    5,
    8,
    12,
    16
  ],
  "target": 5,
  "frames": [
    {
      "frame_id": "f0",
      "phase": "initial",
      "line": 4,
      "left": 0,
      "right": 4,
      "mid": null,
      "target": 5,
      "comparison": null,
      "iteration": null,
      "comparison_frame_id": null,
      "recomputed_mid": false,
      "updated_endpoint": null,
      "returned": null
    },
    {
      "frame_id": "f1",
      "phase": "compare",
      "line": 10,
      "left": 0,
      "right": 4,
      "mid": 2,
      "target": 5,
      "comparison": "greater",
      "iteration": 1,
      "comparison_frame_id": "f1",
      "recomputed_mid": true,
      "updated_endpoint": null,
      "returned": null
    },
    {
      "frame_id": "f2",
      "phase": "narrowed",
      "line": 13,
      "left": 0,
      "right": 1,
      "mid": 2,
      "target": 5,
      "comparison": "greater",
      "iteration": 1,
      "comparison_frame_id": "f1",
      "recomputed_mid": false,
      "updated_endpoint": "right",
      "returned": null
    },
    {
      "frame_id": "f3",
      "phase": "compare",
      "line": 10,
      "left": 0,
      "right": 1,
      "mid": 0,
      "target": 5,
      "comparison": "less",
      "iteration": 2,
      "comparison_frame_id": "f3",
      "recomputed_mid": true,
      "updated_endpoint": null,
      "returned": null
    },
    {
      "frame_id": "f4",
      "phase": "narrowed",
      "line": 11,
      "left": 1,
      "right": 1,
      "mid": 0,
      "target": 5,
      "comparison": "less",
      "iteration": 2,
      "comparison_frame_id": "f3",
      "recomputed_mid": false,
      "updated_endpoint": "left",
      "returned": null
    },
    {
      "frame_id": "f5",
      "phase": "found",
      "line": 8,
      "left": 1,
      "right": 1,
      "mid": 1,
      "target": 5,
      "comparison": "equal",
      "iteration": 3,
      "comparison_frame_id": "f5",
      "recomputed_mid": true,
      "updated_endpoint": null,
      "returned": 1
    }
  ],
  "result": 1,
  "paragraphs": [
    {
      "fact_ids": [
        "bounds",
        "mid",
        "order"
      ],
      "text": "二分查找在升序数组中工作。程序开始时把 left 设为 0，把 right 设为 length-1，因此 [left,right] 是包含两端的闭区间，下标从 0 开始。只有 left<=right 时才计算并访问中点，中点用 mid = left + (right - left) / 2 得到，整数除法向下取整。"
    },
    {
      "fact_ids": [
        "smaller",
        "larger",
        "order"
      ],
      "text": "每一轮都比较 values[mid] 与 target。若 values[mid] 小于 target，说明 mid 及其左边的值都太小，于是 left = mid + 1；若 values[mid] 大于 target，说明 mid 及其右边的值都太大，于是 right = mid - 1。因为数组升序，被排除的一半和 mid 本身都不可能等于 target，所以可以安全丢弃。"
    },
    {
      "fact_ids": [
        "f0",
        "f1",
        "f2",
        "larger"
      ],
      "text": "主例在数组 [2,5,8,12,16] 中查找 5。初始帧 f0 的区间是 [0,4]。第 1 轮在比较帧 f1 得到 mid=2，values[2]=8 大于 5，于是更新帧 f2 把 right 改为 1，区间变为 [0,1]。"
    },
    {
      "fact_ids": [
        "f3",
        "f4",
        "f5",
        "smaller",
        "termination"
      ],
      "text": "第 2 轮在比较帧 f3 得到 mid=0，values[0]=2 小于 5，于是更新帧 f4 把 left 改为 1，区间变为 [1,1]。第 3 轮在帧 f5 得到 mid=1，values[1]=5 等于 target，程序立即返回该 mid，即 1。"
    },
    {
      "fact_ids": [
        "termination",
        "duplicates"
      ],
      "text": "如果相等，程序立刻返回本轮 mid；如果 left>right，区间为空，循环结束并返回 -1。这里的 -1 只是返回值信号，不是数组下标。当数组含重复值时，代码返回某个匹配下标，不保证是第一个或最后一个匹配位置。"
    }
  ],
  "summary": "二分查找在闭区间 [left,right] 内反复取中点比较：小于目标就 left=mid+1，大于目标就 right=mid-1，相等立即返回 mid，区间为空则返回 -1。",
  "step_notes": [
    {
      "frame_id": "f0",
      "note": "循环开始前，初始化闭区间 [0,4]，还未计算 mid。"
    },
    {
      "frame_id": "f1",
      "note": "第 1 轮，在闭区间 [0,4] 计算 mid=2，values[2]=8 大于目标 5。"
    },
    {
      "frame_id": "f2",
      "note": "第 1 轮，沿用同轮刚完成的比较：values[2]=8 大于目标 5。更新 right=mid - 1=1，闭区间变为 [0,1]。此帧保留 mid=2，尚未重新计算。"
    },
    {
      "frame_id": "f3",
      "note": "第 2 轮，在闭区间 [0,1] 计算 mid=0，values[0]=2 小于目标 5。"
    },
    {
      "frame_id": "f4",
      "note": "第 2 轮，沿用同轮刚完成的比较：values[0]=2 小于目标 5。更新 left=mid + 1=1，闭区间变为 [1,1]。此帧保留 mid=0，尚未重新计算。"
    },
    {
      "frame_id": "f5",
      "note": "第 3 轮，计算 mid=1。values[1]=5 等于目标 5，直接返回下标 1。"
    }
  ],
  "practice": {
    "source": "#include <stdio.h>\n\nstatic int binary_search(const int values[], int length, int target) {\n    int left = 0, right = length - 1;\n    while (left <= right) {\n        int mid = left + (right - left) / 2;\n        if (values[mid] == target) {\n            return mid;\n        }\n        if (values[mid] < target) {\n            left = mid + 1;\n        } else {\n            right = mid - 1;\n        }\n    }\n    return -1;\n}\n\nint main(void) {\n    const int values[] = {1, 4, 7, 10, 13, 16, 19, 22};\n    const int hit = binary_search(values, 8, 19);\n    const int miss = binary_search(values, 8, 9);\n    printf(\"%d %d\\n\", hit, miss);\n    return 0;\n}\n",
    "questions": [
      {
        "title": "收缩左边界",
        "explanation": "初始 left=0、right=7，mid=0+(7-0)/2=3，values[3]=10 小于 19，因此 left=mid+1=4，right 保持 7，区间为 [4,7]。",
        "stem": "参考下面的代码，在数组 [1,4,7,10,13,16,19,22] 中查找 19，请给出第一次更新 left 之后的闭区间端点，用两元素 JSON 整数数组 [left,right] 表示。",
        "answer": [
          4,
          7
        ],
        "review": "shrink-left",
        "review_label": "回看如何更新 left"
      },
      {
        "title": "收缩右边界",
        "explanation": "初始 left=0、right=7，mid=3，values[3]=10 大于 9，因此 right=mid-1=2，left 保持 0，区间为 [0,2]。",
        "stem": "参考下面的代码，在数组 [1,4,7,10,13,16,19,22] 中查找 9，请给出第一次更新 right 之后的闭区间端点，用两元素 JSON 整数数组 [left,right] 表示。",
        "answer": [
          0,
          2
        ],
        "review": "shrink-right",
        "review_label": "回看如何更新 right"
      },
      {
        "title": "找到时的返回值",
        "explanation": "mid=3 时 values[3]=10 小于 19，left 变为 4；此时 left=4、right=7，mid=5，values[5]=16 小于 19，left 变为 6；此时 left=6、right=7，mid=6，values[6]=19 等于目标，立即返回 6。",
        "stem": "参考下面的代码，在数组 [1,4,7,10,13,16,19,22] 中查找 19，请给出函数的返回值（零基下标），用一个整数表示。",
        "answer": 6,
        "review": "found",
        "review_label": "回看命中与返回"
      },
      {
        "title": "找不到时的返回值",
        "explanation": "查找 9 时区间不断收缩，最终 left>right，区间为空，循环结束并返回 -1，表示没有找到，-1 不是数组下标。",
        "stem": "参考下面的代码，在数组 [1,4,7,10,13,16,19,22] 中查找 9，请给出函数的返回值，用一个整数表示。",
        "answer": -1,
        "review": "missing",
        "review_label": "回看区间为空时的返回值"
      }
    ]
  }
};
