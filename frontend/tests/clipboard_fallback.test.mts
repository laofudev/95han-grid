// fix6：复制降级逻辑测试。运行：node --test frontend/tests/
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { copyText } from '../src/lib/clipboard.ts'

function fakeDoc(execResult: boolean | (() => boolean)) {
  const created: any[] = []
  const body = {
    children: [] as any[],
    appendChild(el: any) { this.children.push(el) },
    removeChild(el: any) { this.children = this.children.filter((c) => c !== el) },
  }
  const doc: any = {
    body,
    activeElement: null,
    createElement() {
      const el: any = {
        value: '', attrs: {}, style: {},
        setAttribute(k: string, v: string) { this.attrs[k] = v },
        focus() {}, select() { this.selected = true }, setSelectionRange() {},
      }
      created.push(el)
      return el
    },
    execCommand(cmd: string) {
      doc.lastCmd = cmd
      doc.copiedValue = body.children[0]?.value
      return typeof execResult === 'function' ? execResult() : execResult
    },
  }
  return { doc, body, created }
}

test('http 非安全上下文：navigator.clipboard 为 undefined → 用 execCommand 降级成功', async () => {
  const { doc, body } = fakeDoc(true)
  const r = await copyText('配置单内容', { nav: {}, secure: false, doc })
  assert.equal(r.ok, true)
  assert.equal(r.method, 'exec-command')
  assert.equal(doc.lastCmd, 'copy')
  assert.equal(doc.copiedValue, '配置单内容')
  assert.equal(body.children.length, 0, '临时 textarea 应被移除')
})

test('安全上下文且 clipboard 可用 → 用 clipboard，不走降级', async () => {
  let written = ''
  const { doc } = fakeDoc(false)
  const nav = { clipboard: { writeText: async (t: string) => { written = t } } }
  const r = await copyText('abc', { nav, secure: true, doc })
  assert.deepEqual(r, { ok: true, method: 'clipboard' })
  assert.equal(written, 'abc')
  assert.equal(doc.lastCmd, undefined)
})

test('clipboard 抛错（权限被拒）→ 降级 execCommand', async () => {
  const { doc } = fakeDoc(true)
  const nav = { clipboard: { writeText: async () => { throw new Error('denied') } } }
  const r = await copyText('abc', { nav, secure: true, doc })
  assert.deepEqual(r, { ok: true, method: 'exec-command' })
})

test('两种都失败 → ok=false（调用方提示长按手动复制）', async () => {
  const { doc, body } = fakeDoc(() => { throw new Error('unsupported') })
  const r = await copyText('abc', { nav: undefined, secure: false, doc })
  assert.deepEqual(r, { ok: false, method: null })
  assert.equal(body.children.length, 0)
})

test('execCommand 返回 false → ok=false', async () => {
  const { doc } = fakeDoc(false)
  const r = await copyText('abc', { nav: {}, secure: false, doc })
  assert.equal(r.ok, false)
})
