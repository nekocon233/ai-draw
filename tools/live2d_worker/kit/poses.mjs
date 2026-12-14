// 一次渲染很多个画面，拼成一张图。自查用，比一张张截快得多。
// 用法：node kit/poses.mjs <成品目录> <输出.png> '<JSON 数组>' [--cols 4] [--cell 420] [--bg '#ff00ff'] [--box 左,上,右,下]
//   数组里：数字 = 动作的第几秒；对象 = 静止骨架上的姿势，例如 {"faceX":[12],"eyeL":[0.5]}（头发按静止位置摆好）
//   --box 是角色坐标，用来放大脸或某个接缝。先跑过 kit/pack.py 才有网页。
import { readFileSync, writeFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { openPage, readOptions } from './page.mjs'

const [folder, output, list, ...rest] = process.argv.slice(2)
const options = readOptions(rest, { cols: 4, cell: 420, bg: '#f4f1ea', box: '' })
const { stage } = JSON.parse(readFileSync(resolve(folder, 'character.json'), 'utf8'))
const { browser, page, errors } = await openPage(resolve(folder, 'idle.html'))

const url = await page.evaluate(([poses, options, stage]) => {
  const canvas = document.getElementById('stage')
  const player = window.__player
  player.setPixelRatio(2)
  const k = canvas.width / stage[2]
  const box = options.box ? options.box.split(',').map(Number) : [stage[0], stage[1], stage[0] + stage[2], stage[1] + stage[3]]
  const from = [(box[0] - stage[0]) * k, (box[1] - stage[1]) * k, (box[2] - box[0]) * k, (box[3] - box[1]) * k]
  const cols = Math.min(options.cols, poses.length), width = options.cell, height = Math.round(width * from[3] / from[2])
  const sheet = document.createElement('canvas')
  sheet.width = cols * (width + 6)
  sheet.height = Math.ceil(poses.length / cols) * (height + 26)
  const context = sheet.getContext('2d')
  context.fillStyle = '#20222b'
  context.fillRect(0, 0, sheet.width, sheet.height)
  context.font = '15px sans-serif'
  context.imageSmoothingQuality = 'high'
  poses.forEach((pose, index) => {
    if (typeof pose === 'number') player.seek(pose)
    else player.pose(pose, { springs: true })
    const x = index % cols * (width + 6), y = Math.floor(index / cols) * (height + 26)
    context.fillStyle = options.bg
    context.fillRect(x, y + 22, width, height)
    context.drawImage(canvas, ...from, x, y + 22, width, height)
    context.fillStyle = '#e8e8f0'
    context.fillText((typeof pose === 'number' ? `${pose.toFixed(2)} s` : JSON.stringify(pose)).slice(0, Math.floor(width / 8)), x + 4, y + 16)
  })
  return sheet.toDataURL('image/png')
}, [JSON.parse(list), options, stage])

writeFileSync(resolve(output), Buffer.from(url.split(',')[1], 'base64'))
console.log(JSON.stringify({ ok: !errors.length, output, errors }))
await browser.close()
