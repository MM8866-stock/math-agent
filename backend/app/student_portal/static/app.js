// 学生端单页：登录、作业列表、上传与逐题结果。所有文本经 textContent 写入，公式再交给 KaTeX 渲染。

const API = '/api/v1/student'
const MAX_PHOTOS = 12
const MAX_SIDE = 2048
const KIND = { homework: '作业', test: '阶段测试' }
const RUN = { processing: '批改中', ready: '已批改', confirmed: '老师已确认', failed: '失败' }
const ITEM = {
  correct: ['对', 'ok'], partial: ['部分对', 'warn'], incorrect: ['错', 'bad'],
  blank: ['未作答', 'bad'], uncertain: ['待老师复核', 'muted'],
}
const view = document.getElementById('view')
let poll = null

class SignedOut extends Error {}

async function call(path, { method = 'GET', body } = {}) {
  const headers = method === 'GET' ? {} : { 'X-Student-Portal': '1' }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  let response
  try {
    response = await fetch(API + path, {
      method, headers, credentials: 'same-origin', body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new Error('网络连接失败，请检查网络后重试')
  }
  if (response.status === 401 && path !== '/session') throw new SignedOut()
  if (!response.ok) {
    const data = await response.json().catch(() => null)
    throw new Error(data?.error?.message || `请求失败（${response.status}）`)
  }
  return response.status === 204 ? null : response.json()
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag)
  for (const [key, value] of Object.entries(attrs)) {
    if (key === 'class') node.className = value
    else if (key === 'text') node.textContent = value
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
  const hash = location.hash
  const code = hash.match(/^#code=([A-Za-z0-9-]+)/)?.[1]
  try {
    if (code) return renderLogin(code)
    const me = await call('/me')
    document.getElementById('who').textContent = me.name
    document.getElementById('logout').hidden = false
    if (hash === '#/upload') return renderUpload()
    const work = hash.match(/^#\/work\/([0-9a-f-]{36})$/)?.[1]
    return work ? await renderWork(work) : await renderList()
  } catch (error) {
    fail(error)
  }
}

function renderLogin(prefill = '') {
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
      await call('/session', { method: 'POST', body: { code: input.value } })
      // 登录码不留在地址栏和浏览历史里。
      history.replaceState(null, '', '/#/')
      route()
    } catch (error) {
      form.querySelector('.error').textContent = error.message
      button.disabled = false
    }
  })
}

function badge(status) {
  return el('span', { class: `badge ${status}`, text: RUN[status] })
}

async function renderList() {
  const works = await call('/works')
  show('tpl-list')
  const list = document.getElementById('works')
  if (!works.length) list.append(el('li', { class: 'muted center', text: '还没有上传记录。' }))
  for (const work of works) {
    list.append(el('li', {}, el('a', { class: 'work', href: `#/work/${work.id}` },
      el('div', { class: 'row' }, el('strong', { text: work.title || KIND[work.kind] }), badge(work.status)),
      el('div', { class: 'muted small', text: `${work.work_date} · ${KIND[work.kind]} · ${work.page_count} 张` }),
      work.status === 'failed' ? el('div', { class: 'error small', text: work.error }) : null,
    )))
  }
  if (works.some(work => work.status === 'processing')) {
    poll = setTimeout(() => renderList().catch(fail), 5000)
  }
}

function section(label, text, extra = '') {
  if (!text) return null
  return el('div', { class: `part ${extra}` }, el('div', { class: 'label', text: label }), math(el('div', { class: 'text', text })))
}

async function renderWork(id) {
  const work = await call(`/works/${id}`)
  stopPolling()
  const head = el('section', { class: 'card' },
    el('div', { class: 'row' }, el('h1', { text: work.title || KIND[work.kind] }), badge(work.status)),
    el('p', { class: 'muted small', text: `${work.work_date} · ${KIND[work.kind]} · ${work.page_count} 张照片` }),
  )
  const nodes = [el('a', { class: 'back', href: '#/', text: '‹ 返回列表' }), head]
  if (work.status === 'processing') {
    head.append(el('p', { text: '正在批改，通常需要 1 到 3 分钟，本页会自动刷新。' }))
    poll = setTimeout(() => renderWork(id).catch(fail), 5000)
  } else if (work.status === 'failed') {
    head.append(el('p', { class: 'error', text: work.error }))
  } else {
    const counts = {}
    for (const item of work.items) counts[item.status] = (counts[item.status] || 0) + 1
    head.append(el('p', { class: 'tally' }, ...Object.entries(ITEM).filter(([key]) => counts[key])
      .map(([key, [label, tone]]) => el('span', { class: `chip ${tone}`, text: `${label} ${counts[key]}` }))))
    for (const item of work.items) {
      const [label, tone] = ITEM[item.status]
      const score = item.full_score !== null && item.score !== null ? `${item.score} / ${item.full_score} 分` : ''
      nodes.push(el('article', { class: `card item ${tone}` },
        el('div', { class: 'row' }, el('strong', { text: `第 ${item.number} 题` }),
          el('span', { class: `chip ${tone}`, text: [label, score].filter(Boolean).join(' · ') })),
        section('题目', item.stem),
        section('你的答案', item.answer || '（未识别到作答）'),
        section('参考答案', item.reference),
        section(item.status === 'correct' ? '点评' : '问题在哪', item.diagnosis),
        section('怎么改', item.advice, 'advice'),
        item.knowledge.length ? el('div', { class: 'tags' }, ...item.knowledge.map(name => el('span', { text: name }))) : null,
      ))
    }
    nodes.push(el('p', { class: 'muted small center', text: 'AI 批改仅供参考，以老师复核为准。' }))
  }
  view.replaceChildren(...nodes)
}

function loadImage(file) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file)
    const image = new Image()
    image.onload = () => { URL.revokeObjectURL(url); resolve(image) }
    image.onerror = () => { URL.revokeObjectURL(url); reject(new Error(`无法读取照片「${file.name}」，请换一张`)) }
    image.src = url
  })
}

// 在手机上压缩为长边不超过 2048 的 JPEG，再以 base64 上传；浏览器绘制时已按拍摄方向旋正。
async function compress(file) {
  const image = await loadImage(file)
  const scale = Math.min(1, MAX_SIDE / Math.max(image.naturalWidth, image.naturalHeight))
  const canvas = el('canvas')
  canvas.width = Math.round(image.naturalWidth * scale)
  canvas.height = Math.round(image.naturalHeight * scale)
  canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height)
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.85))
  if (!blob) throw new Error('照片压缩失败，请重试')
  const bytes = new Uint8Array(await blob.arrayBuffer())
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(binary)
}

function renderUpload() {
  show('tpl-upload')
  const form = document.getElementById('upload-form')
  const picker = document.getElementById('photos')
  const thumbs = document.getElementById('thumbs')
  const error = form.querySelector('.error')
  form.elements.work_date.value = today()
  let files = []
  // 同一次提交重试时沿用编号，服务端据此去重；换照片后重新生成。
  let requestId = crypto.randomUUID()

  function drawThumbs() {
    for (const img of thumbs.querySelectorAll('img')) URL.revokeObjectURL(img.src)
    thumbs.replaceChildren(...files.map((file, index) => {
      const remove = el('button', { type: 'button', class: 'remove', 'aria-label': `移除第 ${index + 1} 张`, text: '×' })
      remove.addEventListener('click', () => {
        files.splice(index, 1)
        requestId = crypto.randomUUID()
        drawThumbs()
      })
      return el('figure', {}, el('img', { src: URL.createObjectURL(file), alt: `第 ${index + 1} 张` }),
        el('figcaption', { text: String(index + 1) }), remove)
    }))
  }

  picker.addEventListener('change', () => {
    const chosen = [...picker.files]
    picker.value = ''
    error.textContent = files.length + chosen.length > MAX_PHOTOS ? `最多 ${MAX_PHOTOS} 张，多出的照片未加入` : ''
    files = files.concat(chosen).slice(0, MAX_PHOTOS)
    requestId = crypto.randomUUID()
    drawThumbs()
  })

  form.addEventListener('submit', async event => {
    event.preventDefault()
    error.textContent = ''
    if (!files.length) {
      error.textContent = '请至少选择一张照片'
      return
    }
    const button = form.querySelector('button[type=submit]')
    button.disabled = true
    try {
      button.textContent = '正在压缩照片…'
      const images = []
      for (const file of files) images.push(await compress(file))
      button.textContent = '正在上传…'
      const work = await call('/works', { method: 'POST', body: {
        request_id: requestId, kind: form.elements.kind.value, work_date: form.elements.work_date.value,
        title: form.elements.title.value.trim() || null, images,
      } })
      location.hash = `#/work/${work.id}`
    } catch (failure) {
      if (failure instanceof SignedOut) return renderLogin()
      error.textContent = failure.message
      button.disabled = false
      button.textContent = '提交批改'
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
