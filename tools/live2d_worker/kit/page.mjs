// 打开 pack.py 打包的网页，供 poses.mjs 和 render.mjs 用。
// 沙箱里用 CHROME 指定无头浏览器，用 LIVE2D_MODULES 指定 node_modules 的位置。
import { createRequire } from 'node:module'
import { resolve } from 'node:path'
import { pathToFileURL } from 'node:url'

const { chromium } = createRequire(resolve(process.env.LIVE2D_MODULES || '/opt/live2d-worker/node_modules', 'x.js'))('playwright-core')

export async function openPage(file, pixelRatio = 1) {
  const browser = await chromium.launch({
    executablePath: process.env.CHROME || '/usr/bin/google-chrome',
    args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'],
  })
  const page = await browser.newPage({ viewport: { width: 1600, height: 1400 }, deviceScaleFactor: pixelRatio })
  const errors = []
  page.on('pageerror', (error) => errors.push(String(error)))
  page.on('console', (message) => message.type() === 'error' && errors.push(message.text()))
  await page.goto(pathToFileURL(resolve(file)).href)
  await page.waitForFunction(() => window.__ready === true, null, { timeout: 60000 })
  return { browser, page, errors }
}

export function readOptions(values, defaults) {
  const options = { ...defaults }
  for (let i = 0; i < values.length; i += 2) {
    const key = values[i].replace(/^--/, '')
    options[key] = typeof defaults[key] === 'number' ? Number(values[i + 1]) : values[i + 1]
  }
  return options
}
