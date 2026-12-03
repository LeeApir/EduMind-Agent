(() => {
  const { title, data } = JSON.parse(document.getElementById('widget-data').textContent);
  document.getElementById('widget-title').textContent = title;
  const exercise = document.getElementById('exercise');
  if (data.kind === 'head_insertion') {
    exercise.textContent = `插入顺序 ${data.values.join('、')}`;
  } else {
    document.getElementById('status').textContent = '当前互动课件无法显示。';
  }
})();
