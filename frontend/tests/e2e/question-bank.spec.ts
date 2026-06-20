import { expect, test, type Page } from '@playwright/test'

const BASE = 'http://127.0.0.1:8000/api/v1'
const FILE_ID = '00000000-0000-0000-0000-000000000001'

const drafts = [
  {
    draft_id: 'draft-001',
    file_id: FILE_ID,
    question_no: 1,
    stem_text: '已知集合 $A=\\{1,2,3\\}$，$B=\\{2,3,4\\}$，求 $A \\cap B$。',
    question_type: 'choice',
    confidence: 0.92,
    binding_status: 'success',
    need_llm_correction: false,
    llm_status: 'corrected',
    review_status: 'pending',
    version: 1,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
  {
    draft_id: 'draft-002',
    file_id: FILE_ID,
    question_no: 2,
    stem_text: '函数 $f(x)=x^2+2x+1$ 的最小值为 ___。',
    question_type: 'fill_blank',
    confidence: 0.55,
    binding_status: 'low_confidence',
    need_llm_correction: true,
    llm_status: 'pending',
    review_status: 'pending',
    version: 1,
    created_at: '2024-01-01T00:00:00Z',
    updated_at: '2024-01-01T00:00:00Z',
  },
]

async function mockApi(page: Page) {
  await page.route(`${BASE}/question-drafts?**`, async (route) => {
    await route.fulfill({
      json: { total: drafts.length, page: 1, page_size: 100, items: drafts },
    })
  })

  await page.route(`${BASE}/question-drafts/*/source`, async (route) => {
    await route.fulfill({
      json: {
        draft_id: 'draft-001',
        file_id: FILE_ID,
        filename: 'test.pdf',
        source_pages: [{ page_no: 1, bbox: { x0: 0, y0: 0, x1: 500, y1: 200 } }],
        source_bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
        source_block_ids: ['block-001'],
        pages: [
          {
            page_no: 1,
            bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
            page_image_url: null,
            blocks: [
              {
                block_id: 'block-001',
                source_block_id: 'p1_b1',
                page_no: 1,
                reading_order: 1,
                block_type: 'text',
                text: '已知集合 A，求交集。',
                markdown_text: '已知集合 $A$，求交集。',
                bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
                asset_url: null,
                linked: true,
              },
            ],
          },
        ],
      },
    })
  })

  await page.route(`${BASE}/question-drafts/*`, async (route) => {
    const method = route.request().method()
    if (method === 'GET') {
      await route.fulfill({
        json: {
          ...drafts[0],
          raw_markdown: drafts[0].stem_text,
          options_json: { A: '{2,3}', B: '{1,2}', C: '{3,4}', D: '{1,4}' },
          answer_text: 'A',
          solution_text: '$A \\cap B = \\{2,3\\}$，故选 A。',
          source_pages: [{ page_no: 1, bbox: { x0: 0, y0: 0, x1: 500, y1: 200 } }],
          source_bbox: { x0: 0, y0: 0, x1: 500, y1: 200 },
          figures: [],
          formulas: [],
          binding_score: 0.92,
          binding_detail: { text_sim: 0.95 },
          llm_suggestions: {},
          human_edited_fields: [],
          review_comment: null,
        },
      })
      return
    }

    if (method === 'PATCH') {
      await route.fulfill({
        json: {
          draft_id: 'draft-001',
          version: 2,
          review_status: 'corrected',
          updated_at: '2024-01-02T00:00:00Z',
        },
      })
      return
    }

    await route.continue()
  })

  await page.route(`${BASE}/question-drafts/*/publish`, async (route) => {
    await route.fulfill({
      status: 201,
      json: { question_id: 'q-001', draft_id: 'draft-001', quality_status: 'published' },
    })
  })

  await page.route(`${BASE}/question-drafts/*/metadata-suggestions`, async (route) => {
    await route.fulfill({ json: [] })
  })

  await page.route(`${BASE}/question-drafts/*/ingestion-issues`, async (route) => {
    await route.fulfill({ json: [] })
  })

  await page.route(`${BASE}/questions/search?**`, async (route) => {
    await route.fulfill({
      json: {
        total: 1,
        page: 1,
        page_size: 20,
        items: [
          {
            question_id: 'q-001',
            question_type: 'choice',
            stem_text: drafts[0].stem_text,
            stem_highlight: null,
            answer_text: 'A',
            source_file_id: FILE_ID,
            subject: 'math',
            stage: 'high_school',
            grade: '10',
            license_type: 'self',
            created_at: '2024-01-01T00:00:00Z',
          },
        ],
      },
    })
  })
}

test.beforeEach(async ({ page }) => {
  await mockApi(page)
})

test('home page exposes upload workflow', async ({ page }) => {
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '题库导入与审核中心' })).toBeVisible()
  await expect(page.getByRole('link', { name: '进入 MinerU 解析' })).toBeVisible()
  await expect(page.getByRole('link', { name: '进入审核页' })).toBeVisible()
})

test('review page loads drafts and can edit then publish', async ({ page }) => {
  await page.goto(`/review?file_id=${FILE_ID}`)
  await expect(page.getByText('草稿审核')).toBeVisible()
  await expect(page.getByTestId('draft-card-draft-002')).toBeVisible()

  await page.getByTestId('draft-card-draft-001').click()
  await expect(page.getByRole('heading', { name: '题目 #1' })).toBeVisible()

  await page.getByRole('button', { name: '查看源文档' }).click()
  await expect(page.getByTestId('source-trace-panel')).toBeVisible()
  await expect(page.getByText('源文档定位')).toBeVisible()
  await expect(page.getByText('test.pdf')).toBeVisible()
  await expect(page.getByTestId('source-linked-block')).toContainText('已知集合')

  await page.getByRole('button', { name: '编辑' }).click()
  await page.locator('textarea').first().fill('Updated stem')
  await page.getByRole('button', { name: '保存' }).click()
  await expect(page.getByRole('button', { name: '编辑' })).toBeVisible()

  await page.getByRole('button', { name: '确认入库' }).click()
  await expect(page.getByText('发布成功')).toBeVisible()
})

test('questions page searches and renders results', async ({ page }) => {
  await page.goto('/questions')
  await page.getByPlaceholder('搜索关键词...').fill('集合')
  await page.getByRole('button', { name: '搜索' }).click()

  await expect(page.getByText('共 1 条结果')).toBeVisible()
  await expect(page.getByText('已知集合', { exact: false })).toBeVisible()
  await expect(page.getByText('答案:')).toBeVisible()
})
