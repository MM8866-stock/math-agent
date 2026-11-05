// Offline integrity check for the synthetic interview fixtures; no services or models.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const directory = dirname(fileURLToPath(import.meta.url));
const manifest = JSON.parse(readFileSync(join(directory, 'manifest.json'), 'utf8'));
const expected = JSON.parse(readFileSync(join(directory, 'expected.json'), 'utf8'));
assert.equal(manifest.version, 1);
assert.equal(expected.version, 1);
assert.ok(Array.isArray(manifest.samples) && manifest.samples.length > 0);
assert.ok(Array.isArray(expected.samples));
assert.equal(manifest.samples.length, expected.samples.length);
const expectedById = new Map(expected.samples.map((sample) => [sample.id, sample]));
assert.equal(expectedById.size, expected.samples.length, 'duplicate expected sample id');
const seenIds = new Set();
const seenFiles = new Set();
const escapePdf = (text) => text.replaceAll('\\', '\\\\').replaceAll('(', '\\(').replaceAll(')', '\\)');

for (const sample of manifest.samples) {
  assert.ok(typeof sample.id === 'string' && sample.id.length > 0);
  assert.ok(!seenIds.has(sample.id), `duplicate sample id: ${sample.id}`);
  seenIds.add(sample.id);
  assert.ok(typeof sample.file === 'string' && basename(sample.file) === sample.file && sample.file.endsWith('.pdf'));
  assert.ok(!seenFiles.has(sample.file), `duplicate sample file: ${sample.file}`);
  seenFiles.add(sample.file);
  assert.ok(typeof sample.source === 'string' && sample.source.length > 0);
  assert.ok(typeof sample.license === 'string' && sample.license.length > 0);
  const file = readFileSync(join(directory, sample.file));
  assert.ok(file.subarray(0, 5).equals(Buffer.from('%PDF-')), `${sample.id}: invalid PDF header`);
  assert.match(sample.sha256, /^[0-9a-f]{64}$/);
  assert.equal(createHash('sha256').update(file).digest('hex'), sample.sha256, `${sample.id}: SHA-256 mismatch`);
  const groundTruth = expectedById.get(sample.id);
  assert.ok(groundTruth, `${sample.id}: missing expected entry`);
  assert.ok(Array.isArray(groundTruth.questions));
  assert.equal(groundTruth.questions.length, sample.question_count, `${sample.id}: question count mismatch`);
  const questionIds = new Set();
  for (const question of groundTruth.questions) {
    assert.ok(typeof question.id === 'string' && question.id.length > 0 && !questionIds.has(question.id));
    questionIds.add(question.id);
    assert.ok(Number.isInteger(question.page) && question.page >= 1 && question.page <= sample.pages);
    assert.ok(typeof question.stem === 'string' && question.stem.length > 0);
    assert.ok(file.includes(Buffer.from(`(${escapePdf(question.stem)})`)) || file.includes(Buffer.from(escapePdf(question.stem))), `${question.id}: stem absent`);
    for (const [field, label] of [['answer', 'Answer: '], ['explanation', 'Explanation: ']]) {
      assert.ok(question[field] === null || typeof question[field] === 'string');
      if (question[field] !== null) assert.ok(file.includes(Buffer.from(escapePdf(label + question[field]))), `${question.id}: ${field} absent`);
    }
  }
}
console.log(`Verified ${seenIds.size} synthetic PDFs and their annotations; this does not evaluate recognition quality.`);
