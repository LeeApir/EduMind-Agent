<script setup lang="ts">
import { ref } from 'vue';

defineProps<{ label: string; disabled: boolean }>();
const root = ref<HTMLDivElement>();
const trigger = ref<HTMLButtonElement>();
const opened = ref(false);
const above = ref(false);

function toggle() {
  const button = trigger.value;
  if (!button) return;
  button.focus({ preventScroll: true });
  const rect = button.getBoundingClientRect();
  const dock = button.closest('.learning-home--docked')?.querySelector('.goal-composer');
  const bottom = dock?.getBoundingClientRect().top ?? window.innerHeight;
  above.value = rect.top > bottom - rect.bottom;
  opened.value = !opened.value;
}

function close() {
  opened.value = false;
  trigger.value?.focus({ preventScroll: true });
}
function leave(event: FocusEvent) {
  if (!root.value?.contains(event.relatedTarget as Node | null)) opened.value = false;
}
</script>

<template>
  <div
    ref="root"
    class="organize"
    @focusout="leave"
    @keydown.esc.stop="close"
  >
    <button
      ref="trigger"
      type="button"
      class="toggle"
      :aria-label="'整理' + label"
      :aria-expanded="opened"
      :disabled="disabled"
      @click="toggle"
    >
      <svg
        width="20"
        height="20"
        viewBox="0 0 24 24"
        aria-hidden="true"
        fill="currentColor"
      >
        <circle
          v-for="x in [5,12,19]"
          :key="x"
          :cx="x"
          cy="12"
          r="1.65"
        />
      </svg>
    </button>
    <div
      v-if="opened"
      class="choices"
      :class="{ above }"
      @click="close"
    >
      <slot />
    </div>
  </div>
</template>

<style scoped>
.organize { position:absolute; top:0; right:-3px; width:100%; padding-top:calc(56.25% + 11px); pointer-events:none; }
.organize > * { pointer-events:auto; }
.organize .toggle { margin-left:auto; }
@media(max-width:760px) { .organize { right:-7px; padding-top:calc(56.25% + 3px); } }
.choices { border:1px solid var(--line); background:var(--surface); box-shadow:0 3px 12px #12235114; border-radius:12px; }
.organize .toggle { display:grid; place-items:center; width:34px; height:34px; padding:0; color:var(--muted); border:none; border-radius:10px; background:none; }
.choices { position:absolute; z-index:3; top:100%; right:0; width:144px; padding:5px; }
.choices.above { top:auto; bottom:34px; }
.choices :slotted(button) { display:block; width:100%; min-height:40px; border:0; padding:10px; font-size:14px; text-align:left; background:none; border-radius:8px; color:var(--ink); }
.choices :slotted(button:hover),.organize .toggle:hover { background:var(--accent-soft,#eef1ff); color:var(--accent); }
</style>
