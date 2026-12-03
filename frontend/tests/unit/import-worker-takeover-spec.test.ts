// Static contract for the single owned takeover spec. The spec module itself is
// never imported: it is parsed, and its own projection function is extracted
// from the AST and executed in isolation. No Playwright runner, browser,
// server, application port, PostgreSQL, Celery or owned resource is involved.
import fs from 'node:fs'
import { runInNewContext } from 'node:vm'
import ts from 'typescript'
import { beforeAll, describe, expect, it } from 'vitest'

const SPEC = 'tests/e2e/import-worker-takeover.spec.ts'
const HELPERS = 'tests/e2e/import-pipeline-helpers.ts'
const SUITE_TITLE = 'owned import worker takeover (Chromium desktop)'
const CASE_TITLE = 'real PDF import survives an owned worker takeover before review'
const VALID_UUID = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const EXPECTED_MODULES = [
  '../unit/import-detail-expansion',
  './browser-auth-fixture',
  './control',
  './import-pipeline-helpers',
  './import-source-fixture',
  './import-takeover-proof',
  '@playwright/test',
]

function parse(file: string): ts.SourceFile {
  return ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true)
}

function calls(source: ts.SourceFile): ts.CallExpression[] {
  const found: ts.CallExpression[] = []
  const visit = (node: ts.Node): void => {
    if (ts.isCallExpression(node)) found.push(node)
    ts.forEachChild(node, visit)
  }
  visit(source)
  return found
}

function calleeText(call: ts.CallExpression): string {
  return call.expression.getText()
}

function importsOf(source: ts.SourceFile): ts.ImportDeclaration[] {
  return source.statements.filter(ts.isImportDeclaration)
}

function moduleOf(node: ts.ImportDeclaration): string {
  return ts.isStringLiteral(node.moduleSpecifier) ? node.moduleSpecifier.text : ''
}

function stringArgument(call: ts.CallExpression, index = 0): string | null {
  const argument = call.arguments[index]
  return argument && ts.isStringLiteral(argument) ? argument.text : null
}

function propertyNames(source: ts.SourceFile): string[] {
  const names: string[] = []
  const visit = (node: ts.Node): void => {
    if (ts.isPropertyAccessExpression(node)) names.push(node.name.text)
    ts.forEachChild(node, visit)
  }
  visit(source)
  return names
}

function enclosingFunction(node: ts.Node): ts.FunctionLikeDeclaration | null {
  let current: ts.Node | undefined = node.parent
  while (current) {
    if (ts.isFunctionDeclaration(current) || ts.isFunctionExpression(current) || ts.isArrowFunction(current)
        || ts.isMethodDeclaration(current)) return current
    current = current.parent
  }
  return null
}
function findProjection(source: ts.SourceFile): {
  fn: ts.FunctionDeclaration; uuidStatement: ts.VariableStatement; uuidSource: ts.SourceFile
} {
  let fn: ts.FunctionDeclaration | null = null
  for (const statement of source.statements) {
    if (ts.isFunctionDeclaration(statement) && statement.name?.text === 'projectQuestion') fn = statement
  }
  // The spec's projection uses the UUID regex it imports from the shared helpers.
  const uuidSource = parse(HELPERS)
  let uuidStatement: ts.VariableStatement | null = null
  for (const statement of uuidSource.statements) {
    if (!ts.isVariableStatement(statement)) continue
    for (const declaration of statement.declarationList.declarations) {
      if (ts.isIdentifier(declaration.name) && declaration.name.text === 'UUID') uuidStatement = statement
    }
  }
  if (!fn || !uuidStatement) throw new Error('the real spec must define projectQuestion and import UUID')
  return { fn, uuidStatement, uuidSource }
}

describe('single owned takeover case', () => {
  it('registers one serial case without retries and with the bounded timeout', () => {
    const source = parse(SPEC)
    const all = calls(source)
    const registered = all.filter(call => calleeText(call) === 'test')
    const suites = all.filter(call => calleeText(call) === 'test.describe')

    expect(registered).toHaveLength(1)
    expect(stringArgument(registered[0])).toBe(CASE_TITLE)
    expect(suites).toHaveLength(1)
    expect(stringArgument(suites[0])).toBe(SUITE_TITLE)

    const configure = all.find(call => calleeText(call) === 'test.describe.configure')
    expect(configure?.arguments[0]?.getText()).toBe("{ mode: 'serial', retries: 0 }")
    const timeout = all.find(call => calleeText(call) === 'test.setTimeout')
    expect(timeout?.arguments[0]?.getText()).toBe('180_000')
  })

  it('stays desktop-Chromium only', () => {
    const skip = calls(parse(SPEC)).find(call => calleeText(call) === 'test.skip')
    expect(skip).toBeDefined()
    expect(skip?.arguments[0]?.getText()).toContain('browserName')
    expect(stringArgument(skip as ts.CallExpression, 1) ?? '').toContain('Chromium')
  })
})

describe('real transport only', () => {
  it('imports only the controlled runtime and pure helpers, never another spec', () => {
    const modules = importsOf(parse(SPEC)).map(moduleOf)
    expect([...modules].sort()).toEqual([...EXPECTED_MODULES].sort())
    expect(modules.some(module => module.endsWith('.spec') || module.includes('.spec'))).toBe(false)
    expect(modules).not.toContain('./import-pipeline.spec')
  })

  it('takes both expect and test from Playwright, and no other runtime value', () => {
    const playwright = importsOf(parse(SPEC)).find(node => moduleOf(node) === '@playwright/test')
    if (!playwright) throw new Error('Expected the pinned Playwright import')
    const bindings = playwright.importClause?.namedBindings
    if (!bindings || !ts.isNamedImports(bindings)) throw new Error('Expected named Playwright imports')
    const values = Array.from(bindings.elements)
      .filter(specifier => !specifier.isTypeOnly)
      .map(specifier => specifier.name.text)
    expect(values.sort()).toEqual(['expect', 'test'])
  })

  it('contains no route/session/API forgery or direct database, expiry or release control', () => {
    const source = parse(SPEC)
    const forbiddenCallees = new Set([
      'fetch', 'page.route', 'context.route', 'route.fulfill', 'route.abort',
      'page.evaluate', 'page.evaluateHandle', 'page.addInitScript',
      'context.addCookies', 'context.setCookies', 'context.setExtraHTTPHeaders',
      'context.request.post', 'request.post',
    ])
    const used = calls(source).map(calleeText)
    for (const callee of used) expect(forbiddenCallees.has(callee), callee).toBe(false)

    const forbiddenProperties = new Set([
      'route', 'addCookies', 'setCookies', 'setExtraHTTPHeaders', 'evaluate', 'evaluateHandle',
      'addInitScript', 'expiry', 'reconcile', 'release', 'lease', 'dispatch',
    ])
    for (const name of propertyNames(source)) expect(forbiddenProperties.has(name), name).toBe(false)
  })
})

describe('real API reads', () => {
  const source = parse(SPEC)
  const reads = calls(source).filter(call => calleeText(call) === 'readJson')
  const paths = reads.map(call => call.arguments[1]?.getText() ?? '')

  it('reads only the real /api/v1 surface over GET', () => {
    expect(reads.length).toBeGreaterThanOrEqual(6)
    for (const text of paths) {
      const literal = text.startsWith('`') ? text.slice(1, -1) : text.replace(/^['"]|['"]$/g, '')
      expect(literal.startsWith('/api/v1/'), text).toBe(true)
      // /questions has no paper_id filter; the spec must not pretend it does.
      expect(literal).not.toContain('paper_id')
    }
  })

  it('checks candidates and both question reads, then re-reads them', () => {
    const candidates = paths.filter(text => text.includes('/candidates'))
    expect(candidates.length).toBeGreaterThanOrEqual(2)
    const paperQuestions = paths.filter(text => text.includes('/papers/') && text.includes('/questions'))
    expect(paperQuestions.length).toBeGreaterThanOrEqual(2)
    const singleQuestions = paths.filter(text => text.startsWith('`/api/v1/questions/'))
    expect(singleQuestions.length).toBeGreaterThanOrEqual(2)
  })

  it('projects only validated question scalars and never reads raw body fields in assertions', () => {
    const names = propertyNames(source)
    // Relation ids are a worker PostgreSQL observation; the API has no such field.
    for (const absent of ['paper_question_id', 'paperQuestionId', 'relation_id', 'relationId', 'paper_id']) {
      expect(names, absent).not.toContain(absent)
    }
    // The un-narrowed `question.body?.field` syntax must be gone from assertions.
    const raw: string[] = []
    const visit = (node: ts.Node): void => {
      if (ts.isPropertyAccessExpression(node) && node.expression.getText().startsWith('question.body')) {
        raw.push(node.getText())
      }
      ts.forEachChild(node, visit)
    }
    visit(source)
    expect(raw).toEqual([])

    const { fn, uuidStatement, uuidSource } = findProjection(source)
    const exported = ts.getModifiers(fn)?.some(modifier => modifier.kind === ts.SyntaxKind.ExportKeyword) ?? false
    expect(exported).toBe(false)
    // The imported UUID is the shared helpers regex, not a private copy.
    expect(uuidStatement.getText(uuidSource)).toMatch(/^export const UUID = \/\^\[0-9a-f\]\{8\}/)
    const helperImports = source.statements.filter((statement): statement is ts.ImportDeclaration =>
      ts.isImportDeclaration(statement)
      && ts.isStringLiteral(statement.moduleSpecifier)
      && statement.moduleSpecifier.text === './import-pipeline-helpers')
    expect(helperImports).toHaveLength(1)
    const uuidImport = helperImports[0].importClause?.namedBindings
    expect(uuidImport && ts.isNamedImports(uuidImport)
      && uuidImport.elements.some(element => element.name.text === 'UUID')).toBe(true)

    // Exactly the three documented response fields are read inside the projection.
    const fields = new Set<string>()
    const collect = (node: ts.Node): void => {
      if (ts.isPropertyAccessExpression(node) && node.expression.getText() === 'body') {
        fields.add(node.name.text)
      }
      ts.forEachChild(node, collect)
    }
    collect(fn)
    expect([...fields].sort()).toEqual(['id', 'paper_count', 'version'])

    const text = source.getFullText()
    expect(text).toContain('UUID.test(id)')
    expect(text).toContain('Number.isInteger(paperCount)')
    expect(text).toContain('paperCount >= 0')
    expect(text).toContain('Number.isInteger(version)')
    expect(text).toContain('version >= 1')

    const projectedCalls = calls(source).filter(call => calleeText(call) === 'projectQuestion'
      && call.arguments[0]?.getText() === 'question.body')
    expect(projectedCalls).toHaveLength(2)
    const occurrences = (needle: string): number => text.split(needle).length - 1
    expect(occurrences('projected.id).toBe(questionId)')).toBe(2)
    expect(occurrences('projected.paperCount).toBe(1)')).toBe(2)
    expect(occurrences('projected.version).toBe(questionVersions[index])')).toBe(1)
    // The version guard and the repeat-read conservation remain in place.
    expect(text).toContain('Number.isInteger(version) || version < 1')
  })
})

describe('takeover before review, formal only after approval', () => {
  it('orders takeover evidence, the rendered approval, then formal evidence', () => {
    const text = parse(SPEC).getFullText()
    const takeoverAt = text.indexOf("waitForTakeover('takeover_complete')")
    const approveAt = text.indexOf("'通过并保存'")
    const formalAt = text.indexOf("waitForTakeover('formal_complete')")

    expect(takeoverAt).toBeGreaterThan(0)
    expect(approveAt).toBeGreaterThan(takeoverAt)
    expect(formalAt).toBeGreaterThan(approveAt)
  })

  it('reads evidence only through the bounded polling helper', () => {
    const source = parse(SPEC)
    const direct = calls(source).filter(call => calleeText(call) === 'readImportTakeover')
    expect(direct.length).toBeGreaterThan(0)
    for (const call of direct) {
      const owner = enclosingFunction(call)
      if (!owner || !ts.isFunctionDeclaration(owner) || owner.name?.text !== 'waitForTakeover') {
        throw new Error('Takeover evidence must be read through the bounded polling helper')
      }
    }
    const text = source.getFullText()
    expect(text).toContain('EVIDENCE_DEADLINE_MS = 60_000')
    expect(text).toContain('Date.now() < deadline')
  })
})

describe('projectQuestion executed from the real spec AST', () => {
  type Projected = { id: string; paperCount: number | null; version: number | null }
  let projectQuestion: (value: unknown) => Projected

  beforeAll(() => {
    const source = parse(SPEC)
    const { fn, uuidStatement, uuidSource } = findProjection(source)
    const composed = `${uuidStatement.getText(uuidSource)}\n${fn.getText(source)}\nexport { projectQuestion }\n`
    const compiled = ts.transpileModule(composed, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
    }).outputText
    const exported: { projectQuestion?: (value: unknown) => Projected } = {}
    runInNewContext(compiled, { exports: exported }, { filename: SPEC, timeout: 1000 })
    if (typeof exported.projectQuestion !== 'function') throw new Error('Expected the real spec projection')
    projectQuestion = exported.projectQuestion
    // The executed function is the spec's own text, not a local reimplementation.
    expect(projectQuestion.toString()).toContain('UUID.test')
  })

  it('keeps a valid id, a non-negative integer count and a positive integer version verbatim', () => {
    expect(projectQuestion({ id: VALID_UUID, paper_count: 1, version: 3 }))
      .toEqual({ id: VALID_UUID, paperCount: 1, version: 3 })
    expect(projectQuestion({ id: VALID_UUID, paper_count: 0, version: 1 }))
      .toEqual({ id: VALID_UUID, paperCount: 0, version: 1 })
  })

  it.each([
    ['null', null],
    ['array', [VALID_UUID]],
    ['string', 'question'],
    ['number', 1],
    ['boolean', true],
  ])('returns fixed empty scalars for a %s body', (_label, value) => {
    expect(projectQuestion(value)).toEqual({ id: '', paperCount: null, version: null })
  })

  it.each([
    ['not a uuid', 'not-a-uuid'],
    ['uppercase uuid', 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'],
    ['missing dash', 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaa'],
    ['number id', 42],
    ['private sentinel', 'STUB_PRIVATE_VALUE'],
  ])('never passes through a %s id', (_label, id) => {
    const projected = projectQuestion({ id, paper_count: 1, version: 2 })
    expect(projected.id).toBe('')
    expect(JSON.stringify(projected)).not.toContain('STUB_PRIVATE_VALUE')
    expect(Object.keys(projected).sort()).toEqual(['id', 'paperCount', 'version'])
  })

  it('keeps any canonical UUID shape the shared helpers accept', () => {
    // The imported helpers regex is version-agnostic, so v1 and variant 7 pass.
    for (const id of ['aaaaaaaa-aaaa-1aaa-8aaa-aaaaaaaaaaaa', 'aaaaaaaa-aaaa-4aaa-7aaa-aaaaaaaaaaaa']) {
      expect(projectQuestion({ id, paper_count: 1, version: 2 }).id).toBe(id)
    }
  })

  it.each([
    ['string', '1'],
    ['fraction', 1.5],
    ['negative', -1],
    ['boolean', true],
    ['null', null],
    ['object', { value: 1 }],
  ])('maps a %s paper_count to null', (_label, paperCount) => {
    expect(projectQuestion({ id: VALID_UUID, paper_count: paperCount, version: 2 }).paperCount).toBeNull()
  })

  it.each([
    ['string', '3'],
    ['zero', 0],
    ['negative', -2],
    ['fraction', 2.5],
    ['boolean', true],
    ['null', null],
  ])('maps a %s version to null', (_label, version) => {
    expect(projectQuestion({ id: VALID_UUID, paper_count: 1, version }).version).toBeNull()
  })

  it('drops extra secret fields and emits only fixed safe scalars', () => {
    const projected = projectQuestion({ id: VALID_UUID, paper_count: 1, version: 2,
      secret: 'STUB_PRIVATE_VALUE', error: 'STUB_PRIVATE_VALUE', nested: { secret: 'STUB_PRIVATE_VALUE' } })
    expect(projected).toEqual({ id: VALID_UUID, paperCount: 1, version: 2 })
    expect(JSON.stringify(projected)).not.toContain('STUB_PRIVATE_VALUE')
    expect(Object.keys(projected).sort()).toEqual(['id', 'paperCount', 'version'])
  })
})
