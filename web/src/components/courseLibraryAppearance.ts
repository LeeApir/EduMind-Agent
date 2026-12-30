export const folderColors = {
  '蓝色': '#68acf9',
  '紫色': '#a080f7',
  '薄荷绿': '#45c5a6',
  '橙色': '#f79e50',
  '玫红': '#f273a4',
  '湖蓝': '#33bcd5',
  '金黄': '#edb633',
  '岩灰': '#8695af',
};

export const folderIcons: Record<string, { label: string; path: string }> = {
  tree: { label: '知识结构', path: 'M9 2h6v5H9zM12 7v5m-7 4v-4h14v4M2 16h6v6H2zm14 0h6v6h-6z' },
  cap: { label: '学业', path: 'm1 9 11-6 11 6-11 6Zm4 2v6q7 6 14 0v-6m3-1v7' },
  folder: { label: '文件夹', path: 'M2 7q0-3 3-3h4l3 3h7q3 0 3 3v8q0 2-2 2H4q-2 0-2-2Z' },
  book: { label: '阅读', path: 'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14' },
  code: { label: '编程', path: 'm7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16' },
  formula: { label: '数学', path: 'M19 7V4H5l8 8-8 8h14v-3' },
  globe: { label: '语言', path: 'M22 12A10 10 0 1 1 2 12a10 10 0 0 1 20 0ZM2 12h20M12 2q-9 10 0 20 9-10 0-20Z' },
  music: { label: '音乐', path: 'M9 18V5l12-3v13M9 9l12-3M9 18a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0Zm12-3a3.5 3 0 1 1-7 0 3.5 3 0 1 1 7 0Z' },
  flask: { label: '实验', path: 'M8 3h8m-6 0v7l-6 9q-1 2 2 2h12q3 0 2-2l-6-9V3M7 15h10' },
  star: { label: '收藏', path: 'M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1Z' },
  target: { label: '目标', path: 'M22 12a10 10 0 1 1-10-10M17 12a5 5 0 1 1-5-5m0 5 6-6m0 0V3l3-2v3h3l-3 2Z' },
  bulb: { label: '灵感', path: 'M9 18c0-4-4-4-4-9a7 7 0 1 1 14 0c0 5-4 5-4 9zm1 3h4' },
};
