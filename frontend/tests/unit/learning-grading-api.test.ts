import { http, HttpResponse } from 'msw'
import { expect, it } from 'vitest'
import { api } from '@/lib/api/client'
import { confirmGrading, previewGrading, reviseGrading, startGrading } from '@/lib/api/learningGrading'
import { server } from '../msw/server'

const url = 'http://localhost:3000/api/v1/learning/students/student/gradings'

it('答卷原始字节只发往私有入口，不发送原文件名，重试保留请求编号', async () => {
  const uploads: unknown[] = []
  const file = new File(['%PDF-1.7'], '张同学姓名.PDF', { type: 'application/pdf' })
  const params = { requestId: 'once', file, paperId: 'paper' }
  // jsdom 的 File 无法由 MSW 的 Node Request 直接读取，在 Axios 传输边界核对字节。
  const original = api.defaults.adapter
  api.defaults.adapter = async config => {
    expect(config.data).toBe(file)
    const bytes = await new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(reader.result)
      reader.onerror = () => reject(reader.error)
      reader.readAsText(config.data)
    })
    uploads.push([new URL(api.getUri(config), location.href).href, config.headers.get('Content-Type'),
      config.headers.get('X-CSRF-Request'), bytes])
    return { data: { status: 'processing' }, config, status: 202, statusText: 'Accepted', headers: {} }
  }
  try {
    await startGrading('student', params)
    await startGrading('student', params)
  } finally {
    api.defaults.adapter = original
  }
  const expected = [url + '?request_id=once&paper_id=paper&extension=pdf', 'application/pdf', '1', '%PDF-1.7']
  expect(uploads).toEqual([expected, expected])
})

it('手填试卷不上传文件，复核与确认分开且确认不接受浏览器计算的成绩', async () => {
  const requests: unknown[] = []
  server.use(
    http.post(url, async ({ request }) => {
      requests.push([request.url, await request.text()])
      return HttpResponse.json({ status: 'ready' })
    }),
    http.patch(url + '/run', async ({ request }) => {
      requests.push(await request.json())
      return HttpResponse.json({ status: 'ready' })
    }),
    http.post(url + '/run/confirm', async ({ request }) => {
      requests.push(await request.json())
      return HttpResponse.json({ status: 'confirmed' })
    }),
  )
  await startGrading('student', { requestId: 'once', file: null, paperId: 'paper' })
  const edits = [{ index: 0, answer: 'C', full_score: 5, manual_score: 0, note: '审题有误', error_cause: 'reading' as const }]
  await reviseGrading('student', 'run', 1, edits)
  const exam = { name: '月考', subject: '数学', category: '月考', exam_date: '2026-12-10' }
  await confirmGrading('student', 'run', 2, exam)
  expect(requests).toEqual([[url + '?request_id=once&paper_id=paper', ''], { version: 1, edits }, { version: 2, ...exam }])
})

it('浏览器未提供图片 MIME 时按扩展名声明格式，由服务端核验真实字节', async () => {
  const original = api.defaults.adapter
  api.defaults.adapter = async config => {
    expect(config.headers.get('Content-Type')).toBe('image/png')
    return { data: { status: 'processing' }, config, status: 202, statusText: 'Accepted', headers: {} }
  }
  try {
    await startGrading('student', { requestId: 'once', file: new File(['png'], '答卷.PNG'), paperId: null })
  } finally {
    api.defaults.adapter = original
  }
})

it('原卷预览只走当前批改的校验接口，不发送姓名、批改参数或请求编号', async () => {
  const file = new File(['pdf'], '姓名-学校.pdf', { type: 'application/pdf' })
  const original = api.defaults.adapter
  const controller = new AbortController()
  api.defaults.adapter = async config => {
    expect(new URL(api.getUri(config), location.href).href).toBe(url + '/run/preview?extension=pdf')
    expect(config.headers.get('X-CSRF-Request')).toBe('1')
    expect(config.data).toBe(file)
    expect(config.signal).toBe(controller.signal)
    return { data: ['page'], config, status: 200, statusText: 'OK', headers: {} }
  }
  try {
    expect(await previewGrading('student', 'run', file, controller.signal)).toEqual(['page'])
  } finally {
    api.defaults.adapter = original
  }
})
