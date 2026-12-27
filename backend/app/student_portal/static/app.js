// 学生端单页：登录、作业列表、分张上传与结果查看。所有文本经 textContent 写入，公式再交给 KaTeX 渲染。

const API = '/api/v1/student'
const MAX_PHOTOS = 12
const MAX_SIDE = 1800
const QUALITY = 0.82
const PAGE_RETRIES = 2
const KIND = { homework: '作业', test: '阶段测试' }
const STATUS = {
  uploading: ['上传未完成', 'muted'], waiting: ['等待老师批改', 'warn'],
  returned: ['已退回', 'bad'], done: ['已批改', 'ok'],
}
const ITEM = {
  correct: ['对', 'ok'], partial: ['部分对', 'warn'], incorrect: ['错', 'bad'],
  blank: ['未作答', 'bad'], uncertain: ['待老师复核', 'muted'],
}
const CAUSE = {
  concept: '概念不清', method: '思路方法', calculation: '计算失误', reading: '审题抄写', incomplete: '步骤不全',
}
const view = document.getElementById('view')
let poll = null

class SignedOut extends Error {}

function send(method, path, { json, blob, onProgress } = {}) {
  // 用 XHR 而不是 fetch，才能拿到上传进度。
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest()
    xhr.open(method, API + path)
    xhr.responseType = 'json'
    if (method !== 'GET') xhr.setRequestHeader('X-Student-Portal', '1')
    if (json !== undefined) xhr.setRequestHeader('Content-Type', 'application/json')
    if (blob !== undefined) xhr.setRequestHeader('Content-Type', 'image/jpeg')
    if (onProgress) xhr.upload.onprogress = event => event.lengthComputable && onProgress(event.loaded / event.total)
    xhr.onerror = () => reject(new Error('网络连接失败，请检查网络后重试'))
    xhr.ontimeout = xhr.onerror
    xhr.onload = () => {
      if (xhr.status === 401 && path !== '/session') return reject(new SignedOut())
      if (xhr.status >= 200 && xhr.status < 300) return resolve(xhr.status === 204 ? null : xhr.response)
      reject(new Error(xhr.response?.error?.message || `请求失败（${xhr.status}）`))
    }
    xhr.timeout = 120000
    xhr.send(json !== undefined ? JSON.stringify(json) : blob)
  })
}

const call = (path, options = {}) => send(options.method || 'GET', path, options)

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag)
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') node.className = value
    else if (key === 'text') node.textContent = value
    else if (key.startsWith('on')) node.addEventListener(key.slice(2), value)
    else node.setAttribute(key, value)
  }
  node.append(...children.filter(child => child !== null && child !== undefined && child !== false))
  return node
}

function math(node) {
  if (typeof window.renderMathInElement !== 'function') return node
  window.renderMathInElement(node, {
    delimiters: [
      { left: '$$', right: '$$', display: true }, { left: '\\[', right: '\\]', display: true },
      { left: '$', right: '$', display: false }, { left: '\\(', right: '\\)', display: false },
    ],
    throwOnError: false,
  })
  return node
}

function today() {
  const now = new Date()
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 10)
}

function stopPolling() {
  if (poll) clearTimeout(poll)
  poll = null
}

function show(templateId) {
  stopPolling()
  view.replaceChildren(document.getElementById(templateId).content.cloneNode(true))
}

function fail(error) {
  if (error instanceof SignedOut) return renderLogin()
  view.replaceChildren(el('p', { class: 'error center', text: error.message }))
}

async function route() {
  stopPolling()
  closeViewer()
  const hash = location.hash
  const code = hash.match(/^#code=([A-Za-z0-9-]+)/)?.[1]
  try {
    if (code) return renderLogin(code)
    const me = await call('/me')
    document.getElementById('who').textContent = me.name
    document.getElementById('logout').hidden = false
    const tab = hash.startsWith('#/mistakes') ? 'mistakes'
      : hash.startsWith('#/summary') ? 'summary'
      : hash.startsWith('#/cheat-sheet') ? 'cheat-sheet'
      : 'works'
    const tabs = document.getElementById('tabs')
    tabs.hidden = false
    for (const link of tabs.querySelectorAll('a')) link.classList.toggle('active', link.dataset.tab === tab)
    if (tab === 'mistakes') return await renderMistakes(new URLSearchParams(hash.split('?')[1] || ''))
    if (tab === 'summary') return await renderSummary(new URLSearchParams(hash.split('?')[1] || '').get('range') || '30d')
    if (tab === 'cheat-sheet') return await renderCheatSheet(new URLSearchParams(hash.split('?')[1] || '').get('range') || '90d')
    if (hash.startsWith('#/upload')) return await renderUpload(new URLSearchParams(hash.split('?')[1] || '').get('task_id') || '')
    const work = hash.match(/^#\/work\/([0-9a-f-]{36})$/)?.[1]
    return work ? await renderWork(work) : await renderList()
  } catch (error) {
    fail(error)
  }
}

function renderLogin(prefill = '') {
  document.getElementById('tabs').hidden = true
  document.getElementById('who').textContent = ''
  document.getElementById('logout').hidden = true
  show('tpl-login')
  const form = document.getElementById('login-form')
  const input = document.getElementById('code')
  input.value = prefill
  form.addEventListener('submit', async event => {
    event.preventDefault()
    const button = form.querySelector('button')
    button.disabled = true
    form.querySelector('.error').textContent = ''
    try {
      await call('/session', { method: 'POST', json: { code: input.value } })
      // 登录码不留在地址栏和浏览历史里。
      history.replaceState(null, '', '/#/')
      route()
    } catch (error) {
      form.querySelector('.error').textContent = error.message
      button.disabled = false
    }
  })
}

function badge(work) {
  const [label, tone] = work.status === 'done' && work.confirmed ? ['老师已确认', 'ok'] : STATUS[work.status]
  return el('span', { class: `chip ${tone}`, text: label })
}

const pageUrl = (id, page) => `${API}/works/${id}/pages/${page}`

/* ---------- 列表 ---------- */

async function renderList() {
  const [works, tasks] = await Promise.all([call('/works'), call('/tasks').catch(() => [])])
  show('tpl-list')
  const taskBox = document.getElementById('portal-tasks')
  if (tasks.length) {
    taskBox.hidden = false
    const nowDay = today()
    taskBox.replaceChildren(
      el('div', { class: 'card' },
        el('h2', { text: '本周待办任务' }),
        ...tasks.map(task => {
          const overdue = task.status === 'pending' && task.due_date && task.due_date < nowDay
          const statusChip = task.status === 'verified'
            ? el('span', { class: 'chip ok', text: task.review_total ? `已复查 ${task.review_correct}/${task.review_total}` : '已复查' })
            : task.status === 'done'
              ? el('span', { class: 'chip warn', text: '待老师复查' })
              : overdue
                ? el('span', { class: 'chip bad', text: '已逾期' })
                : el('span', { class: 'chip', text: '待完成' })
          return el('div', { class: 'work' },
            el('div', { class: 'row' },
              el('strong', { text: task.title }),
              el('span', { class: 'chips' },
                task.is_redo ? el('span', { class: 'chip warn', text: '重做卷' }) : null,
                statusChip)),
            el('div', { class: 'row muted small' },
              el('span', { text: [task.subject, task.due_date ? `截止 ${task.due_date}` : null].filter(Boolean).join(' · ') || '老师布置的任务' }),
              task.status === 'pending'
                ? el('a', { class: 'link', href: `#/upload?task_id=${encodeURIComponent(task.id)}`, text: '去上传此任务 ›' })
                : null))
        })),
    )
  }
  const list = document.getElementById('works')
  if (!works.length) list.append(el('li', { class: 'muted center', text: '还没有上传记录。' }))
  for (const work of works) {
    list.append(el('li', {}, el('a', { class: 'work', href: `#/work/${work.id}` },
      el('div', { class: 'row' }, el('strong', { text: work.title || KIND[work.kind] }), badge(work)),
      el('div', { class: 'muted small', text: `${work.work_date} · ${KIND[work.kind]} · ${work.page_count} 张` }),
      work.status === 'returned' ? el('div', { class: 'error small', text: `老师退回：${work.return_note}` }) : null,
    )))
  }
  // 老师批改需要时间，页面打开时每 30 秒刷新一次。
  if (works.some(work => work.status === 'waiting')) {
    poll = setTimeout(() => { if (location.hash === '#/' || !location.hash) renderList().catch(fail) }, 30000)
  }
}

/* ---------- 详情 ---------- */

let viewer = null

function closeViewer() {
  viewer?.remove()
  viewer = null
}

function openViewer(id, count, start) {
  closeViewer()
  let page = start
  const image = el('img', { alt: '' })
  const caption = el('span')
  const draw = () => {
    image.src = pageUrl(id, page)
    image.alt = `第 ${page} 张照片`
    image.classList.remove('zoomed')
    caption.textContent = `${page} / ${count}`
  }
  const step = delta => { page = Math.min(count, Math.max(1, page + delta)); draw() }
  image.addEventListener('click', () => image.classList.toggle('zoomed'))
  viewer = el('div', { class: 'viewer', role: 'dialog', 'aria-modal': 'true', 'aria-label': '查看照片' },
    el('div', { class: 'viewer-bar' },
      el('button', { type: 'button', class: 'ghost', text: '‹', 'aria-label': '上一张', onclick: () => step(-1) }),
      caption,
      el('button', { type: 'button', class: 'ghost', text: '›', 'aria-label': '下一张', onclick: () => step(1) }),
      el('button', { type: 'button', class: 'ghost', text: '关闭', onclick: closeViewer })),
    el('div', { class: 'viewer-body' }, image),
    el('p', { class: 'viewer-hint', text: '点图片放大或缩小，可双指缩放' }))
  draw()
  document.body.append(viewer)
}

function photoStrip(work) {
  return el('div', { class: 'strip' }, ...Array.from({ length: work.page_count }, (_, index) =>
    el('button', { type: 'button', class: 'strip-item', 'aria-label': `查看第 ${index + 1} 张照片`,
      onclick: () => openViewer(work.id, work.page_count, index + 1) },
    el('img', { src: pageUrl(work.id, index + 1), alt: '', loading: 'lazy' }),
    el('span', { text: String(index + 1) }))))
}

function section(label, text, extra = '') {
  if (!text) return null
  return el('div', { class: `part ${extra}` }, el('div', { class: 'label', text: label }), math(el('div', { class: 'text', text })))
}

async function removeWork(id) {
  if (!confirm('确定删除这次上传吗？照片和记录都会删除。')) return
  try {
    await call(`/works/${id}`, { method: 'DELETE' })
    location.hash = '#/'
  } catch (error) {
    if (error instanceof SignedOut) return renderLogin()
    alert(error.message)
  }
}

async function renderWork(id) {
  const work = await call(`/works/${id}`)
  stopPolling()
  const head = el('section', { class: 'card' },
    el('div', { class: 'row' }, el('h1', { text: work.title || KIND[work.kind] }), badge(work)),
    el('p', { class: 'muted small', text: `${work.work_date} · ${KIND[work.kind]} · ${work.page_count} 张照片` }),
  )
  const nodes = [el('a', { class: 'back', href: '#/', text: '‹ 返回列表' }), head]
  if (work.status !== 'uploading' && work.photos) head.append(photoStrip(work))
  if (work.status === 'uploading') {
    head.append(el('p', { text: '这次上传没有完成。请删除后重新上传，24 小时后也会自动清除。' }))
  } else if (work.status === 'waiting') {
    head.append(el('p', { text: '已提交，等待老师批改。老师审核后，这里会显示每道题的结果。' }))
  } else if (work.status === 'returned') {
    head.append(el('p', { class: 'error', text: `老师退回：${work.return_note}` }),
      el('p', { class: 'muted small', text: '请删除这次上传，按老师的要求重新拍照上传。' }))
  } else {
    const counts = {}
    for (const item of work.items) counts[item.status] = (counts[item.status] || 0) + 1
    head.append(el('p', { class: 'tally' }, ...Object.entries(ITEM).filter(([key]) => counts[key])
      .map(([key, [label, tone]]) => el('span', { class: `chip ${tone}`, text: `${label} ${counts[key]}` }))))
    for (const item of work.items) {
      const [label, tone] = ITEM[item.status]
      const score = item.full_score !== null && item.score !== null ? `${item.score} / ${item.full_score} 分` : ''
      nodes.push(el('article', { class: `card item ${tone}` },
        el('div', { class: 'row' },
          el('strong', { text: `第 ${item.number} 题` }),
          el('span', { class: 'chips' },
            item.teacher_edited ? el('span', { class: 'chip', text: '老师已修改' }) : null,
            el('span', { class: `chip ${tone}`, text: [label, score].filter(Boolean).join(' · ') }))),
        section('题目', item.stem),
        section('你的答案', item.answer || '（未识别到作答）'),
        section('参考答案', item.reference),
        item.error_cause || item.pitfalls.length ? el('div', { class: 'causes' },
          item.error_cause ? el('span', { class: 'chip bad', text: `错因：${CAUSE[item.error_cause]}` }) : null,
          ...item.pitfalls.map(name => el('span', { class: 'chip warn', text: `易错点：${name}` }))) : null,
        section(item.status === 'correct' ? '点评' : '问题在哪', item.diagnosis),
        section('怎么改', item.advice, 'advice'),
        item.knowledge.length ? el('div', { class: 'tags' }, ...item.knowledge.map(name => el('span', { text: name }))) : null,
        item.page && work.photos ? el('button', { type: 'button', class: 'link', text: `查看第 ${item.page} 张照片`,
          onclick: () => openViewer(work.id, work.page_count, item.page) }) : null,
      ))
    }
    nodes.push(el('p', { class: 'muted small center', text: '结果由老师审核后发布，有疑问请问老师。' }))
  }
  if (work.status !== 'done') {
    nodes.push(el('button', { type: 'button', class: 'ghost block danger', text: '删除这次上传',
      onclick: () => removeWork(work.id) }))
  }
  view.replaceChildren(...nodes)
  if (work.status === 'waiting') poll = setTimeout(() => renderWork(id).catch(fail), 30000)
}

/* ---------- 错题本 ---------- */

const ITEM_LABEL = { incorrect: '错', partial: '部分对', blank: '未作答' }

// 错因筛选：五类错因、未作答与未分类（历史结果）。
function causeOf(item) {
  return item.status === 'blank' ? 'blank' : item.error_cause || 'none'
}

async function renderMistakes(params) {
  const items = await call('/mistakes')
  const filters = { ch: params.get('ch') || '', c: params.get('c') || '', s: params.get('s') || 'todo', k: params.get('k') || '' }
  const chapters = new Map()
  for (const item of items) for (const chapter of item.chapters) chapters.set(chapter.id, chapter.name)
  const topicName = items.flatMap(item => item.topics).find(topic => topic.id === filters.k)?.name

  const select = (name, label, options) => {
    const node = el('select', { 'aria-label': label },
      ...options.map(([value, text]) => el('option', { value, text })))
    node.value = filters[name]
    node.addEventListener('change', () => { filters[name] = node.value; sync() })
    return node
  }
  const list = el('div', { class: 'mistakes' })
  const count = el('p', { class: 'muted small' })
  const bar = el('div', { class: 'filters' },
    select('ch', '章节', [['', '全部章节'], ...chapters]),
    select('c', '错因', [['', '全部错因'], ...Object.entries(CAUSE), ['blank', '未作答'], ['none', '未分类']]),
    select('s', '订正状态', [['todo', '未订正'], ['done', '已订正'], ['mastered', '已攻克'], ['all', '全部']]))
  const topicChip = filters.k ? el('button', { type: 'button', class: 'chip warn', text: `知识点：${topicName || filters.k} ×`,
    onclick: () => { filters.k = ''; topicChip.remove(); sync() } }) : null

  function sync() {
    const query = new URLSearchParams(Object.entries(filters).filter(([, value]) => value)).toString()
    history.replaceState(null, '', `#/mistakes${query ? `?${query}` : ''}`)
    const shown = items.filter(item => (!filters.ch || item.chapters.some(chapter => chapter.id === filters.ch))
      && (!filters.k || item.topics.some(topic => topic.id === filters.k))
      && (!filters.c || causeOf(item) === filters.c)
      && (filters.s === 'all'
        || (filters.s === 'mastered' ? item.mastery_status === 'mastered' : item.corrected === (filters.s === 'done'))))
    count.textContent = `共 ${shown.length} 道（全部错题 ${items.length} 道，已订正 ${items.filter(item => item.corrected).length} 道，已攻克 ${items.filter(item => item.mastery_status === 'mastered').length} 道）`
    list.replaceChildren(...(shown.length ? shown.map(mistakeCard) : [el('p', { class: 'muted center', text:
      items.length ? '没有符合条件的错题。' : '还没有错题。老师发布批改结果后，错题会出现在这里。' })]))
  }

  function mistakeCard(item) {
    const isMastered = item.mastery_status === 'mastered'
    const toggle = el('button', { type: 'button', class: item.corrected ? 'ghost' : 'primary' })
    const paint = () => {
      if (isMastered) {
        toggle.textContent = '已攻克'
        toggle.className = 'ghost'
        toggle.disabled = true
        return
      }
      toggle.textContent = item.corrected ? '已订正 · 撤销' : '我已订正'
      toggle.className = item.corrected ? 'ghost' : 'primary'
    }
    paint()
    toggle.addEventListener('click', async () => {
      if (isMastered) return
      toggle.disabled = true
      try {
        await call(`/mistakes/${item.work_id}/${item.index}`, { method: item.corrected ? 'DELETE' : 'PUT' })
        item.corrected = !item.corrected
        item.mastery_status = item.corrected ? 'corrected' : 'todo'
        if (filters.s === 'all') paint()
        else sync()
      } catch (failure) {
        if (failure instanceof SignedOut) return renderLogin()
        alert(failure.message)
      } finally {
        toggle.disabled = false
      }
    })
    const tone = item.status === 'partial' ? 'warn' : 'bad'
    return el('article', { class: `card item ${tone}` },
      el('div', { class: 'row' },
        el('a', { class: 'source', href: `#/work/${item.work_id}`,
          text: `${item.work_date} · ${item.work_title || KIND[item.work_kind]} · 第 ${item.number} 题` }),
        el('span', { class: 'chips' },
          isMastered ? el('span', { class: 'chip ok', text: '老师已复验·已攻克' }) : null,
          el('span', { class: `chip ${tone}`, text: ITEM_LABEL[item.status] }))),
      el('div', { class: 'causes' },
        item.status !== 'blank' ? el('span', { class: `chip ${item.error_cause ? 'bad' : ''}`,
          text: `错因：${item.error_cause ? CAUSE[item.error_cause] : '未分类'}` }) : null,
        ...item.pitfalls.map(name => el('span', { class: 'chip warn', text: `易错点：${name}` })),
        ...item.topics.map(topic => el('span', { class: 'chip', text: topic.name }))),
      section('题目', item.stem),
      section('你的答案', item.answer || '（未作答）'),
      section('参考答案', item.reference),
      section('问题在哪', item.diagnosis),
      section('怎么改', item.advice, 'advice'),
      el('div', { class: 'row actions' },
        item.page && item.photos ? el('button', { type: 'button', class: 'link', text: `看第 ${item.page} 张照片`,
          onclick: () => openViewer(item.work_id, item.page_count, item.page) }) : el('span'),
        toggle))
  }

  view.replaceChildren(el('section', { class: 'card' }, el('h1', { text: '错题本' }), bar, topicChip, count), list)
  sync()
}

/* ---------- 分析 ---------- */

const RANGES = { '30d': '近 30 天', '90d': '近 90 天', all: '全部' }

async function renderSummary(range) {
  if (!(range in RANGES)) range = '30d'
  const data = await call(`/summary?range=${range}`)
  const ranges = el('div', { class: 'segmented compact' }, ...Object.entries(RANGES).map(([key, label]) =>
    el('a', { href: `#/summary?range=${key}`, class: key === range ? 'active' : '', text: label })))
  const nodes = [el('section', { class: 'card' }, el('h1', { text: '我的分析' }), ranges)]
  if (!data.judged) {
    nodes.push(el('p', { class: 'muted center', text: '这段时间还没有老师发布的批改结果。' }))
    return view.replaceChildren(...nodes)
  }
  const rate = Math.round((data.correct / data.judged) * 100)
  nodes.push(el('section', { class: 'card stats' },
    ...[[`${data.works}`, '份作业'], [`${data.judged}`, '道题'], [`${rate}%`, '全对率']].map(([value, label]) =>
      el('div', {}, el('strong', { text: value }), el('span', { class: 'muted small', text: label }))),
    el('p', { class: 'muted small full', text: `全对 ${data.correct} · 部分对 ${data.partial} · 错 ${data.incorrect} · 未作答 ${data.blank}` })))

  const rows = [...Object.entries(CAUSE).map(([key, label]) => [label, data.causes[key] || 0, key]),
    ['未作答', data.blank, 'blank'], ['未分类', data.causes.unclassified || 0, 'none']].filter(([, value]) => value)
  const most = Math.max(1, ...rows.map(([, value]) => value))
  nodes.push(el('section', { class: 'card' }, el('h2', { text: '错因分布' }),
    ...(rows.length ? rows.map(([label, value, key]) => el('a', { class: 'bar-row', href: `#/mistakes?c=${key}&s=all` },
      el('span', { text: label }), el('span', { class: 'bar-track' }, el('span', { class: 'bar-fill', style: `width: ${(value / most) * 100}%` })),
      el('span', { class: 'muted small', text: `${value} 道` }))) : [el('p', { class: 'muted', text: '没有错题，继续保持。' })])))

  nodes.push(el('section', { class: 'card' }, el('h2', { text: '薄弱知识点' }),
    ...(data.weak.length ? data.weak.map(point => el('a', { class: 'weak', href: `#/mistakes?k=${encodeURIComponent(point.id)}&s=all` },
      el('div', {}, el('strong', { text: point.name }), el('div', { class: 'muted small', text: point.chapter.name })),
      el('span', { class: 'chip bad', text: `错 ${point.wrong} / 共 ${point.total}` }))) :
      [el('p', { class: 'muted', text: '暂无可统计的知识点。' })])))
  view.replaceChildren(...nodes)
}

/* ---------- 考前避坑清单 ---------- */

async function renderCheatSheet(range) {
  if (!(range in RANGES)) range = '90d'
  const data = await call(`/cheat-sheet?range=${range}`)
  const ranges = el('div', { class: 'segmented compact' }, ...Object.entries(RANGES).map(([key, label]) =>
    el('a', { href: `#/cheat-sheet?range=${key}`, class: key === range ? 'active' : '', text: label })))
  const nodes = [
    el('section', { class: 'card' },
      el('h1', { text: '考前避坑清单' }),
      el('p', { class: 'muted small', text: `基于已发布的 ${data.works} 份记录（共 ${data.judged} 题）整理，进考场前花 5 分钟过目。` }),
      ranges),
  ]
  nodes.push(el('section', { class: 'card' },
    el('h2', { text: '高频防丢分红线' }),
    ...(data.pitfalls.length
      ? data.pitfalls.map(item => el('div', { class: 'weak' },
        el('div', {},
          el('strong', { text: item.name }),
          item.sample_stem ? math(el('div', { class: 'muted small', text: item.sample_stem })) : null),
        el('span', { class: 'chip bad', text: `${item.count} 次` })))
      : [el('p', { class: 'muted', text: '这段时间还没有高频易错点记录。' })])))
  if (data.positive_topics.length) {
    nodes.push(el('section', { class: 'card' },
      el('h2', { text: '已稳住 / 正在好转的得分点' }),
      el('div', { class: 'tags' }, ...data.positive_topics.map(name => el('span', { class: 'chip ok', text: name })))))
  }
  if (data.sprint_note_shared && data.sprint_note) {
    nodes.push(el('section', { class: 'card' },
      el('h2', { text: '老师考场叮嘱' }),
      el('div', { class: 'text', text: data.sprint_note })))
  }
  view.replaceChildren(...nodes)
}

/* ---------- 上传 ---------- */

function loadImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file)
    const image = new Image()
    image.onload = () => { URL.revokeObjectURL(url); resolve(image) }
    image.onerror = () => { URL.revokeObjectURL(url); reject(new Error(`无法读取照片「${file.name}」，请换一张`)) }
    image.src = url
  })
}

// 在手机上旋转并压缩为长边不超过 1800 的 JPEG；浏览器绘制时已按拍摄方向旋正。
async function compress(file, rotation) {
  const image = await loadImage(file)
  const scale = Math.min(1, MAX_SIDE / Math.max(image.naturalWidth, image.naturalHeight))
  const width = Math.round(image.naturalWidth * scale)
  const height = Math.round(image.naturalHeight * scale)
  const turned = rotation % 180 !== 0
  const canvas = el('canvas')
  canvas.width = turned ? height : width
  canvas.height = turned ? width : height
  const context = canvas.getContext('2d')
  context.translate(canvas.width / 2, canvas.height / 2)
  context.rotate((rotation * Math.PI) / 180)
  context.drawImage(image, -width / 2, -height / 2, width, height)
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', QUALITY))
  if (!blob) throw new Error('照片压缩失败，请重试')
  return blob
}

async function renderUpload(initialTaskId = '') {
  show('tpl-upload')
  const form = document.getElementById('upload-form')
  const picker = document.getElementById('photos')
  const thumbs = document.getElementById('thumbs')
  const error = form.querySelector('.error')
  const submit = form.querySelector('button[type=submit]')
  const taskSelect = document.getElementById('task-select')
  form.elements.work_date.value = today()
  const lastKind = localStorage.getItem('student-portal-kind')
  if (lastKind in KIND) form.elements.kind.value = lastKind
  const tasks = await call('/tasks').catch(() => [])
  if (taskSelect) {
    for (const task of tasks) {
      if (task.status === 'verified') continue
      const label = `${task.is_redo ? '【重做】' : ''}${task.title}${task.due_date ? `（${task.due_date}）` : ''}`
      taskSelect.append(el('option', { value: task.id, text: label }))
    }
    if (initialTaskId) taskSelect.value = initialTaskId
  }
  // 每张照片：原文件、旋转角度、压缩结果、上传状态与进度。
  let photos = []
  let draft = null
  // 草稿创建请求的响应丢失后重试，用同一提交编号取回原草稿而不是新建。
  let requestId = crypto.randomUUID()
  let busy = false

  // 照片或表单变化后放弃旧草稿，避免提交编号与内容不符；旧草稿尽力删除。
  function resetDraft() {
    if (draft) call(`/works/${draft.id}`, { method: 'DELETE' }).catch(() => {})
    draft = null
    requestId = crypto.randomUUID()
    for (const photo of photos) Object.assign(photo, { state: 'idle', progress: 0 })
  }

  function stateText(photo) {
    if (photo.state === 'uploading') return `${Math.round(photo.progress * 100)}%`
    return { done: '✓', failed: '失败', idle: '' }[photo.state]
  }

  function draw() {
    for (const img of thumbs.querySelectorAll('img')) URL.revokeObjectURL(img.src)
    thumbs.replaceChildren(...photos.map((photo, index) => {
      const tool = (text, label, action, disabled = false) => el('button', {
        type: 'button', class: 'tool', text, 'aria-label': label, onclick: () => { if (!busy) action() },
        ...(disabled || busy ? { disabled: '' } : {}),
      })
      const move = delta => {
        const [item] = photos.splice(index, 1)
        photos.splice(index + delta, 0, item)
        resetDraft()
        draw()
      }
      return el('figure', { class: `photo ${photo.state}` },
        el('img', { src: URL.createObjectURL(photo.file), alt: `第 ${index + 1} 张`, style: `transform: rotate(${photo.rotation}deg)` }),
        el('figcaption', { text: String(index + 1) }),
        photo.state !== 'idle' ? el('span', { class: 'state', text: stateText(photo) }) : null,
        photo.state === 'uploading' ? el('span', { class: 'bar', style: `width: ${photo.progress * 100}%` }) : null,
        el('div', { class: 'tools' },
          tool('←', `第 ${index + 1} 张前移`, () => move(-1), index === 0),
          tool('⟳', `旋转第 ${index + 1} 张`, () => { photo.rotation = (photo.rotation + 90) % 360; photo.blob = null; resetDraft(); draw() }),
          tool('→', `第 ${index + 1} 张后移`, () => move(1), index === photos.length - 1),
          tool('×', `移除第 ${index + 1} 张`, () => { photos.splice(index, 1); resetDraft(); draw() })))
    }))
    submit.textContent = photos.some(photo => photo.state === 'failed') ? '重试失败的照片' : '提交给老师'
  }

  picker.addEventListener('change', () => {
    const chosen = [...picker.files]
    picker.value = ''
    error.textContent = photos.length + chosen.length > MAX_PHOTOS ? `最多 ${MAX_PHOTOS} 张，多出的照片未加入` : ''
    photos = photos.concat(chosen.map(file => ({ file, rotation: 0, blob: null, state: 'idle', progress: 0 })))
      .slice(0, MAX_PHOTOS)
    resetDraft()
    draw()
  })
  form.addEventListener('change', event => { if (event.target !== picker) resetDraft() })

  function lock(locked) {
    busy = locked
    for (const input of form.querySelectorAll('input, button')) input.disabled = locked
  }

  async function uploadPhoto(photo, page) {
    photo.blob ||= await compress(photo.file, photo.rotation)
    for (let attempt = 0; ; attempt += 1) {
      photo.state = 'uploading'
      photo.progress = 0
      draw()
      try {
        await call(`/works/${draft.id}/pages/${page}`, {
          method: 'PUT', blob: photo.blob, onProgress: value => { photo.progress = value; draw() },
        })
        photo.state = 'done'
        draw()
        return
      } catch (failure) {
        if (failure instanceof SignedOut || attempt >= PAGE_RETRIES) {
          photo.state = 'failed'
          draw()
          throw failure
        }
        await new Promise(resolve => setTimeout(resolve, 1500 * (attempt + 1)))
      }
    }
  }

  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (busy) return
    error.textContent = ''
    if (!photos.length) {
      error.textContent = '请至少选择一张照片'
      return
    }
    lock(true)
    draw()
    try {
      const kind = form.elements.kind.value
      localStorage.setItem('student-portal-kind', kind)
      const selectedTaskId = taskSelect?.value || null
      draft ||= await call('/works', { method: 'POST', json: {
        request_id: requestId, kind, work_date: form.elements.work_date.value,
        title: form.elements.title.value.trim() || null, page_count: photos.length,
        ...(selectedTaskId ? { task_id: selectedTaskId } : {}),
      } })
      // 逐张上传，已成功的不再重传。
      for (const [index, photo] of photos.entries()) {
        if (photo.state !== 'done') await uploadPhoto(photo, index + 1)
      }
      const work = await call(`/works/${draft.id}/submit`, { method: 'POST' })
      draft = null
      location.hash = `#/work/${work.id}`
    } catch (failure) {
      if (failure instanceof SignedOut) return renderLogin()
      error.textContent = `${failure.message}。已上传的照片不用重传，网络恢复后点“重试失败的照片”。`
    } finally {
      lock(false)
      if (document.body.contains(form)) draw()
    }
  })
}

document.getElementById('logout').addEventListener('click', async () => {
  await call('/session', { method: 'DELETE' }).catch(() => {})
  location.hash = '#/'
  renderLogin()
})
window.addEventListener('hashchange', route)
route()
