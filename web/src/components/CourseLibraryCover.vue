<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import { coverPath, readCover, readLibraryCourse, type LibraryCourse, type PersonalCourse } from '../api/courseLibrary';
import { FreeCourseError } from '../api/freeCourses';
import EduMindMark from './EduMindMark.vue';

const props = defineProps<{ item: LibraryCourse; owner: string }>();
const emit = defineEmits<{ updated: [item: PersonalCourse]; invalidated: [] }>();
const frame = ref<HTMLElement>();
const visible = ref(false);
const image = ref('');
const loaded = ref(false);
const path = computed(() => coverPath(props.item));
let observer: IntersectionObserver | undefined;

onMounted(() => {
  if (typeof IntersectionObserver === 'undefined') {
    visible.value = true;
    return;
  }
  observer = new IntersectionObserver(entries => {
    visible.value = entries[entries.length - 1]?.isIntersecting ?? false;
  });
  if (frame.value) observer.observe(frame.value);
});
onBeforeUnmount(() => observer?.disconnect());

function decoded(event: Event) {
  if ((event.target as HTMLImageElement).src !== image.value) return;
  if (event.type === 'load') loaded.value = true;
  else discard();
}

function discard() {
  loaded.value = false;
  if (image.value) URL.revokeObjectURL(image.value);
  image.value = '';
}

watch([visible, () => props.owner, () => props.item.course_version, path], async ([shown, owner, , url], _, cleanup) => {
  if (!shown || !owner || !url) return;
  const request = new AbortController();
  cleanup(() => {
    request.abort();
    discard();
  });
  const blob = await readCover(url, request.signal).catch(() => undefined);
  if (blob && !request.signal.aborted) image.value = URL.createObjectURL(blob);
}, { flush: 'sync' });

// Only refresh visible jobs. A new card restarts the timer without reloading an unchanged cover.
watch([visible, () => props.owner, () => props.item], ([shown, owner, item], _, cleanup) => {
  if (!shown || !owner || !('course_id' in item) || !['running', 'queued'].includes(item.classroom.state)) return;
  const request = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  async function refresh(id: string) {
    try {
      const current = await readLibraryCourse(id, request.signal);
      if (!request.signal.aborted) emit('updated', current);
    } catch (failure) {
      if (request.signal.aborted) return;
      if (failure instanceof FreeCourseError && [401, 403, 404].includes(failure.status)) emit('invalidated');
      else timer = setTimeout(refresh, 10000, id);
    }
  }
  timer = setTimeout(refresh, 5000, item.course_id);
  cleanup(() => {
    clearTimeout(timer);
    request.abort();
  });
});
</script>

<template>
  <span
    ref="frame"
    class="cover"
    aria-hidden="true"
  >
    <template v-if="!loaded">
      <b><EduMindMark />EduMind</b>
      <svg
        class="spark"
        viewBox="0 0 60 60"
      ><path
        fill="#7499f5"
        d="M30 0Q34 26 60 30Q34 34 30 60Q26 34 0 30Q26 26 30 0Z"
      /></svg>
      <span>{{ item.display_title }}</span>
      <svg viewBox="0 0 640 160">
        <path
          fill="#c2d6ff"
          d="M0 104Q170 46 357 104Q463 33 640 9V160H0Z"
        />
        <path
          fill="#a7c3ff"
          d="M0 79Q171 45 357 127Q466 59 640 45V160H0Z"
        />
        <path
          fill="#83a9ff"
          d="M0 110Q150 78 357 141Q472 82 640 83V160H0Z"
        />
        <path
          fill="none"
          stroke="white"
          stroke-width="2"
          d="M0 89Q190 62 357 134Q471 71 640 61"
        />
      </svg>
    </template>
    <img
      v-if="image"
      v-show="loaded"
      :key="image"
      :src="image"
      alt=""
      draggable="false"
      @load="decoded"
      @error="decoded"
    >
  </span>
</template>

<style scoped>
.cover { display:block; position:relative; container-type:inline-size; aspect-ratio:16/9; border-radius:14px; overflow:hidden; transition:transform .2s; background:linear-gradient(115deg,#eff5ff,#e2ebff 65%,#dce5ff); }
.cover b { position:absolute; left:6%; top:9%; display:flex; align-items:center; gap:2cqw; font-size:4.2cqw; color:#3c579f; }
.cover b svg { width:6cqw; }
.cover span { position:absolute; left:6%; right:6%; top:44%; transform:translateY(-50%); color:#213c80; font-size:7.5cqw; line-height:1.2; font-weight:700; overflow-wrap:anywhere; display:-webkit-box; -webkit-box-orient:vertical; -webkit-line-clamp:2; overflow:hidden; }
.cover > svg { position:absolute; bottom:0; left:0; width:100%; }
.cover > .spark { width:9%; inset:13% 7% auto auto; }
.cover img { display:block; width:100%; height:100%; object-fit:cover; }
@media(max-width:760px) { .cover { border-radius:10px; } }
</style>
