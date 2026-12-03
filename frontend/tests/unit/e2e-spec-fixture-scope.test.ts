// Uses pinned Playwright's real FixturePool plus a TypeScript AST of the spec.
// No Playwright CLI/config load, test execution, browser, server or owned round.
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import { getByRole, within } from '@testing-library/react'
import ts from 'typescript'
import { expect, it } from 'vitest'

it('scopes declared login feedback to its form rather than the Next route announcer', () => {
  // Semantic DOM fixture, not the real application or browser authorization.
  const container = document.createElement('div')
  container.innerHTML = '<form><p role="alert">用户名或密码错误</p></form><div role="alert" id="__next-route-announcer__"></div>'
  expect(() => getByRole(container, 'alert')).toThrow(/multiple elements/i)
  const form = container.querySelector('form')
  if (!form) throw new Error('Expected explicit form fixture')
  expect(within(form).getByRole('alert')).toHaveTextContent('用户名或密码错误')
  const source = ts.createSourceFile('browser-auth.spec.ts',
    fs.readFileSync('tests/e2e/browser-auth.spec.ts', 'utf8'), ts.ScriptTarget.Latest, true)
  const hosts: ts.Expression[] = []
  function visit(node: ts.Node): void {
    if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(node.expression)
        && node.expression.name.text === 'getByRole') {
      const first = node.arguments[0]
      if (first && ts.isStringLiteral(first) && first.text === 'alert') hosts.push(node.expression.expression)
    }
    ts.forEachChild(node, visit)
  }
  visit(source)
  expect(hosts.length).toBeGreaterThan(0)
  for (const host of hosts) {
    if (!ts.isCallExpression(host) || !ts.isPropertyAccessExpression(host.expression)) {
      throw new Error('Declared feedback locator must start at an explicit form')
    }
    expect(host.expression.name.text).toBe('locator')
    const first = host.arguments[0]
    if (!first || !ts.isStringLiteral(first)) throw new Error('Expected fixed form selector')
    expect(first.text).toBe('form')
  }
})

it('keeps worker-scoped privacy options at file scope while the suite remains serial', () => {
  const program = String.raw`
    const assert = require('node:assert/strict');
    const path = require('node:path');
    const net = require('node:net');
    const denied = () => { throw new Error('No network or child process in fixture-scope check') };
    net.connect = net.createConnection = net.Server.prototype.listen = denied;
    const child = require('node:child_process');
    child.spawn = child.spawnSync = child.exec = child.execFile = child.execFileSync = denied;
    assert.equal(require('./node_modules/playwright/package.json').version, '1.60.0');
    const { FixturePool } = require(path.resolve('node_modules/playwright/lib/common/index.js')).fixtures;
    const ts = require('typescript');
    const fs = require('node:fs');
    const file = path.resolve('tests/e2e/browser-auth.spec.ts');
    const source = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true);
    const errors = [];
    const location = { file, line: 1, column: 1 };
    const workers = ['trace', 'video', 'screenshot'];
    const base = new FixturePool([{ fixtures: Object.fromEntries(workers.map(name =>
      [name, ['off', { scope: 'worker', option: true }]])), location }], error => errors.push(error));
    const topLevelPrivacy = {};
    function visit(node, nested) {
      const call = ts.isCallExpression(node) ? node.expression.getText(source) : '';
      const inside = nested || call === 'test.describe';
      if (call === 'test.use') {
        const config = node.arguments[0];
        assert(ts.isObjectLiteralExpression(config));
        const fixtures = {};
        for (const property of config.properties) {
          if (!ts.isPropertyAssignment(property)) continue;
          const name = property.name.getText(source);
          if (!workers.includes(name)) continue;
          assert(ts.isStringLiteral(property.initializer));
          fixtures[name] = property.initializer.text;
          if (!nested) topLevelPrivacy[name] = fixtures[name];
        }
        new FixturePool([{ fixtures, location }], error => errors.push(error), base, nested);
      }
      ts.forEachChild(node, value => visit(value, inside));
    }
    visit(source, false);
    assert.equal(errors.length, 0, 'Worker privacy options cannot be used inside describe');
    assert.deepEqual(topLevelPrivacy, { trace: 'off', video: 'off', screenshot: 'off' });
    process.stdout.write('pinned-fixture-scope-ok');
  `
  const result = spawnSync(process.execPath, ['-e', program], {
    cwd: process.cwd(), encoding: 'utf8', timeout: 10_000,
  })
  expect(result.status, result.stderr).toBe(0)
  expect(result.stdout).toBe('pinned-fixture-scope-ok')
})
