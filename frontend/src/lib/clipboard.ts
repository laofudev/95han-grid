/**
 * 统一复制函数。
 *
 * navigator.clipboard 只在安全上下文（https / localhost）可用；线上 http://IP:5173 下它是 undefined，
 * 直接调用会抛 TypeError 且页面无提示。这里：
 * 1. 安全上下文且有 clipboard.writeText → 用它；
 * 2. 否则（或它抛错）→ 临时 textarea + document.execCommand('copy') 降级；
 * 3. 两种都失败 → 返回 false，由调用方提示「请长按手动复制」。
 */

export type CopyMethod = 'clipboard' | 'exec-command'

export interface CopyResult {
  ok: boolean
  method: CopyMethod | null
}

interface CopyEnv {
  nav?: { clipboard?: { writeText?: (t: string) => Promise<void> } } | undefined
  secure?: boolean
  doc?: Document | undefined
}

function legacyCopy(text: string, doc: Document | undefined): boolean {
  if (!doc || !doc.body) return false
  const ta = doc.createElement('textarea')
  ta.value = text
  ta.setAttribute('readonly', '')
  ta.setAttribute('aria-hidden', 'true')
  // 放在视口内但不可见，避免 iOS 滚动跳动；font-size 16px 避免 iOS 聚焦缩放
  ta.style.position = 'fixed'
  ta.style.top = '0'
  ta.style.left = '0'
  ta.style.width = '1px'
  ta.style.height = '1px'
  ta.style.padding = '0'
  ta.style.border = 'none'
  ta.style.outline = 'none'
  ta.style.boxShadow = 'none'
  ta.style.background = 'transparent'
  ta.style.opacity = '0'
  ta.style.fontSize = '16px'
  const active = doc.activeElement as HTMLElement | null
  doc.body.appendChild(ta)
  let ok = false
  try {
    ta.focus({ preventScroll: true })
    ta.select()
    ta.setSelectionRange(0, ta.value.length)
    ok = typeof doc.execCommand === 'function' ? doc.execCommand('copy') : false
  } catch {
    ok = false
  } finally {
    doc.body.removeChild(ta)
    try {
      active?.focus?.({ preventScroll: true })
    } catch {
      /* ignore */
    }
  }
  return ok
}

export async function copyText(text: string, env: CopyEnv = {}): Promise<CopyResult> {
  const nav = 'nav' in env ? env.nav : typeof navigator !== 'undefined' ? navigator : undefined
  const secure = 'secure' in env ? !!env.secure : typeof window !== 'undefined' && !!window.isSecureContext
  const doc = 'doc' in env ? env.doc : typeof document !== 'undefined' ? document : undefined

  const writeText = nav?.clipboard?.writeText
  if (secure && typeof writeText === 'function') {
    try {
      await nav!.clipboard!.writeText!(text)
      return { ok: true, method: 'clipboard' }
    } catch {
      // 权限被拒等 → 走降级
    }
  }
  if (legacyCopy(text, doc)) return { ok: true, method: 'exec-command' }
  return { ok: false, method: null }
}

export const COPY_FAIL_HINT = '复制失败：请长按下方文本手动复制'
