// Direct import of the extracted owned import-pipeline helpers: no mock of
// Playwright's test registration, no controller or source fixture. The spec is
// parsed, never imported or executed, so no second owned test is registered.
import fs from 'node:fs'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

import * as helpers from '../e2e/import-pipeline-helpers'

const HELPER = 'tests/e2e/import-pipeline-helpers.ts'
const SPEC = 'tests/e2e/import-pipeline.spec.ts'
const CASE_TITLE = 'real PDF upload reaches reviewed formal paper questions'
const SUITE_TITLE = 'owned import pipeline (Chromium desktop)'

function parse(file: string): ts.SourceFile {
  return ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true)
}

function importsOf(source: ts.SourceFile): ts.ImportDeclaration[] {
  return source.statements.filter(ts.isImportDeclaration)
}

function moduleOf(node: ts.ImportDeclaration): string {
  return ts.isStringLiteral(node.moduleSpecifier) ? node.moduleSpecifier.text : ''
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

function stringArgument(call: ts.CallExpression, index = 0): string | null {
  const argument = call.arguments[index]
  return argument && ts.isStringLiteral(argument) ? argument.text : null
}

describe('extracted import-pipeline helpers', () => {
  it('keeps the fixed origin, failure prefix and UUID contract unchanged', () => {
    expect(helpers.ORIGIN).toBe('http://127.0.0.1:3000')
    expect(helpers.FAILURE).toBe('IMPORT_PIPELINE: ')
    expect(helpers.UUID.source).toBe('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
    expect(helpers.UUID.test('11111111-2222-3333-4444-555555555555')).toBe(true)
    expect(helpers.UUID.test('IMPORT_PIPELINE: controlled')).toBe(false)
  })

  it('exposes every name the extracted spec wires, without the spec registering twice', () => {
    // The import above already proves the module loads outside the Playwright
    // runner: a top-level test() call would throw instead of registering.
    const wired = {
      asItems: helpers.asItems,
      asText: helpers.asText,
      asCount: helpers.asCount,
      formalRow: helpers.formalRow,
      readJson: helpers.readJson,
      postJson: helpers.postJson,
      projectJob: helpers.projectJob,
      projectRetryAccepted: helpers.projectRetryAccepted,
      projectReceipt: helpers.projectReceipt,
      captureApproval: helpers.captureApproval,
      replayBody: helpers.replayBody,
      projectConflict: helpers.projectConflict,
      projectDuplicateReceipt: helpers.projectDuplicateReceipt,
      projectReviewContext: helpers.projectReviewContext,
      projectSkippedJob: helpers.projectSkippedJob,
      matchMaterial: helpers.matchMaterial,
      projectFormalQuestion: helpers.projectFormalQuestion,
      waitForQuestionReview: helpers.waitForQuestionReview,
      waitForEmbeddingFailure: helpers.waitForEmbeddingFailure,
      waitForCandidateApproved: helpers.waitForCandidateApproved,
      approvedCandidateId: helpers.approvedCandidateId,
      needsReview: helpers.needsReview,
      login: helpers.login,
      importDetailProbe: helpers.importDetailProbe,
    }
    for (const [name, value] of Object.entries(wired)) expect(typeof value, name).toBe('function')
  })

  it('imports neither the spec, the controller nor the owned source fixture', () => {
    const modules = importsOf(parse(HELPER)).map(moduleOf)

    expect(modules).toContain('@playwright/test')
    expect(modules).not.toContain('./import-pipeline.spec')
    expect(modules).not.toContain('./control')
    expect(modules).not.toContain('./import-source-fixture')
    // Only the account type is shared with the auth fixture, never its runtime.
    const fixture = importsOf(parse(HELPER)).filter(node => moduleOf(node) === './browser-auth-fixture')
    expect(fixture.length).toBe(1)
    expect(fixture[0].importClause?.isTypeOnly).toBe(true)
  })

  it('takes only expect from Playwright at runtime, never test', () => {
    const playwright = importsOf(parse(HELPER)).find(node => moduleOf(node) === '@playwright/test')
    if (!playwright) throw new Error('Expected the pinned Playwright import')
    const values = (playwright.importClause?.namedBindings
      && ts.isNamedImports(playwright.importClause.namedBindings)
      ? Array.from(playwright.importClause.namedBindings.elements) : [])
      .filter(specifier => !specifier.isTypeOnly)
      .map(specifier => specifier.name.text)

    expect(values).toEqual(['expect'])
  })

  it('registers no Playwright test and performs no business call at module scope', () => {
    // Every call in the module must sit inside a function body; a call in the
    // import/declaration preamble is either a registration or import-time IO.
    const source = parse(HELPER)
    const topLevel = calls(source).filter(call => {
      const owners: ts.Node[] = []
      let current: ts.Node | undefined = call.parent
      while (current) {
        owners.push(current)
        current = current.parent
      }
      return !owners.some(owner => ts.isFunctionLike(owner))
    })

    expect(topLevel.map(calleeText)).toEqual([])
  })
})

describe('extracted spec wiring', () => {
  it('imports only names the helper really exports', () => {
    const declaration = importsOf(parse(SPEC))
      .find(node => moduleOf(node) === './import-pipeline-helpers')
    const bindings = declaration?.importClause?.namedBindings
    if (!bindings || !ts.isNamedImports(bindings)) throw new Error('Expected named helper imports')
    const values = Array.from(bindings.elements)
      .filter(specifier => !specifier.isTypeOnly)
      .map(specifier => specifier.name.text)

    expect(values.length).toBeGreaterThan(20)
    expect(values).not.toContain('test')
    for (const name of values) {
      expect(Object.prototype.hasOwnProperty.call(helpers, name), name).toBe(true)
    }
  })

  it('keeps a single owned case with the original title and suite', () => {
    const source = parse(SPEC)
    const registered = calls(source).filter(call => calleeText(call) === 'test')
    const suites = calls(source).filter(call => calleeText(call) === 'test.describe')

    expect(registered.length).toBe(1)
    expect(stringArgument(registered[0])).toBe(CASE_TITLE)
    expect(suites.length).toBe(1)
    expect(stringArgument(suites[0])).toBe(SUITE_TITLE)
  })

  it('still runs serial without retries and keeps the bounded case timeout', () => {
    const source = parse(SPEC)
    const texts = calls(source).map(calleeText)

    expect(texts).toContain('test.describe.configure')
    const configure = calls(source).find(call => calleeText(call) === 'test.describe.configure')
    expect(configure?.arguments[0]?.getText()).toBe('{ mode: \'serial\', retries: 0 }')
    const timeout = calls(source).find(call => calleeText(call) === 'test.setTimeout')
    expect(timeout?.arguments[0]?.getText()).toBe('180_000')
  })
})
