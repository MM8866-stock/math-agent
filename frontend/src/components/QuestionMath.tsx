// 模块职责：为题干、选项和解析中的 KaTeX 公式提供按需横向滚动。
import { useLayoutEffect, useRef, type ReactNode, type Ref } from 'react'

import styles from './QuestionMath.module.css'

const updateByElement = new WeakMap<Element, () => void>()
let resizeObserver: ResizeObserver | undefined

export function QuestionMath({ block = false, phrase = false, children }: {
  block?: boolean
  phrase?: boolean
  children: ReactNode
}) {
  const frame = useRef<HTMLElement>(null)
  const content = useRef<HTMLElement>(null)

  useLayoutEffect(() => {
    const shell = frame.current
    const math = content.current
    if (!shell || !math || !shell.closest('.question-math-layout')) return

    const update = () => {
      // 比较真实布局宽度，短公式不会变成滚动容器。保留小数宽度以避免像素取整抖动。
      const wide = math.getBoundingClientRect().width > shell.getBoundingClientRect().width + 0.5
      if (wide === shell.hasAttribute('data-math-scroll')) return
      shell.toggleAttribute('data-math-scroll', wide)
      if (wide && !shell.closest('a, button, summary')) {
        shell.tabIndex = 0
        shell.setAttribute('role', 'group')
        shell.setAttribute('aria-label', '长公式，可左右滚动')
      } else {
        shell.removeAttribute('tabindex')
        shell.removeAttribute('role')
        shell.removeAttribute('aria-label')
      }
    }
    update()

    // 复用观察器；字体加载、窄栏和窗口宽度变化都会重新测量，不跟踪滚动事件。
    if (typeof ResizeObserver === 'undefined') return
    resizeObserver ??= new ResizeObserver((entries) => {
      new Set(entries.map(({ target }) => updateByElement.get(target))).forEach((refresh) => refresh?.())
    })
    for (const element of [shell, math]) {
      updateByElement.set(element, update)
      resizeObserver.observe(element)
    }
    return () => {
      for (const element of [shell, math]) {
        resizeObserver?.unobserve(element)
        updateByElement.delete(element)
      }
    }
  }, [block])

  if (block) return <div ref={frame as Ref<HTMLDivElement>} className={styles.block}>
    <div ref={content as Ref<HTMLDivElement>} className={styles.content}>{children}</div>
  </div>
  return <span ref={frame} className={styles.inline}>
    <span ref={content} className={phrase ? styles.content + ' math-phrase' : styles.content}>{children}</span>
  </span>
}
