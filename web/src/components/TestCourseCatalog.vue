<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref } from 'vue';
import { listDemoCourses, testCourseReview, type DemoCourse } from '../api/demoCourses';
import { illustrationFor, illustrationOrder, normalizeCourseSearch } from '../lessons/courseCards';
import CourseCardIllustration from './CourseCardIllustration.vue';
import WorkspaceState from './WorkspaceState.vue';

const emit = defineEmits<{ classroom: [id: string]; back: [] }>();
const courses = ref<DemoCourse[]>([]);
const loading = ref(true);
const failed = ref(false);
const controller = new AbortController();
const keyword = ref('');
const visible = computed(() => {
  const term = normalizeCourseSearch(keyword.value);
  return courses.value
    .map(course => ({ ...course, illustration: illustrationFor(course.course_id, course.version) }))
    .filter(course => normalizeCourseSearch(course.title).includes(term)
      || course.illustration?.keywords.some(alias => term.includes(alias)))
    .sort((a, b) => illustrationOrder(a.illustration) - illustrationOrder(b.illustration));
});

async function load() {
  loading.value = true;
  failed.value = false;
  try {
    courses.value = await listDemoCourses(controller.signal) ?? [];
  } catch {
    if (!controller.signal.aborted) failed.value = true;
  } finally {
    loading.value = false;
  }
}
onMounted(load);
onBeforeUnmount(() => controller.abort());
</script>

<template>
  <main class="page-view">
    <button
      type="button"
      class="secondary"
      @click="emit('back')"
    >
      返回学习首页
    </button>
    <h1>测试课程目录</h1>
    <WorkspaceState
      v-if="loading"
      kind="loading"
      detail="正在读取测试课程。"
    />
    <WorkspaceState
      v-else-if="failed"
      kind="error"
      detail="暂时无法读取测试课程。"
      retry
      @retry="load"
    />
    <WorkspaceState
      v-else-if="!courses.length"
      kind="empty"
      detail="暂无可播放的测试课程。"
    />
    <template v-else>
      <input
        v-model="keyword"
        class="test-course-search"
        type="search"
        aria-label="测试课程关键词"
        placeholder="按课程名称搜索"
      >
      <p
        v-if="!visible.length"
        role="status"
      >
        没有符合关键词的测试课程。
      </p>
      <ul
        v-else
        class="test-course-list"
        aria-label="测试课程"
      >
        <li
          v-for="course in visible"
          :key="course.course_id"
        >
          <article
            class="surface test-course-card"
            :data-course-key="course.topic"
          >
            <CourseCardIllustration
              v-if="course.illustration"
              :kind="course.illustration.kind"
            />
            <div class="test-course-details">
              <div>
                <h2>{{ course.title }}</h2>
                <p v-if="course.review">
                  {{ testCourseReview(course.review) }}
                </p>
              </div>
              <button
                class="secondary"
                type="button"
                @click="emit('classroom', course.course_id)"
              >
                进入课堂
              </button>
            </div>
          </article>
        </li>
      </ul>
    </template>
  </main>
</template>

<style scoped>
.test-course-list {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 1rem;
  list-style: none;
  padding: 0;
}
.test-course-search { width: min(100%, 22rem); }
.test-course-card {
  padding: 10px;
}
.test-course-details {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
  padding: .6rem;
  min-height: 3rem;
}
.test-course-card h2 { margin: 0; font-size: 1rem; }
.test-course-card p { margin: .3rem 0 0; color: var(--muted); }
.test-course-card button { flex: none; }
@media (max-width: 720px) {
  .test-course-list { grid-template-columns: minmax(0, 1fr); }
}
</style>
