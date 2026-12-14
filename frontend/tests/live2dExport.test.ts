import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import test from 'node:test';
import { frameTimes, outputSize, overLimit, sheetLayout } from '../src/features/live2d/exportPlan.ts';
import { crc32, textBytes, zipStore } from '../src/features/live2d/zip.ts';

test('a loop leaves out its last frame and spreads the rest evenly', () => {
  const loop = frameTimes({ frames: 240, fps: 24, loop: true }, 30);
  assert.equal(loop.length, 300);
  assert.equal(loop[0], 0);
  assert.ok(Math.abs(loop[299] - 299 / 30) < 1e-9);
  const odd = frameTimes({ frames: 25, fps: 24, loop: true }, 10); // 1.04 秒除不尽
  assert.equal(odd.length, 10);
  assert.ok(Math.abs(odd[9] + odd[1] - 25 / 24) < 1e-9);
  const once = frameTimes({ frames: 48, fps: 24, loop: false }, 10);
  assert.deepEqual([once.length, once[0], once.at(-1)], [21, 0, 2]);
});

test('sheets avoid blank cells and stay within common texture sizes', () => {
  assert.deepEqual(sheetLayout(120, 300, 350), { columns: 12, rows: 10, width: 3600, height: 3500, blanks: 0 });
  const prime = sheetLayout(13, 100, 100);
  assert.ok(prime.blanks <= 2 || prime.rows === 1);
  for (const frames of [1, 7, 60, 97, 240]) {
    const { columns, rows, blanks } = sheetLayout(frames, 220, 260);
    assert.equal(Math.ceil(frames / rows), columns, '后端按行数算列数，两边要一致');
    assert.equal(columns * rows - frames, blanks);
    assert.ok(blanks < columns);
  }
  assert.ok(Math.max(sheetLayout(240, 480, 560).width, sheetLayout(240, 480, 560).height) <= 16384);
});

test('output sizes are even and limits explain themselves', () => {
  assert.deepEqual(outputSize([0, 0, 333, 501], .5), { width: 166, height: 250 });
  assert.equal(overLimit('gif', 200, { width: 480, height: 560 }), null);
  assert.match(overLimit('mp4', 1200, { width: 480, height: 560 }) ?? '', /最多 900 帧/);
  assert.match(overLimit('apng', 600, { width: 1920, height: 2240 }) ?? '', /缩小尺寸/);
});

test('the archive opens with ordinary tools and keeps Chinese names', () => {
  assert.equal(crc32(textBytes('123456789')), 0xcbf43926);
  const folder = mkdtempSync(join(tmpdir(), 'l2d-zip-')), file = join(folder, 'a.zip');
  try {
    writeFileSync(file, zipStore([{ name: '说明.txt', data: textBytes('你好') }, { name: 'textures/a.png', data: Uint8Array.from({ length: 70000 }, (_, i) => i & 255) }, { name: 'empty.json', data: new Uint8Array() }], new Date(2026, 11, 14, 5, 30, 8)));
    const listed = execFileSync('python3', ['-c', 'import sys, zipfile\nz = zipfile.ZipFile(sys.argv[1])\nprint(z.testzip(), [(i.filename, i.file_size, i.date_time) for i in z.infolist()], z.read("说明.txt").decode())', file], { encoding: 'utf8' });
    assert.equal(listed.trim(), "None [('说明.txt', 6, (2026, 12, 14, 5, 30, 8)), ('textures/a.png', 70000, (2026, 12, 14, 5, 30, 8)), ('empty.json', 0, (2026, 12, 14, 5, 30, 8))] 你好");
  } finally { rmSync(folder, { recursive: true, force: true }); }
});
