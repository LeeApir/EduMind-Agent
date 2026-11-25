// Shared by the static classroom prototypes. Each scene supplies ordered cues and optional durations.
function createClassroomPlayer(scenes, initialScene, initialCue, onTick) {
  let sceneIndex = initialScene;
  let cueIndex = initialCue;
  let timer = null;
  let deadline = 0;
  let remaining = null;
  let started = false;
  let motion = false;

  const scene = () => scenes[sceneIndex];
  const cue = () => scene().cues[cueIndex];
  const atSceneEnd = () => cueIndex === scene().cues.length - 1;
  const hasNextScene = () => sceneIndex + 1 < scenes.length;

  function pause() {
    if (timer === null) return;
    remaining = Math.max(0, deadline - performance.now());
    clearTimeout(timer);
    timer = null;
  }

  function selectScene(index) {
    pause();
    sceneIndex = index;
    cueIndex = 0;
    remaining = null;
  }

  function advance() {
    if (!atSceneEnd()) {
      cueIndex++;
      motion = true;
    } else if (hasNextScene()) {
      selectScene(sceneIndex + 1);
    }
  }

  function schedule() {
    const duration = remaining ?? cue().ms;
    if (duration === undefined) return;
    deadline = performance.now() + duration;
    timer = setTimeout(() => {
      timer = null;
      remaining = null;
      if (!atSceneEnd() || hasNextScene()) {
        advance();
        schedule();
      }
      onTick();
    }, duration);
  }

  return {
    get sceneIndex() { return sceneIndex; },
    get cueIndex() { return cueIndex; },
    get playing() { return timer !== null; },
    get started() { return started; },
    scene, cue, atSceneEnd, hasNextScene, pause, selectScene,
    takeMotion() {
      const shouldAnimate = motion;
      motion = false;
      return shouldAnimate;
    },
    toggle() {
      if (this.playing) {
        pause();
      } else {
        started = true;
        schedule();
      }
    },
    step(direction) {
      pause();
      remaining = null;
      if (direction > 0) advance();
      else if (cueIndex > 0) cueIndex--;
    },
  };
}

const button = (action, label, attrs = '') => `<button type="button" data-action="${action}" ${attrs}>${label}</button>`;
const active = selected => selected ? 'class="selected" aria-current="true"' : '';
const disabled = condition => condition ? 'disabled' : '';
const icons = {
  play: '<path d="m6 4 12 8-12 8z"/>',
  pause: '<path d="M8 5v14m8-14v14"/>',
  back: '<path d="m15 5-7 7 7 7"/>',
  next: '<path d="m9 5 7 7-7 7"/>',
  arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  layers: '<path d="m12 3 9 5-9 5-9-5zm9 10-9 5-9-5m18 5-9 5-9-5"/>',
};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${icons[name]}</svg>`;

function renderClassroomControls(player, { finishLabel, showCode } = {}) {
  const nextScene = player.atSceneEnd() && player.hasNextScene();
  const finished = player.atSceneEnd() && !nextScene && player.cue().ms === undefined;
  const playing = player.playing;
  const textNext = finishLabel || (nextScene ? '下一幕' : '');
  const playLabel = finished ? '讲解已结束' : playing ? '暂停' : player.started ? '继续讲解' : '开始讲解';
  const labelled = label => `aria-label="${label}" title="${label}"`;
  return `<div class="player" role="group" aria-label="课堂播放控制">
    <div class="player-steps">
      ${button('prev-cue', icon('back'), `class="player-icon previous" ${labelled('上一步')} ${disabled(player.cueIndex === 0)}`)}
      ${button('play', icon(playing ? 'pause' : 'play'), `class="player-icon play-toggle" ${labelled(playLabel)} ${disabled(finished)}`)}
      ${button('next-cue', textNext ? textNext + icon('arrow') : icon('next'),
        `class="${textNext ? 'player-next' : 'player-icon'}" ${labelled(textNext || '下一步')}
          ${disabled(player.atSceneEnd() && !textNext)}`)}
    </div>
    ${showCode ? button('class-code', '查看这一步的代码 <span aria-hidden="true">↗</span>', 'class="plain"') : ''}
  </div>`;
}
