<script setup lang="ts">
defineProps<{ questions: { question: string }[] }>();
</script>
<template>
  <section
    class="surface"
    aria-label="随堂练习"
  >
    <h2>随堂练习</h2>
    <p v-if="questions.length">
      示范课可浏览题目。作答提交与评分在个人课程中进行。
    </p>
    <p v-else>
      这门示范课暂无可浏览的题目。
    </p>
    <ol>
      <li
        v-for="(item, index) in questions"
        :key="index"
        class="scene-prose"
      >
        {{ item.question }}
      </li>
    </ol>
  </section>
</template>
<style scoped>
li { margin-block:16px; }
</style>
