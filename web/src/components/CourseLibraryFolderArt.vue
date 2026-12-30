<script setup lang="ts">
import { computed, useId } from 'vue';
import { folderColors, folderIcons } from './courseLibraryAppearance';

const props = defineProps<{ color: string; icon: string | null; count: number }>();
const id = useId();
const shade = computed(() => /^#[0-9a-f]{6}$/i.test(props.color) ? props.color : folderColors.蓝色);
const glyph = computed(() => props.icon && Object.hasOwn(folderIcons, props.icon) ? folderIcons[props.icon] : null);
const light = computed(() => {
  const red = parseInt(shade.value.slice(1, 3), 16);
  const green = parseInt(shade.value.slice(3, 5), 16);
  const blue = parseInt(shade.value.slice(5, 7), 16);
  return red * .299 + green * .587 + blue * .114 > 194;
});
</script>

<template>
  <svg
    class="folder-art"
    viewBox="0 0 320 180"
    aria-hidden="true"
  >
    <defs>
      <linearGradient
        :id="id"
        x2=".25"
        y2="1"
      >
        <stop :stop-color="shade" />
        <stop
          offset="1"
          :stop-color="shade"
          stop-opacity=".75"
        />
      </linearGradient>
    </defs>
    <path
      d="M3 24Q3 6 21 6H105C123 6 126 24 142 24H299Q317 24 317 42V155H3Z"
      :fill="shade"
    />
    <path
      d="M3 24Q3 6 21 6H105C123 6 126 24 142 24H299Q317 24 317 42V155H3Z"
      fill="#111b35"
      opacity=".19"
    />
    <g
      v-if="count"
      class="sheets"
    >
      <rect
        x="26"
        y="28"
        width="266"
        height="105"
        rx="10"
        fill="#f1f5ff"
        transform="rotate(-4 160 60)"
      />
      <rect
        x="17"
        y="37"
        width="285"
        height="106"
        rx="10"
        fill="#fff"
        transform="rotate(1 160 60)"
      />
    </g>
    <path
      d="M1 67Q0 50 17 50H105C123 50 123 64 140 64H303Q320 64 319 81L312 156Q311 174 293 174H27Q9 174 8 156Z"
      fill="#fff"
    />
    <path
      d="M1 67Q0 50 17 50H105C123 50 123 64 140 64H303Q320 64 319 81L312 156Q311 174 293 174H27Q9 174 8 156Z"
      :fill="`url(#${id})`"
      stroke="#ffffff80"
      stroke-width="1.5"
    />
    <path
      stroke="#ffffffb0"
      stroke-width="3"
      stroke-linecap="round"
      d="M29 72h44"
    />
    <path
      v-if="glyph"
      :d="glyph.path"
      transform="translate(252 114) scale(1.86)"
      fill="none"
      :stroke="light ? '#403a46' : '#fff'"
      stroke-width="1.65"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
  </svg>
</template>

<style scoped>
.folder-art { display:block; width:100%; aspect-ratio:16/9; filter:drop-shadow(0 5px 6px #34518712); transition:transform .22s; }
.sheets { transition:transform .23s; }
.folder-art:hover .sheets { transform:translateY(-9px); }
</style>
