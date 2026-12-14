// 把打包好的网页取成图片或数据。画布直接读，透明度是准的。
//   node kit/render.mjs still  页面.html 输出.png [--bg '#ffffff'] [--t 0]
//   node kit/render.mjs frames 页面.html 输出目录 --fps 24 --duration 10
//   node kit/render.mjs probe  页面.html 输出.json --fps 60 --duration 10     每个部件随时间的位置
//   node kit/render.mjs bench  页面.html -        --duration 10               每帧脚本耗时
import { mkdirSync, writeFileSync } from 'node:fs'
import { join, resolve } from 'node:path'
import { openPage, readOptions } from './page.mjs'

const [mode, input, output, ...rest] = process.argv.slice(2)
const options = readOptions(rest, { t: 0, fps: 24, duration: 2, bg: '' })
const { browser, page, errors } = await openPage(input)

// 在同一个任务里画完就读，不依赖 preserveDrawingBuffer
const grab = async (time) => {
  const url = await page.evaluate(([time, background]) => {
    const stage = document.getElementById('stage')
    window.__player.seek(time)
    const copy = document.createElement('canvas')
    copy.width = stage.width
    copy.height = stage.height
    const context = copy.getContext('2d')
    if (background) {
      context.fillStyle = background
      context.fillRect(0, 0, copy.width, copy.height)
    }
    context.drawImage(stage, 0, 0)
    return copy.toDataURL('image/png')
  }, [time, options.bg])
  return Buffer.from(url.split(',')[1], 'base64')
}

const result = {}
const count = Math.round(options.fps * options.duration)
if (mode === 'still') {
  writeFileSync(resolve(output), await grab(options.t))
} else if (mode === 'frames') {
  mkdirSync(resolve(output), { recursive: true })
  for (let i = 0; i < count; i++) writeFileSync(join(resolve(output), `f${String(i).padStart(4, '0')}.png`), await grab(i / options.fps))
  result.frames = count
} else if (mode === 'probe') {
  const rows = await page.evaluate(([count, fps]) => Array.from({ length: count + 1 }, (_, i) => window.__player.probe(i / fps)), [count, options.fps])
  writeFileSync(resolve(output), JSON.stringify(rows))
} else if (mode === 'bench') {
  result.milliseconds = await page.evaluate((duration) => {
    for (let i = 0; i < 30; i++) window.__player.seek(i / 24 % duration)
    const start = performance.now()
    for (let i = 0; i < 150; i++) window.__player.seek(i / 24 % duration)
    return Number(((performance.now() - start) / 150).toFixed(2))
  }, options.duration)
} else {
  errors.push(`不认识的模式 ${mode}`)
}
console.log(JSON.stringify({ ok: !errors.length, ...result, errors }))
await browser.close()
process.exitCode = errors.length ? 1 : 0
