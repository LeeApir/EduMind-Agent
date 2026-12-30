<script setup lang="ts">
const paths = {
  back: 'M20 12H4m7-7-7 7 7 7',
  search: 'M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM16 16l5 5',
  menu: 'M3 6h18M3 12h18M3 18h18',
  sliders: 'M3 7h3M12 7h9M3 17h10m6 0h2M12 7a3 3 0 1 1-6 0 3 3 0 1 1 6 0ZM19 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0Z',
  stats: 'M3 20h18M5 15v-4m7 4V4m7 11V8',
  key: 'M21 8A5.5 5.5 0 1 1 10 8a5.5 5.5 0 1 1 11 0ZM11 12 3 20v1h4v-3h3v-3h2l1.8-1.8M16.5 7.5l.5-.5',
  brain: 'M12 6a3.5 3.5 0 0 0-7 0q-4 2-2 6-2 4 2 6a3.5 3.5 0 0 0 7 0V6a3.5 3.5 0 0 1 7 0q4 2 2 6 2 4-2 6a3.5 3.5 0 0 1-7 0M5 6l1 2m13-2-1 2M3 12l2-1m16 1-2-1M5 18q0-3 3-3m11 3q0-3-3-3',
  tasks: 'm3 5 1.5 1.5L8 3m3 2h10M3 12l1.5 1.5L8 10m3 2h10M3 19l1.5 1.5L8 17m3 2h10',
  next: 'm9 6 6 6-6 6',
  plus: 'M12 5v14M5 12h14',
  bot: 'M12 7V3H9M5 7h14q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V9q0-2 2-2Zm3 5v3m8-3v3M1 13h2m18 0h2',
  cloud: 'M7 19a5 5 0 1 1 0-10 6 6 0 0 1 12 2 4 4 0 1 1 0 8H7Z',
  plug: 'm14 7 3-3m0 6 3-3m-8-2 7 7m-6-6-3 3q-2 2 .5 4.5T15 14l3-3m-8 3-5 5H2M6 16l2 2',
  down: 'm6 9 6 6 6-6',
  preview: 'M2 12Q12-3 22 12 12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  shield: 'M12 2q5 3 9 3 0 13-9 17Q3 18 3 5q4 0 9-3Zm-4 10 3 3 5-6',
  reset: 'M4 4v6h6M4 10a8 8 0 1 1 1 7',
};
defineProps<{ name: keyof typeof paths }>();
</script>

<template>
  <svg
    class="i"
    aria-hidden="true"
    viewBox="0 0 24 24"
  >
    <path :d="paths[name]" />
  </svg>
</template>
