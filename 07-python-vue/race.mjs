// Node 20+ with Vue 3.5. No DOM, server or API key required.
import assert from 'node:assert/strict'
import { ref, watch } from 'vue'

async function simulate(guard) {
  const task = ref('A')
  const result = ref('')
  const pending = []
  const stop = watch(task, async (id, _, cleanup) => {
    let valid = true
    cleanup(() => { valid = false })
    const data = await new Promise(resolve => pending.push(resolve))
    if (!guard || valid) result.value = id + ':' + data
  }, { immediate: true, flush: 'sync' })

  task.value = 'B'
  task.value = 'A'
  for (const i of [2, 1, 0]) {
    pending[i](['old', 'other', 'new'][i])
    await Promise.resolve()
  }
  stop()
  return result.value
}

const before = await simulate(false)
const after = await simulate(true)
console.log({ before, after })
assert.equal(before, 'A:old')
assert.equal(after, 'A:new')
