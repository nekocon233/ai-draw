/* 二维贴图骨架播放引擎。Live2D Studio、导出的网页和 AI 制作任务用的都是这一份文件，不依赖任何库。
 *
 *   const player = await MeshPlayer.create(canvas, character, action, sources, options);
 *   player.seek(秒);  player.pose({ 通道: [数值] });  player.probe(秒);
 *
 * 坐标都是角色坐标（原图的像素），x 向右、y 向下，角度顺时针为正。数据格式见 docs/live2d_format.md。
 * 有 WebGL2 时用显卡画；没有时自动改用软件绘制，变形计算是同一套。 */
(function (global) {
  'use strict';

  // ------------------------------------------------------------------ 数学
  const RAD = Math.PI / 180;
  const IDENTITY = [1, 0, 0, 1, 0, 0];
  const clamp = x => Math.max(0, Math.min(1, x));
  const smooth = t => t * t * (3 - 2 * t);
  const lerp = (x, y, t) => x + (y - x) * t;
  const distance = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1]);
  const apply = (m, p) => [m[0] * p[0] + m[2] * p[1] + m[4], m[1] * p[0] + m[3] * p[1] + m[5]];

  function multiply(a, b) {
    return [
      a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
      a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
      a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5],
    ];
  }

  /** 把点 o 移到 p，并绕它旋转、缩放。 */
  function pin(o, p, deg, sx = 1, sy = 1) {
    const c = Math.cos(deg * RAD), s = Math.sin(deg * RAD);
    return [c * sx, s * sx, -s * sy, c * sy, p[0] - o[0] * c * sx + o[1] * s * sy, p[1] - o[0] * s * sx - o[1] * c * sy];
  }

  /** 把线段 a→b 拉到 p→q：沿长度方向伸缩，宽度不变。 */
  function span(a, b, p, q, width = 1) {
    const d = distance(a, b), l = distance(p, q) || .0001, angle = Math.atan2(b[1] - a[1], b[0] - a[0]) / RAD;
    return multiply(pin(a, p, Math.atan2(q[1] - p[1], q[0] - p[0]) / RAD, l / d, width), pin(a, a, -angle));
  }

  function curve(xs, ys, x) {
    let i = 1;
    while (i < xs.length - 1 && xs[i] < x) i++;
    return lerp(ys[i - 1], ys[i], clamp((x - xs[i - 1]) / (xs[i] - xs[i - 1])));
  }

  // ------------------------------------------------------------------ 动作
  /** 这个关键帧在 side 那一侧（in 是进来的一段，out 是出去的一段）标了缓动。 */
  const eased = (ease, frame, side) => ease.some(([at, mode]) => at === frame && (mode === side || mode === 'both'));

  /** 关键帧用单调 Hermite 插值，平台和局部极值的切线为零。
   *  ease 是这个通道的缓动标记 [[帧, 'in' | 'out' | 'both'], …]：缓入的关键帧，进来的那一段到它时速度为零；缓出的，出去的那一段从它起步时速度为零。 */
  function sample(rows, f, ease) {
    let i = 0;
    while (i < rows.length - 2 && rows[i + 1][0] <= f) i++;
    const b = rows[i], c = rows[i + 1] || b, a = rows[i - 1] || b, d = rows[i + 2] || c;
    const w = c[0] - b[0] || 1, t = clamp((f - b[0]) / w);
    const slope = (a, b, c, j) => {
      const x = (b[j] - a[j]) / (b[0] - a[0] || 1), y = (c[j] - b[j]) / (c[0] - b[0] || 1);
      return x * y > 0 ? 2 * x * y / (x + y) : 0;
    };
    const start = !(ease && eased(ease, b[0], 'out')), end = !(ease && eased(ease, c[0], 'in'));
    const v = [];
    for (let j = 1; j < b.length; j++) {
      v.push(lerp(b[j], c[j], smooth(t)) + w * t * (1 - t) * ((1 - t) * (start ? slope(a, b, c, j) : 0) - t * (end ? slope(b, c, d, j) : 0)));
    }
    return v;
  }

  /** 某一帧所有通道的数值。通道是关键帧表，或者几条整圈的正弦波。 */
  function evaluate(action, f) {
    const values = {};
    for (const [k, channel] of Object.entries(action.channels)) {
      if (Array.isArray(channel)) values[k] = sample(channel, f, action.ease?.[k]);
      else {
        const t = 2 * Math.PI * f / action.frames;
        values[k] = channel.waves.map(terms => terms.reduce((s, [amp, cycles, phase = 0, delay = 0]) => {
          const u = phase * RAD - 2 * Math.PI * delay * cycles / action.frames;
          return s + amp * (Math.sin(t * cycles + u) - Math.sin(u));
        }, 0));
      }
    }
    return values;
  }

  // ------------------------------------------------------------------ 骨架
  /** 绑定表达式：数字、通道名、[通道, 分量, 倍率]，或者几个这样的表达式相加。 */
  function read(p, k) {
    if (typeof k === 'number') return k;
    if (typeof k === 'string') return p[k]?.[0] || 0;
    if (!k) return 0;
    if (Array.isArray(k[0])) return k.reduce((x, y) => x + read(p, y), 0);
    return (p[k[0]]?.[k[1] || 0] || 0) * (k[2] ?? 1);
  }
  const readAll = (p, k) => typeof k === 'string' ? (p[k] || []) : (k || []).map(v => read(p, v));

  /** 每根骨头在这个姿势下的矩阵。 */
  function solve(rig, values) {
    const m = {};
    values = { ...values };
    for (const r of rig.responses || []) values[r.id] = sample(r.keys, read(values, r.driver));
    for (const b of rig.bones) {
      const o = b.at, P = m[b.parent] || IDENTITY, v = readAll(values, b.control), id = b.id;
      switch (b.kind) {
        case 'span': m[id] = span(o, b.to, apply(P, o), apply(m[b.end], b.to)); break;
        case 'ik': {
          // 双段逆运动学：上段由 id 取用，下段由 second 取用。接近伸直时平滑过渡，避免肘部突跳。
          const h = b.hinge, e = b.to, a = apply(P, o), g = apply(m[b.end], e);
          const L = distance(a, g) || .001, l = distance(o, h), r = distance(h, e);
          const sign = Math.sign((e[0] - o[0]) * (h[1] - o[1]) - (e[1] - o[1]) * (h[0] - o[0]));
          const c = clamp((L * L + l * l - r * r) / (2 * L * L));
          const along = lerp(c, l / (l + r), smooth(clamp((L / (l + r) - .93) / .1)));
          const dx = (g[0] - a[0]) / L, dy = (g[1] - a[1]) / L;
          const rise = Math.max(0, l * l - (c * L) ** 2);
          const k = sign * (Math.sqrt(rise) + (v[0] || 0));
          const j = [a[0] + along * L * dx - k * dy, a[1] + along * L * dy + k * dx];
          m[id] = span(o, h, a, j);
          m[b.second] = span(h, e, j, g);
          break;
        }
        case 'orient': {
          const a = apply(P, o), angle = Math.atan2(P[1], P[0]) / RAD;
          m[id] = pin(o, [a[0] + (v[0] || 0), a[1] + (v[1] || 0)], angle + (v[2] || 0), 1 + (v[3] || 0), 1 + (v[4] || 0));
          break;
        }
        case 'local': m[id] = multiply(P, pin(o, [o[0] + (v[0] || 0), o[1] + (v[1] || 0)], v[2] || 0, 1 + (v[3] || 0), 1 + (v[4] || 0))); break;
        default: {
          const p = apply(P, o);
          m[id] = pin(o, [p[0] + (v[0] || 0), p[1] + (v[1] || 0)], v[2] || 0, 1 + (v[3] || 0), 1 + (v[4] || 0));
          break;
        }
      }
    }
    return m;
  }

  // ------------------------------------------------------------------ 伪 3D
  function angles(rig, p) {
    const out = {};
    for (const [name, s] of Object.entries(rig.volumes || {})) {
      const x = RAD * read(p, s.yaw), y = RAD * read(p, s.pitch);
      out[name] = [...s.center, Math.sin(x), Math.cos(x) - 1, -Math.sin(y), Math.cos(y) - 1];
    }
    return out;
  }

  /** 椭球的前向深度在绑定空间求取，俯仰和左右转动共享。 */
  function surface(rig, a, x, y) {
    if (!a.volume) return 0;
    const [h, k, r = 1, t = 1] = rig.volumes[a.volume].center;
    const [base, bump, lo, hi, bias = 0] = a.depth;
    const d = ((x - h) / r) ** 2 + ((y - k) / t) ** 2;
    const z = base + bump * Math.sqrt(Math.max(.06, 1 - .77 * d));
    return lo === undefined ? z : lerp(bias, z, smooth(clamp((y - lo) / (hi - lo))));
  }

  /** 转到远侧的薄片绕向曲面侧方，根部逐渐过渡。 */
  function wrap(a, y) {
    if (!a.wrap) return 0;
    const [, amount, lo, hi] = a.wrap;
    return amount * smooth(clamp((y - lo) / (hi - lo)));
  }
  const retreat = (a, q) => a.wrap ? Math.max(0, a.wrap[0] * q[4]) : 0;

  function projection(q, z, x, y, v = 1) {
    if (!q) return [x, y];
    const dx = x - q[0], dy = y - q[1];
    return [x + dx * q[5] + z * q[4], y + dy * q[7] + v * q[6] * (z * (1 + q[5]) - dx * q[4])];
  }

  /** 这个点绑在哪两根骨头上、各占多少。 */
  function bind(spec, x, y) {
    if (typeof spec === 'string') return [spec, spec, 0];
    const t = spec.axis[0] * x + spec.axis[1] * y;
    let j = 0;
    while (j + 2 < spec.keys.length && t > spec.keys[j + 1][0]) j++;
    const [a, k] = spec.keys[j], [b, h] = spec.keys[j + 1];
    const u = clamp((t - a) / (b - a));
    return [k, h, lerp(u, smooth(u), spec.ease ?? 1)];
  }

  // ------------------------------------------------------------------ 眼睛、嘴、透明度
  function state(rig, p) {
    const eyes = {};
    for (const o of rig.eyes || []) {
      const [x, y] = readAll(p, o.look);
      eyes[o.key] = { x: x || 0, y: y || 0, t: Math.max(-.4, Math.min(1, read(p, o.lid))), s: clamp(read(p, o.smile)), u: clamp(read(p, o.pupil)) };
    }
    const b = rig.mouth;
    let mouth;
    if (b) {
      const h = clamp(read(p, b.open)), w = clamp(read(p, b.form)), j = h > .07 ? (w > .48 ? 3 : 2) : w > .14 ? 1 : 0;
      const [id, x, y] = b.shapes[j];
      // 口型贴图始终只画一张，开度和嘴角决定它的缩放和中心。
      const sx = [1 + w * 2, .26 + .74 * w, .33 + .67 * Math.sqrt(h), .48 + .52 * Math.sqrt(h)][j];
      const sy = [1, .21 + .79 * w, .1 + .9 * h, .1 + .9 * h][j];
      const cx = b.center[0] + (b.shift || 0) * h, cy = b.center[1] - b.rise * h - b.arc * w * (1 - h);
      mouth = { id, cx, cy, x, y, sx, sy };
    }
    return { eyes, mouth };
  }

  function opacity(p, a) {
    const c = a.opacity;
    if (!c) return 1;
    return smooth(clamp((read(p, c[0]) - c[1]) / (c[2] - c[1])));
  }

  // ------------------------------------------------------------------ 弹簧
  /** 顶点落在弹簧折线的第几节（可以是小数）。根截面固定。 */
  function weight(c, x, y) {
    const line = c.line, n = line.length - 1;
    if (c.rigid) return n - 1e-5;
    let best = 1e10, z = 0, num = 0, den = 0;
    for (let i = 0; i < n; i++) {
      const [u, v] = line[i], dx = line[i + 1][0] - u, dy = line[i + 1][1] - v;
      const p = clamp(((x - u) * dx + (y - v) * dy) / (dx * dx + dy * dy));
      const r = (x - u - p * dx) ** 2 + (y - v - p * dy) ** 2;
      if (r < best) { best = r; z = i + p; }
      if (c.falloff) {
        const w = Math.exp(-.5 * r / (c.falloff * c.falloff));
        num += w * (i + p); den += w;
      }
    }
    if (den > 1e-9) z = num / den;
    return Math.min(n - 1e-5, z);
  }

  /** 每条链的节点绑在哪根骨头、深度多少，沿用这条链的第一个部件。 */
  function chainsOf(rig, only) {
    const chains = {}, list = [];
    for (const a of rig.parts) {
      const config = rig.physics?.chains?.[a.spring];
      if (!config || chains[a.spring] || (only !== undefined && a.spring !== only)) continue;
      const c = { ...config, a, links: config.line.map(([x, y]) => [...bind(a.bind, x, y), surface(rig, a, x, y)]) };
      chains[a.spring] = c;
      list.push(c);
    }
    return { chains, list };
  }

  /** 骨架带着链走到哪里，写进 out 的 at 处。 */
  function trace(c, m, q, out, at) {
    const a = c.a;
    for (let r = 0; r < c.line.length; r++) {
      const [x, y] = c.line[r], [l, h, w, z] = c.links[r];
      const local = projection(q[a.volume], z - retreat(a, q[a.volume]) * wrap(a, y), x, y, a.pitch ?? 1);
      const u = apply(m[l], local), v = apply(m[h], local);
      out[at + 2 * r] = lerp(u[0], v[0], w);
      out[at + 2 * r + 1] = lerp(u[1], v[1], w);
    }
  }

  /** 卷曲的长链以根部为轴，末端的切向位移转成角度。每个截面连同切线转动，线宽不随弧顶压缩。 */
  function curl(c, u, gain, xy, path, at, turns) {
    const stride = 2 * c.line.length, end = stride - 2, theta = xy[at + end + 1] / c.arc, x = path[at], y = path[at + 1];
    for (let j = 0; j < stride; j += 2) {
      const t = j / end, local = theta * (.69 + .25 * t) + .06 * u[j + 1] * gain / c.arc;
      const rc = Math.cos(local) - 1, rs = Math.sin(local), shift = .24 * xy[at + j];
      const m = 2 * (at + j);
      turns[m] = rc; turns[m + 1] = rs;
      turns[m + 2] = shift - rc * x + rs * y; turns[m + 3] = -rs * x - rc * y;
      xy[at + j] = rc * (path[at + j] - x) - rs * (path[at + j + 1] - y) + shift;
      xy[at + j + 1] = rs * (path[at + j] - x) + rc * (path[at + j + 1] - y);
    }
  }

  /** 同一条链按末端幅度柔性限幅，避免各节独立截断。 */
  function limiter(c, u) {
    const end = c.line.length * 2 - 2, q = Math.hypot(u[end] / c.limit[0], u[end + 1] / c.limit[1]);
    return q > .001 ? Math.tanh(q) / q : 1;
  }

  /** 算好整圈的弹簧位移：固定步长先空跑几圈进入稳定循环，再记下最后一圈，播放时查表插值，所以乱序取帧也一致。
   *  不循环的动作（loop: false）从静止开始只往后算一遍，不绕回开头，播完停在最后一刻。 */
  function bake(rig, action) {
    const config = rig.physics;
    if (!config || !action.wind && Object.keys(action.channels).length === 0) return null;
    const { chains, list } = chainsOf(rig), once = action.loop === false;
    const N = Math.round(config.hz * action.frames / action.fps), dt = action.frames / (action.fps * N);
    for (const c of list) {
      const n = c.line.length;
      if (c.arc) { c.axes = new Float32Array(4 * n); c.turns = new Float32Array(N * 4 * n); }
      c.xy = new Float32Array(n * 2); c.v = new Float64Array(n * 2); c.u = new Float64Array(n * 2);
      c.table = new Float32Array(N * n * 2); c.path = new Float32Array(N * n * 2); c.drive = new Float32Array(N * 2);
    }
    const wind = action.wind || [];
    for (let i = 0; i < N; i++) {
      const p = evaluate(action, i * action.frames / N), m = solve(rig, p), q = angles(rig, p);
      for (const c of list) {
        trace(c, m, q, c.path, 2 * c.line.length * i);
        let breeze = 0;
        for (const [amp, k, phi] of wind) breeze += amp * Math.sin((2 * Math.PI * i / N) * k + (phi + c.phase * (1 + .13 * k)) * RAD);
        for (let j = 0; j < 2; j++) c.drive[2 * i + j] = breeze * c.wind[j] + read(p, c.force?.[j]) + read(p, c.sway?.[j]);
      }
    }
    for (const c of list) {
      const n = c.line.length, stride = 2 * n, omega = 2 * Math.PI * c.hz, k = omega * omega, b = 2 * omega * c.damping;
      const keep = i => {
        const gain = limiter(c, c.u);
        for (let j = 2; j < stride; j++) c.table[i * stride + j] = c.u[j] * gain;
        if (c.arc) curl(c, c.u, gain, c.table, c.path, i * stride, c.turns);
      };
      // 不循环时两头没有前后帧：按匀速往外推一格，开头不会凭空多一下加速
      const near = (at, other, i, edge) => once && i === edge ? 2 * c.path[at] - c.path[other] : null;
      for (let tick = 0; tick < (once ? N : (config.warmup + 1) * N); tick++) {
        const i = tick % N, prev = once ? Math.max(i - 1, 0) : (i + N - 1) % N, next = once ? Math.min(i + 1, N - 1) : (i + 1) % N;
        if (once) keep(i);  // 不循环时先记下这一刻（第 0 帧就是静止），再往下算
        for (let r = 1; r < n; r++) {
          const t = r / (n - 1), w = t * (1 - c.follow) + c.follow / (n - 1), base = i * stride + 2 * r;
          // 重力只作用于偏离静止线的挠角，原画里的静态下垂已经抵消。
          const slope = (c.path[base] - c.path[base - 2]) - (c.line[r][0] - c.line[r - 1][0]);
          for (let j = 0; j < 2; j++) {
            const l = 2 * r + j, x = c.u[l], v = c.v[l];
            const xp = near(base + j, next * stride + l, i, 0) ?? c.path[prev * stride + l], xn = near(base + j, prev * stride + l, i, N - 1) ?? c.path[next * stride + l];
            const vel = (xn - xp) / (2 * dt), acc = (xn + xp - 2 * c.path[base + j]) / (dt * dt);
            const rest = c.u[l - 2] * c.follow + w * c.drive[i * 2 + j];
            const spring = k * (rest - x), drag = -c.air * (v + .28 * vel);
            const gravity = -c.gravity * (x - c.u[l - 2] + (j === 0 ? slope : 0));
            // 竖直方向突然停下时，卷曲的发束还会沿切向甩开。
            let input = c.inertia[j] * acc;
            if (!j && c.coupling) {
              const yp = near(base + 1, next * stride + l + 1, i, 0) ?? c.path[prev * stride + l + 1], yn = near(base + 1, prev * stride + l + 1, i, N - 1) ?? c.path[next * stride + l + 1];
              input += c.coupling * (yn + yp - 2 * c.path[base + 1]) / (dt * dt);
            }
            c.v[l] = v + dt * (spring - b * v + drag + gravity - w * input);
            c.u[l] = x + c.v[l] * dt;
          }
        }
        if (once || tick < config.warmup * N) continue;
        keep(i);
      }
      delete c.path; delete c.drive;
    }
    function sampleAt(f) {
      const u = f * N / action.frames, i = once ? Math.min(Math.floor(u), N - 1) : Math.floor(u) % N, t = once && i === N - 1 ? 0 : u - Math.floor(u);
      for (const c of list) {
        const w = c.xy.length, lo = i * w, hi = (once ? Math.min(i + 1, N - 1) : (i + 1) % N) * w;
        if (c.arc) for (let j = 0; j < w * 2; j++) c.axes[j] = lerp(c.turns[lo * 2 + j], c.turns[hi * 2 + j], t);
        for (let j = 0; j < w; j++) c.xy[j] = lerp(c.table[lo + j], c.table[hi + j], t);
      }
    }
    return { chains, sample: sampleAt };
  }

  /** 摆好一个姿势、等弹簧停下来后的位移：只受重力和 sway 通道影响，不含风、惯性和瞬时推力。 */
  function settle(rig, list, p) {
    const m = solve(rig, p), q = angles(rig, p), out = {};
    for (const c of list) {
      const n = c.line.length, path = new Float64Array(2 * n), u = new Float64Array(2 * n), k = (2 * Math.PI * c.hz) ** 2, g = c.gravity || 0;
      trace(c, m, q, path, 0);
      for (let r = 1; r < n; r++) {
        const w = r / (n - 1) * (1 - c.follow) + c.follow / (n - 1);
        const slope = (path[2 * r] - path[2 * r - 2]) - (c.line[r][0] - c.line[r - 1][0]);
        for (let j = 0; j < 2; j++) {
          const before = u[2 * r - 2 + j], rest = before * c.follow + w * read(p, c.sway?.[j]);
          u[2 * r + j] = (k * rest + g * (before - (j === 0 ? slope : 0))) / (k + g);
        }
      }
      const gain = limiter(c, u), xy = u.map(v => v * gain), axes = c.arc ? new Float64Array(4 * n) : undefined;
      if (c.arc) curl(c, u, gain, xy, path, 0, axes);
      out[c.a.spring] = { arc: c.arc, xy, axes };
    }
    return out;
  }

  /** 第 z 节处的点加上弹簧位移。 */
  function swing(c, z, [x, y]) {
    const a0 = Math.floor(z), t = z - a0, n = a0 * 4, l = a0 * 2;
    if (!c.arc) return [x + lerp(c.xy[l], c.xy[l + 2], t), y + lerp(c.xy[l + 1], c.xy[l + 3], t)];
    const at = o => lerp(c.axes[n + o], c.axes[n + 4 + o], t);
    return [x + at(0) * x - at(1) * y + at(2), y + at(1) * x + at(0) * y + at(3)];
  }

  /** 部件上的一个静止点在某个姿势下停在哪里，包括视线、眼皮和弹簧的静止位置。拖动把手时用它换算滑块数值。 */
  function locate(rig, part, [x, y], values) {
    const a = typeof part === 'string' ? rig.parts.find(p => p.id === part) : part, eye = (rig.eyes || []).find(e => e.key === a.eye);
    if (eye) {
      const e = state(rig, values).eyes[a.eye];
      if (a.mask) { x += e.x; y += e.y; }
      else if (a.role === 'upper') {
        const high = curve(eye.x, eye.top, x), close = lerp(curve(eye.x, eye.closed, x), curve(eye.x, eye.happy, x), e.s);
        y = lerp(high, close, e.t) + (y - high) * (1 - .26 * clamp(e.t));
      }
    }
    const m = solve(rig, values), q = angles(rig, values)[a.volume], [l, h, w] = bind(a.bind, x, y);
    const local = projection(q, surface(rig, a, x, y) - retreat(a, q) * wrap(a, y), x, y, a.pitch ?? 1);
    const u = apply(m[l], local), v = apply(m[h], local), at = [lerp(u[0], v[0], w), lerp(u[1], v[1], w)];
    const chain = a.spring && !a.mask && chainsOf(rig, a.spring).list[0];
    return chain ? swing(settle(rig, [chain], values)[a.spring], weight(chain, x, y), at) : at;
  }

  // ------------------------------------------------------------------ 显卡绘制
  function compile(gl, vs, fs) {
    const shader = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw Error(gl.getShaderInfoLog(s));
      return s;
    };
    const p = gl.createProgram();
    gl.attachShader(p, shader(gl.VERTEX_SHADER, '#version 300 es\n' + vs));
    gl.attachShader(p, shader(gl.FRAGMENT_SHADER, '#version 300 es\nprecision highp float;\n' + fs));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw Error(gl.getProgramInfoLog(p));
    return p;
  }

  function webgl(canvas, stage) {
    const gl = canvas.getContext('webgl2', { alpha: true, antialias: true, premultipliedAlpha: true, preserveDrawingBuffer: true, depth: false, stencil: false });
    if (!gl || gl.isContextLost?.()) return null;
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    const proj = 'uniform vec4 box; vec4 project(vec2 p){vec2 v=(p-box.xy)/box.zw;return vec4(v.x*2.-1.,1.-2.*v.y,0.,1.);}';
    const tex = compile(gl, proj + `
 layout(location=0) in vec2 pos;
 layout(location=1) in vec4 uv;
 layout(location=2) in vec3 cuts;
 out vec4 st;out vec3 gate;
 void main(){st=uv;gate=cuts;gl_Position=project(pos);}`,
    `uniform sampler2D atlas;in vec4 st;in vec3 gate;out vec4 col;
 void main(){
  col=texture(atlas,st.xy,-0.14);
  if(st.z<0.){
   // 两种笔触先按相同的弧心与宽度配准，再在同一笔内换色。
   col=mix(col,texture(atlas,vec2(-st.z,st.w),-.14),gate.x);
  }else{
   if(st.z>0.)col*=texture(atlas,st.zw,-0.14).a;
   col*=clamp(min(gate.x,gate.y)+.5,0.,1.);
  }
  col*=gate.z;
 }`);
    const flat = compile(gl, proj + 'layout(location=0) in vec2 pos;layout(location=1) in vec3 color;out vec3 ink;void main(){ink=color;gl_Position=project(pos);}',
      'in vec3 ink;out vec4 col;void main(){col=vec4(ink,1.);}');
    for (const p of [tex, flat]) { gl.useProgram(p); gl.uniform4fv(gl.getUniformLocation(p, 'box'), stage); }
    const fxArray = gl.createVertexArray(), fxBuffer = gl.createBuffer(), FX_BYTES = 131072 * 4;
    gl.bindVertexArray(fxArray); gl.bindBuffer(gl.ARRAY_BUFFER, fxBuffer);
    gl.bufferData(gl.ARRAY_BUFFER, FX_BYTES, gl.DYNAMIC_DRAW);
    for (let j = 0; j < 2; j++) { gl.vertexAttribPointer(j, j ? 3 : 2, gl.FLOAT, false, 20, j ? 8 : 0); gl.enableVertexAttribArray(j); }
    let map = null, vao = null, buffers = [];

    /** 多张无损贴图装进同一张图集。每次都重建，空隙里才不会留下旧贴图。 */
    function atlas(S, slots) {
      if (map) gl.deleteTexture(map);
      map = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, map);
      gl.texStorage2D(gl.TEXTURE_2D, 3, gl.RGBA8, S, S);
      gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, true);
      gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
      for (const [u, v, , , image] of slots) gl.texSubImage2D(gl.TEXTURE_2D, 0, u, v, gl.RGBA, gl.UNSIGNED_BYTE, image);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, 2);
      gl.generateMipmap(gl.TEXTURE_2D);
    }

    function geometry(mesh) {
      if (vao) { gl.deleteVertexArray(vao); buffers.forEach(b => gl.deleteBuffer(b)); }
      vao = gl.createVertexArray(); gl.bindVertexArray(vao);
      const make = (target, bytes) => { const b = gl.createBuffer(); gl.bindBuffer(target, b); gl.bufferData(target, bytes, gl.DYNAMIC_DRAW); return b; };
      const coords = make(gl.ARRAY_BUFFER, mesh.uv.byteLength);
      gl.enableVertexAttribArray(1); gl.vertexAttribPointer(1, 4, gl.FLOAT, false, 28, 0);
      gl.enableVertexAttribArray(2); gl.vertexAttribPointer(2, 3, gl.FLOAT, false, 28, 16);
      const positions = make(gl.ARRAY_BUFFER, mesh.xy.byteLength);
      gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
      buffers = [positions, coords, make(gl.ELEMENT_ARRAY_BUFFER, mesh.indices.byteLength)];
    }

    function marks([vertices, length]) {
      if (!length) return;
      gl.useProgram(flat); gl.bindVertexArray(fxArray); gl.bindBuffer(gl.ARRAY_BUFFER, fxBuffer);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, vertices, 0, length); gl.drawArrays(gl.TRIANGLES, 0, length / 5);
    }

    function draw(mesh, count, back, front) {
      gl.viewport(0, 0, canvas.width, canvas.height);
      gl.bindTexture(gl.TEXTURE_2D, map);
      gl.bindVertexArray(vao);
      gl.bindBuffer(gl.ARRAY_BUFFER, buffers[0]); gl.bufferSubData(gl.ARRAY_BUFFER, 0, mesh.xy);
      gl.bindBuffer(gl.ARRAY_BUFFER, buffers[1]); gl.bufferSubData(gl.ARRAY_BUFFER, 0, mesh.uv);
      gl.bufferSubData(gl.ELEMENT_ARRAY_BUFFER, 0, mesh.indices, 0, count);
      gl.clear(gl.COLOR_BUFFER_BIT);
      marks(back);
      gl.useProgram(tex); gl.bindVertexArray(vao);
      gl.drawElements(gl.TRIANGLES, count, gl.UNSIGNED_INT, 0);
      marks(front);
    }
    return { kind: 'webgl2', limit: gl.getParameter(gl.MAX_TEXTURE_SIZE) || 4096, atlas, geometry, draw, release: () => gl.getExtension('WEBGL_lose_context')?.loseContext() };
  }

  // ------------------------------------------------------------------ 软件绘制
  /** 没有 WebGL2 时的后备：逐个三角形填色，结果和显卡绘制只差取整误差。 */
  function software(canvas, stage) {
    const ctx = canvas.getContext('2d');
    if (!ctx) return null;
    let levels = [], buffer = new Uint8ClampedArray(0), image = null;
    const SUB = 256, HALF = 128;

    function atlas(S, slots) {
      const sheet = global.document.createElement('canvas');
      sheet.width = S; sheet.height = Math.max(1, ...slots.map(([, v, , h]) => v + h));
      const draw = sheet.getContext('2d', { willReadFrequently: true });
      for (const [u, v, , , picture] of slots) draw.drawImage(picture, u, v);
      const data = draw.getImageData(0, 0, S, sheet.height).data, first = new Uint8ClampedArray(S * S * 4);
      for (let i = 0; i < data.length; i += 4) {
        const a = data[i + 3];
        if (!a) continue;
        const k = a / 255;
        first[i] = data[i] * k; first[i + 1] = data[i + 1] * k; first[i + 2] = data[i + 2] * k; first[i + 3] = a;
      }
      // 缩小显示时从缩小一半的贴图取样，描线才不会断断续续。
      levels = [first];
      for (let n = 0; n < 2; n++) {
        const from = levels[n], w = S >> n, half = w >> 1, to = new Uint8ClampedArray(half * half * 4);
        for (let y = 0; y < half; y++) for (let x = 0; x < half; x++) {
          const s = (2 * y * w + 2 * x) * 4, d = (y * half + x) * 4;
          for (let c = 0; c < 4; c++) to[d + c] = (from[s + c] + from[s + 4 + c] + from[s + w * 4 + c] + from[s + w * 4 + 4 + c]) / 4;
        }
        levels.push(to);
      }
      levels = levels.map((bytes, n) => ({ bytes, words: new Uint32Array(bytes.buffer), width: S >> n }));
    }

    const E = new Float64Array(9), ink = new Float64Array(4);
    let uv = null, level = null, gain = 1, mode = 0, left = 0, top = 0, scale = 1;

    /** 双线性取样，颜色已经乘过透明度，结果放进 ink。返回 false 表示完全透明。 */
    function fetch(u, v) {
      const { words, width } = level, limit = width - 1.001;
      const x = Math.max(0, Math.min(limit, u * width - .5)), y = Math.max(0, Math.min(limit, v * width - .5));
      const i = x | 0, j = y | 0, at = j * width + i, c0 = words[at], c1 = words[at + 1], c2 = words[at + width], c3 = words[at + width + 1];
      if (!(c0 | c1 | c2 | c3)) return false;
      const fu = x - i, fv = y - j, k3 = fu * fv, k2 = fv - k3, k1 = fu - k3, k0 = 1 - fu - k2;
      ink[0] = (c0 & 255) * k0 + (c1 & 255) * k1 + (c2 & 255) * k2 + (c3 & 255) * k3;
      ink[1] = (c0 >> 8 & 255) * k0 + (c1 >> 8 & 255) * k1 + (c2 >> 8 & 255) * k2 + (c3 >> 8 & 255) * k3;
      ink[2] = (c0 >> 16 & 255) * k0 + (c1 >> 16 & 255) * k1 + (c2 >> 16 & 255) * k2 + (c3 >> 16 & 255) * k3;
      ink[3] = (c0 >>> 24) * k0 + (c1 >>> 24) * k1 + (c2 >>> 24) * k2 + (c3 >>> 24) * k3;
      return true;
    }

    /** 眼睛部件的一个像素：眼皮和脸缘裁剪、眼白遮罩、两种睫毛互换。规则同显卡版的着色器。 */
    function eyePixel(i, j, k, w1, w2) {
      const at = o => uv[i + o] + (uv[j + o] - uv[i + o]) * w1 + (uv[k + o] - uv[i + o]) * w2;
      if (!fetch(at(0), at(1))) ink.fill(0);
      const z = at(2);
      if (z < 0) {
        const r = ink[0], g = ink[1], b = ink[2], a = ink[3], mix = at(4);
        if (!fetch(-z, at(3))) ink.fill(0);
        ink[0] = lerp(r, ink[0], mix); ink[1] = lerp(g, ink[1], mix); ink[2] = lerp(b, ink[2], mix); ink[3] = lerp(a, ink[3], mix);
        return gain;
      }
      let keep = gain * clamp(Math.min(at(4), at(5)) + .5);
      if (z > 0 && keep > 0) {
        const r = ink[0], g = ink[1], b = ink[2], a = ink[3];
        keep *= fetch(z, at(3)) ? ink[3] / 255 : 0;
        ink[0] = r; ink[1] = g; ink[2] = b; ink[3] = a;
      }
      return keep;
    }

    /** 逐像素填一个三角形。坐标取整到 1/256 像素，共用的边只归一侧，半透明的地方不会叠两次。
     *  mode：0 纯色（颜色已在 ink 里），1 普通贴图，2 眼睛部件。i、j、k 是三个顶点在 uv 里的起点。 */
    function triangle(ax, ay, bx, by, cx, cy, i, j, k) {
      ax = Math.round((ax - left) * scale * SUB); ay = Math.round((ay - top) * scale * SUB);
      bx = Math.round((bx - left) * scale * SUB); by = Math.round((by - top) * scale * SUB);
      cx = Math.round((cx - left) * scale * SUB); cy = Math.round((cy - top) * scale * SUB);
      let area = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
      if (!area) return;
      if (area < 0) {
        let t = bx; bx = cx; cx = t;
        t = by; by = cy; cy = t;
        t = j; j = k; k = t;
        area = -area;
      }
      const W = canvas.width, H = canvas.height;
      const x0 = Math.max(0, Math.ceil((Math.min(ax, bx, cx) - HALF) / SUB)), x1 = Math.min(W - 1, Math.floor((Math.max(ax, bx, cx) - HALF) / SUB));
      const y0 = Math.max(0, Math.ceil((Math.min(ay, by, cy) - HALF) / SUB)), y1 = Math.min(H - 1, Math.floor((Math.max(ay, by, cy) - HALF) / SUB));
      if (x0 > x1 || y0 > y1) return;
      const px = x0 * SUB + HALF, py = y0 * SUB + HALF;
      for (let n = 0; n < 3; n++) {
        const sx = n === 0 ? bx : n === 1 ? cx : ax, sy = n === 0 ? by : n === 1 ? cy : ay;
        const dx = (n === 0 ? cx : n === 1 ? ax : bx) - sx, dy = (n === 0 ? cy : n === 1 ? ay : by) - sy;
        E[n * 3] = dx * (py - sy) - dy * (px - sx) - (dy < 0 || (dy === 0 && dx > 0) ? 0 : 1);
        E[n * 3 + 1] = -dy * SUB; E[n * 3 + 2] = dx * SUB;
      }
      const inverse = 1 / area, a1 = E[1], b1 = E[4], c1 = E[7];
      const ua = mode ? uv[i] : 0, va = mode ? uv[i + 1] : 0;
      const ub = mode ? uv[j] - ua : 0, vb = mode ? uv[j + 1] - va : 0, uc = mode ? uv[k] - ua : 0, vc = mode ? uv[k + 1] - va : 0;
      for (let y = y0, r0 = E[0], r1 = E[3], r2 = E[6]; y <= y1; y++, r0 += E[2], r1 += E[5], r2 += E[8]) {
        let e0 = r0, e1 = r1, e2 = r2, inside = false;
        for (let x = x0, d = (y * W + x0) * 4; x <= x1; x++, d += 4, e0 += a1, e1 += b1, e2 += c1) {
          if (e0 < 0 || e1 < 0 || e2 < 0) { if (inside) break; continue; }
          inside = true;
          let keep = gain;
          if (mode === 1) {
            const w1 = e1 * inverse, w2 = e2 * inverse;
            if (!fetch(ua + ub * w1 + uc * w2, va + vb * w1 + vc * w2)) continue;
          } else if (mode === 2) keep = eyePixel(i, j, k, e1 * inverse, e2 * inverse);
          const a = ink[3] * keep;
          if (!(a > 0)) continue;
          const under = 1 - a / 255;
          buffer[d] = ink[0] * keep + buffer[d] * under; buffer[d + 1] = ink[1] * keep + buffer[d + 1] * under;
          buffer[d + 2] = ink[2] * keep + buffer[d + 2] * under; buffer[d + 3] = a + buffer[d + 3] * under;
        }
      }
    }

    function marks([v, length]) {
      mode = 0; gain = 1; ink[3] = 255;
      for (let i = 0; i < length; i += 15) {
        ink[0] = v[i + 2] * 255; ink[1] = v[i + 3] * 255; ink[2] = v[i + 4] * 255;
        triangle(v[i], v[i + 1], v[i + 5], v[i + 6], v[i + 10], v[i + 11], 0, 0, 0);
      }
    }

    function draw(mesh, count, back, front) {
      const W = canvas.width, H = canvas.height;
      if (buffer.length !== W * H * 4) { buffer = new Uint8ClampedArray(W * H * 4); image = ctx.createImageData(W, H); }
      buffer.fill(0);
      [left, top] = stage; scale = W / stage[2]; uv = mesh.uv;
      level = levels[Math.max(0, Math.min(2, Math.round(-Math.log2(scale) - .14)))];
      const { xy, indices } = mesh;
      marks(back);
      for (const piece of mesh.pieces) {
        mode = piece.eye ? 2 : 1; gain = piece.shownAlpha;
        for (let t = piece.from, end = t + piece.count; t < end; t += 3) {
          const a = indices[t], b = indices[t + 1], c = indices[t + 2];
          triangle(xy[2 * a], xy[2 * a + 1], xy[2 * b], xy[2 * b + 1], xy[2 * c], xy[2 * c + 1], a * 7, b * 7, c * 7);
        }
      }
      marks(front);
      const out = image.data, from = new Uint32Array(buffer.buffer), to = new Uint32Array(out.buffer);
      for (let i = 0; i < from.length; i++) {
        const a = from[i] >>> 24;
        if (a === 0 || a === 255) { to[i] = from[i]; continue; }
        const d = i * 4, k = 255 / a;
        out[d] = buffer[d] * k; out[d + 1] = buffer[d + 1] * k; out[d + 2] = buffer[d + 2] * k; out[d + 3] = a;
      }
      ctx.putImageData(image, 0, 0);
    }
    return { kind: 'software', limit: 8192, atlas, geometry() {}, draw, release() { levels = []; buffer = new Uint8ClampedArray(0); image = null; } };
  }

  // ------------------------------------------------------------------ 播放器
  /** 只影响绘制、不用重建网格的部件字段。 */
  const LIGHT = new Set(['hidden', 'alpha', 'adjust', 'z', 'label', 'opacity', 'group', 'note']);

  /** 贴图按高度从大到小一行行装进图集。装不下返回 null。 */
  function pack(parts, S) {
    let ax = 0, ay = 0, row = 0;
    const slots = new Map();
    for (const a of parts.slice().sort((a, b) => b.rect[3] - a.rect[3])) {
      const [, , w, h] = a.rect;
      if (ax + w > S) { ax = 0; ay += row; row = 0; }
      if (ax + w > S || ay + h > S) return null;
      slots.set(a.id, [ax, ay]);
      ax += Math.ceil(w / 8) * 8; row = Math.max(row, Math.ceil(h / 8) * 8);
    }
    return slots;
  }

  async function loadImage(source) {
    if (typeof source !== 'string') return source;
    const image = new global.Image();
    if (!/^(data:|blob:)/.test(source)) image.crossOrigin = 'anonymous';
    image.src = source;
    await image.decode();
    return image;
  }

  /** 贴图像素和部件框大小不一致时缩放到框的大小。 */
  function fitted(image, w, h) {
    const iw = image.naturalWidth || image.width, ih = image.naturalHeight || image.height;
    if (!iw || (iw === w && ih === h)) return image;
    const canvas = global.document.createElement('canvas');
    canvas.width = w; canvas.height = h;
    const ctx = canvas.getContext('2d');
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(image, 0, 0, w, h);
    return canvas;
  }

  async function create(canvas, character, clip, sources, options = {}) {
    const [left, top, width, height] = character.stage;
    const normal = value => ({ fps: 24, frames: 1, channels: {}, ...value });
    let rig = character, action = normal(clip), ratio = options.pixelRatio;
    // 算好的弹簧按传进来的动作对象记下，换回算过的动作不用再算；角色数据改了就作废
    let source = clip, tables = new WeakMap(), fading = null;
    const choose = () => {
      if (options.renderer === 'software') return software(canvas, character.stage);
      const gpu = webgl(canvas, character.stage);
      if (gpu || options.renderer === 'webgl2') return gpu;
      return software(canvas, character.stage);
    };
    let backend = choose();
    if (!backend) throw Error('无法启用 WebGL2');
    const images = new Map();
    const sourceOf = path => typeof sources === 'function' ? sources(path) : sources[path];

    let setup, eyes, edges, pieces, names, mesh, rest, form, slots, atlasSize, table, effects = [], alphaMap = null, matrices = {}, projected = {}, shown = { springs: null };

    function resize() {
      const r = ratio || (backend.kind === 'software' ? .5 : global.devicePixelRatio || 1);
      const w = Math.round(width * r), h = Math.round(height * r);
      if (canvas.width === w && canvas.height === h) return false;
      canvas.width = w; canvas.height = h;
      return true;
    }

    function uploadAtlas() {
      alphaMap = null;
      let S = rig.atlas || 2048;
      while (!(slots = pack(rig.parts, S))) {
        S *= 2;
        if (S > backend.limit) throw Error('图集容量不足');
      }
      atlasSize = S;
      backend.atlas(S, rig.parts.map(a => [...slots.get(a.id), a.rect[2], a.rect[3], fitted(images.get(a.texture), a.rect[2], a.rect[3])]));
    }

    /** 由部件框和网格密度生成顶点，并算好每个顶点的骨头、深度、弹簧位置。 */
    function build() {
      const S = atlasSize;
      setup = chainsOf(rig);
      eyes = Object.fromEntries((rig.eyes || []).map(e => [e.key, e]));
      pieces = rig.parts.map(a => ({ ...a, u: slots.get(a.id)[0], v: slots.get(a.id)[1] }));
      edges = {};
      for (const o of Object.values(eyes)) {
        if (!o.edge) continue;
        const e = o.edge, b = pieces.find(a => a.id === e.part);
        if (b) edges[o.key] = { base: b, sign: e.sign, points: e.points.map(([x, y]) => [x, y, surface(rig, b, x, y)]) };
      }
      const ids = new Map(), verts = [], meta = [], extra = [];
      let total = 0;
      const code = b => { if (!ids.has(b)) ids.set(b, ids.size); return ids.get(b); };
      pieces.sort((a, b) => a.z - b.z);
      for (const a of pieces) {
        const mask = pieces.find(p => p.id === a.mask), o = eyes[a.eye], chain = setup.chains[a.spring];
        const [x, y, w, h] = (mask || a).rect, [sx, sy] = a.mesh;
        const nx = Math.ceil(w / sx), ny = Math.ceil(h / sy), index = [];
        a.first = verts.length / 8;
        const shape = a.role === 'upper' && o.stroke, alt = shape && pieces.find(b => b.id === shape.pair);
        if (alt) a.target = new Float32Array((nx + 1) * (ny + 1) * 2);
        a.middle = a.probe || [x + w / 2, y + h / 2];
        a.tip = chain && chain.line.at(-1);
        a.tune = tune(a);
        for (let j = 0; j <= ny; j++) for (let i = 0; i <= nx; i++) {
          const u = x + w * i / nx, v = y + h * j / ny, k = verts.length / 8;
          const [aa, bb, z] = bind(a.bind, u, v);
          verts.push(u, v, code(aa), code(bb), z, surface(rig, a, u, v), chain ? weight(chain, u, v) : 0, wrap(a, v));
          meta.push((a.u + u - a.rect[0]) / S, (a.v + v - a.rect[1]) / S, mask ? (mask.u + u - x) / S : 0, mask ? (mask.v + v - y) / S : 0, 2, 2, 1);
          if (alt) {
            const lo = shape.x[0], hi = shape.x.at(-1);
            const ex = lerp(shape.dest[0], shape.dest[1], (u - lo) / (hi - lo));
            const ey = curve(shape.x, shape.target, u) + (v - curve(shape.x, shape.middle, u)) * curve(shape.x, shape.width, u);
            const dest = (k - a.first) * 2;
            a.target[dest] = ex; a.target[dest + 1] = ey;
            meta[k * 7 + 2] = -(alt.u + Math.max(1, Math.min(alt.rect[2] - 1, ex - alt.rect[0]))) / S;
            meta[k * 7 + 3] = (alt.v + Math.max(1, Math.min(alt.rect[3] - 1, ey - alt.rect[1]))) / S;
          }
          if (o) extra.push(curve(o.x, o.top, u), curve(o.x, o.bottom, u), curve(o.x, o.closed, u), curve(o.x, o.happy, u));
          else extra.push(0, 0, 0, 0);
          if (i < nx && j < ny) index.push(k, k + 1, k + nx + 1, k + nx + 1, k + 1, k + nx + 2);
        }
        a.last = verts.length / 8;
        a.grid = [nx, ny, x, y, w, h];
        a.indices = Uint32Array.from(index);
        total += index.length;
      }
      names = [...ids.keys()];
      rest = new Float32Array(verts);
      form = new Float32Array(extra);
      mesh = { pieces, xy: new Float32Array(verts.length / 4), uv: new Float32Array(meta), indices: new Uint32Array(total) };
      backend.geometry(mesh);
    }

    /** 单件微调 [右移, 下移, 顺时针角度, 横向缩放, 纵向缩放]，绕部件中心；同一只眼的部件共用眼睛的中心。 */
    function tune(a) {
      const k = a.adjust;
      if (!k || k.every((v, i) => v === (i > 2 ? 1 : 0))) return null;
      const [x = 0, y = 0, deg = 0, sx = 1, sy = 1] = k;
      if (a.mask) return { window: [x, y, sx, sy] };
      const o = eyes[a.eye]?.origin || [a.rect[0] + a.rect[2] / 2, a.rect[1] + a.rect[3] / 2];
      return { matrix: pin(o, [o[0] + x, o[1] + y], deg, sx, sy) };
    }

    function prepareEffects() {
      effects = (action.effects || []).map(e => ({ ...e, origin: e.origin || apply(solve(rig, evaluate(action, e.start))[e.bone], e.point) }));
    }

    const colors = new Map(), sparks = { back: new Float32Array(131072), front: new Float32Array(131072) };
    /** 硬边碎片特效，直接生成三角形。 */
    function burst(f, pass) {
      const vertices = sparks[pass];
      let cursor = 0;
      const tri = (a, b, c, hex) => {
        if (cursor + 15 > vertices.length) return;
        if (!colors.has(hex)) colors.set(hex, [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16) / 255));
        const rgb = colors.get(hex);
        for (const p of [a, b, c]) { vertices[cursor++] = p[0]; vertices[cursor++] = p[1]; vertices[cursor++] = rgb[0]; vertices[cursor++] = rgb[1]; vertices[cursor++] = rgb[2]; }
      };
      const mark = (o, r, theta, points, inner, scale, color) => {
        const point = j => {
          const a = theta + RAD * 180 * j / points, d = j % 2 === 0 ? r : r * inner;
          return [o[0] + Math.cos(a) * d, o[1] + Math.sin(a) * d * scale];
        };
        for (let i = 0; i < 2 * points; i++) tri(o, point(i), point(i + 1), color);
      };
      for (const e of effects) {
        if (e.pass !== pass || f < e.start || f >= e.end || e.type !== 'burst') continue;
        const t = (f - e.start) / (e.end - e.start), o = e.origin;
        for (const [dx, dy, r, turn, points, col, delay = 0] of e.marks) {
          if (t < delay) continue;
          const v = (t - delay) / (1 - delay), w = .28 + .72 * (1 - (1 - v) ** 2);
          const a = [o[0] + w * dx, o[1] + w * dy + v * v * e.gravity];
          const size = r * Math.min(1, .55 + v * 4) * (1 - v ** 2), tilt = turn * RAD * v - Math.PI / 2;
          mark(a, size, tilt, points, points === 4 ? .27 : .47, 1, col);
          if (points === 5) mark(a, size * .61, tilt, points, .46, 1, e.core);
        }
      }
      return [vertices, cursor];
    }

    /** 眼睛部件在这一刻的开合、视线和瞳孔大小。返回 null 表示不用画。 */
    function eyeState(a, p, eye, o, chain, report) {
      const kind = a.role, e = { t: eye.t, s: eye.s, dx: 0, dy: 0, size: 1, sizeY: 1, smiling: 0, fade: 1 };
      if (a.mask) {
        e.dx = eye.x; e.dy = eye.y; e.size = 1 + eye.u * o.scale;
        if (chain) { e.dx += chain.xy.at(-2); e.dy += chain.xy.at(-1); }
        if (a.highlight) {
          const v = smooth(clamp(eye.u / .7)), mag = 1 + (o.catchlight[2] - 1) * v;
          e.dx += e.size * (o.catchlight[0] * v + (1 - mag) * (a.probe[0] - o.origin[0]));
          e.dy += e.size * (o.catchlight[1] * v + (1 - mag) * (a.probe[1] - o.origin[1]));
          e.size *= mag;
        }
        e.sizeY = e.size;
        if (a.fit) {
          const [lo, hi, tall, offset] = a.fit, fraction = smooth(clamp((eye.u - lo) / (hi - lo)));
          e.sizeY *= lerp(1, tall, fraction); e.dy += offset * fraction;
        }
        if (a.tune) { const [x, y, sx, sy] = a.tune.window; e.dx += x; e.dy += y; e.size *= sx; e.sizeY *= sy; }
      }
      if (kind === 'window' && e.t >= 1) return null;
      if (kind === 'lower') e.fade = 1 - smooth(clamp(e.t * 1.28));
      e.smiling = smooth(clamp((e.s * e.t - .52) / .46));
      if (kind === 'joy' && (!report || e.smiling <= 0)) return null;
      if (kind === 'upper' && report && e.smiling >= 1) return null;
      return e.fade > 0 ? e : null;
    }

    /** 算出所有顶点的位置。springs 是各条链的位移，没有就不加。 */
    function deform(p, springs) {
      const m = solve(rig, p), q = angles(rig, p), st = state(rig, p), mouth = st.mouth, bones = names.map(n => m[n]);
      const { xy, uv, indices } = mesh;
      matrices = m; projected = q;
      for (const [id, e] of Object.entries(edges)) {
        const volume = q[e.base.volume], xs = [], ys = [];
        for (const [x, y, z] of e.points) { const [u, v] = projection(volume, z, x, y, e.base.pitch ?? 1); xs.push(u); ys.push(v); }
        st.eyes[id].edge = { xs, ys, sign: e.sign };
      }
      let count = 0;
      for (const a of pieces) {
        a.from = count; a.count = 0;
        let alpha = opacity(p, a) * (a.alpha ?? 1);
        if (a.hidden || (a.mouth && mouth.id !== a.id) || alpha <= 0) continue;
        const eye = st.eyes[a.eye], o = eyes[a.eye], kind = a.role, surf = q[a.volume], v = a.pitch ?? 1, far = retreat(a, surf);
        const chain = springs?.[a.spring];
        let t = 0, s = 0, dx = 0, dy = 0, size = 1, sizeY = 1, smiling = 0;
        if (eye) {
          const e = eyeState(a, p, eye, o, chain, false);
          if (!e) continue;
          ({ t, s, dx, dy, size, sizeY, smiling } = e);
          alpha *= e.fade;
        }
        a.count = a.indices.length; a.shownAlpha = alpha;
        indices.set(a.indices, count); count += a.indices.length;
        const tuned = a.tune?.matrix;
        for (let i = a.first; i < a.last; i++) {
          const j = i * 8, k = i * 7;
          let x = rest[j], y = rest[j + 1];
          if (eye) {
            const u = i * 4, high = form[u], low = form[u + 1], close = lerp(form[u + 2], form[u + 3], s), lid = lerp(high, close, t);
            if (kind === 'upper') {
              y = lid + (y - high) * (1 - .26 * clamp(t));
              if (a.target) {
                const n = (i - a.first) * 2;
                x = lerp(x, a.target[n], smiling);
                y = lerp(y, a.target[n + 1], smiling);
                uv[k + 4] = smiling;
              }
            }
            if (kind === 'joy') y += lid - form[u + 3];
            if (kind === 'lower') y += t * (close - low) * .22;
            if (kind === 'window') {
              uv[k + 4] = y - lid; uv[k + 5] = lerp(low, close, Math.max(t, 0)) - y;
              if (a.mask) {
                const sx = o.origin[0] + (x - o.origin[0] - dx) / size - a.rect[0], sy = o.origin[1] + (y - o.origin[1] - dy) / sizeY - a.rect[1];
                uv[k] = (a.u + Math.max(1, Math.min(a.rect[2] - 1, sx))) / atlasSize;
                uv[k + 1] = (a.v + Math.max(1, Math.min(a.rect[3] - 1, sy))) / atlasSize;
              }
            }
          }
          uv[k + 6] = alpha;
          if (a.mouth) { x = mouth.cx + (x - mouth.x) * mouth.sx; y = mouth.cy + (y - mouth.y) * mouth.sy; }
          if (tuned) { const u = tuned[0] * x + tuned[2] * y + tuned[4]; y = tuned[1] * x + tuned[3] * y + tuned[5]; x = u; }
          if (surf) {
            const rx = x - surf[0], ry = y - surf[1], z = rest[j + 5] - far * rest[j + 7];
            x += rx * surf[5] + z * surf[4];
            y += ry * surf[7] + v * surf[6] * (z * (1 + surf[5]) - rx * surf[4]);
          }
          // 投影后的眼白和虹膜一起让到脸部轮廓内侧，保住远侧脸颊的墨线。
          if (kind === 'window' && eye.edge) {
            const e = eye.edge;
            uv[k + 4] = Math.min(uv[k + 4], (x - curve(e.ys, e.xs, y)) * e.sign);
          }
          const b = bones[rest[j + 2]], e = bones[rest[j + 3]], w = rest[j + 4];
          let u = lerp(x * b[0] + y * b[2] + b[4], x * e[0] + y * e[2] + e[4], w);
          let h = lerp(x * b[1] + y * b[3] + b[5], x * e[1] + y * e[3] + e[5], w);
          if (chain && !a.mask) {
            const z = rest[j + 6], a0 = Math.floor(z), l = a0 * 2;
            if (chain.arc) {
              const r = chain.axes, n = l * 2, t = z - a0;
              const c = lerp(r[n], r[n + 4], t), s = lerp(r[n + 1], r[n + 5], t);
              const du = c * u - s * h + lerp(r[n + 2], r[n + 6], t);
              h += s * u + c * h + lerp(r[n + 3], r[n + 7], t); u += du;
            } else {
              u += lerp(chain.xy[l], chain.xy[l + 2], z - a0);
              h += lerp(chain.xy[l + 1], chain.xy[l + 3], z - a0);
            }
          }
          xy[2 * i] = u; xy[2 * i + 1] = h;
        }
      }
      return count;
    }

    /** 每个可见部件一个代表点：有弹簧的取末梢，其余取中心。 */
    function centers(p, springs) {
      const m = solve(rig, p), q = angles(rig, p), st = state(rig, p), mouth = st.mouth, result = {};
      for (const a of pieces) {
        if (a.hidden || (a.mouth && mouth.id !== a.id) || opacity(p, a) * (a.alpha ?? 1) <= 0) continue;
        const eye = st.eyes[a.eye], o = eyes[a.eye], kind = a.role, surf = q[a.volume], far = retreat(a, surf), chain = springs?.[a.spring];
        let [x, y] = chain && a.tip || a.middle, e = null;
        if (eye) {
          e = eyeState(a, p, eye, o, chain, true);
          if (!e) continue;
          if (a.mask) { x = o.origin[0] + (x - o.origin[0]) * e.size + e.dx; y = o.origin[1] + (y - o.origin[1]) * e.sizeY + e.dy; }
          if (kind === 'window' && !a.probe) { x = o.origin[0] + e.dx; y = o.origin[1] + e.dy; }
        }
        if (a.mouth) { x = mouth.cx; y = mouth.cy; }
        if (eye && (kind === 'upper' || kind === 'lower')) {
          const high = curve(o.x, o.top, x), close = lerp(curve(o.x, o.closed, x), curve(o.x, o.happy, x), e.s);
          if (kind === 'lower') y += e.t * (close - curve(o.x, o.bottom, x)) * .22;
          else {
            const mid = y;
            y = lerp(high, close, e.t) + (y - high) * (1 - .26 * clamp(e.t));
            if (o.stroke) {
              const h = o.stroke;
              y = lerp(y, curve(h.x, h.target, x) + (mid - curve(h.x, h.middle, x)) * curve(h.x, h.width, x), e.smiling);
              x = lerp(x, lerp(h.dest[0], h.dest[1], (x - h.x[0]) / (h.x.at(-1) - h.x[0])), e.smiling);
            }
          }
        }
        if (a.tune?.matrix) [x, y] = apply(a.tune.matrix, [x, y]);
        const [aa, bb, w] = bind(a.bind, x, y), local = projection(surf, surface(rig, a, x, y) - far * wrap(a, y), x, y, a.pitch ?? 1);
        const b = apply(m[aa], local), c = apply(m[bb], local);
        let u = lerp(b[0], c[0], w), z = lerp(b[1], c[1], w);
        if (chain && !a.mask) { u += chain.xy.at(-2); z += chain.xy.at(-1); }
        result[a.id] = [u, z];
      }
      return result;
    }

    // 不循环的动作到头就停在最后一刻，不绕回第 0 帧
    const frameIn = (clip, t) => clip.loop === false ? Math.min(clip.frames * (1 - 1e-9), Math.max(0, t * clip.fps)) : ((t * clip.fps % clip.frames) + clip.frames) % clip.frames;
    const frameOf = t => frameIn(action, t);
    function springsAt(f) {
      if (!table) return null;
      table.sample(f);
      return table.chains;
    }

    function paint(p, springs, f) {
      resize();
      const count = deform(p, springs);
      shown = { values: p, springs };
      backend.draw(mesh, count, f === null ? [sparks.back, 0] : burst(f, 'back'), f === null ? [sparks.front, 0] : burst(f, 'front'));
    }

    /** 两组通道按 g 混合（0 是 a，1 是 b），没写的通道算 0。 */
    function blend(a, b, g) {
      const out = {};
      for (const k of new Set([...Object.keys(a), ...Object.keys(b)])) {
        const x = a[k] || [], y = b[k] || [];
        out[k] = Array.from({ length: Math.max(x.length, y.length) }, (_, i) => lerp(x[i] ?? 0, y[i] ?? 0, g));
      }
      return out;
    }

    /** 换动作的过渡：上一个动作接着往下播，通道和弹簧位移按时间从它混到新动作。过渡完就丢掉。 */
    function crossfade(t, f, base, springs) {
      if (fading.start === null) fading.start = t;
      const w = (t - fading.start) / fading.length;
      if (!(w >= 0 && w < 1)) { fading = null; return base; }
      const g = w * w * (3 - 2 * w), h = frameIn(fading.action, fading.from + t - fading.start);
      if (springs && fading.table) {
        fading.table.sample(h);
        let chains = fading.table.chains;
        if (fading.table === table) {
          // 同一个动作从头再播：两边用的是同一张表，刚取的是旧时刻，先抄一份，再把这一刻的取回来
          const copy = fading.copy || (fading.copy = {});
          for (const [id, c] of Object.entries(chains)) {
            const kept = copy[id] || (copy[id] = { xy: new Float32Array(c.xy.length), axes: c.axes ? new Float32Array(c.axes.length) : null });
            kept.xy.set(c.xy);
            if (kept.axes && c.axes) kept.axes.set(c.axes);
          }
          table.sample(f);
          chains = copy;
        }
        for (const [id, c] of Object.entries(springs)) {
          const old = chains[id];
          if (!old || old.xy.length !== c.xy.length) continue;
          for (let j = 0; j < c.xy.length; j++) c.xy[j] = lerp(old.xy[j], c.xy[j], g);
          if (c.arc && old.axes) for (let j = 0; j < c.axes.length; j++) c.axes[j] = lerp(old.axes[j], c.axes[j], g);
        }
      }
      return blend(evaluate(fading.action, h), base, g);
    }

    /** 动作在某一秒的画面，可以临时顶替几个通道的数值。弹簧沿用算好的那一圈，再加上姿势差带来的偏移。 */
    function at(t, overrides) {
      const f = frameOf(t);
      let springs = springsAt(f), base = evaluate(action, f);
      if (fading) base = crossfade(t, f, base, springs);
      let p = base;
      if (overrides && Object.keys(overrides).length) {
        p = { ...base, ...overrides };
        const after = settle(rig, setup.list, p);
        if (springs) {
          const before = settle(rig, setup.list, base);
          for (const [id, c] of Object.entries(springs)) {
            if (!after[id]) continue;
            for (let j = 0; j < c.xy.length; j++) c.xy[j] += after[id].xy[j] - before[id].xy[j];
            if (c.arc) for (let j = 0; j < c.axes.length; j++) c.axes[j] += after[id].axes[j] - before[id].axes[j];
          }
        } else springs = after;
      }
      paint(p, springs, f);
    }

    let running = 0, last = 0, origin, again = () => at(last);
    function stop() { global.cancelAnimationFrame?.(running); running = 0; }
    function tick(time) {
      if (origin === undefined) origin = time;
      last = (time - origin) / 1000;
      at(last);
      running = global.requestAnimationFrame(tick);
    }
    const redraw = () => again();
    function seek(t, overrides) { stop(); last = t; again = () => at(t, overrides); again(); }
    /** 在静止骨架上摆姿势，没写的通道取 0。springs 为 true 时弹簧也落到静止位置，否则不动。 */
    function pose(values = {}, { springs = false } = {}) {
      stop();
      again = () => paint(values, springs ? settle(rig, setup.list, values) : null, null);
      again();
    }
    const probe = t => { const f = frameOf(t); return centers(evaluate(action, f), springsAt(f)); };

    async function load(parts) {
      await Promise.all([...new Set(parts.map(a => a.texture))].filter(path => !images.has(path)).map(async path => {
        const source = sourceOf(path);
        if (!source) throw Error(`缺少贴图 ${path}`);
        images.set(path, await loadImage(source));
      }));
    }

    /** 弹簧结果是不是还停在改动之前，要等 refresh() 重算。 */
    let stale = false;
    function springsChanged() { table = bake(rig, action); tables.set(source, table); stale = false; prepareEffects(); }
    /** 旧的弹簧结果还能不能套在现在的折线上。 */
    const fits = () => !table || setup.list.every(c => !table.chains[c.a.spring] || table.chains[c.a.spring].line.length === c.line.length);

    /** 换动作。没算过的要重算一整圈弹簧，大约 0.1 秒；算过的（或用 prepare 预先算好的）直接用。
     *  springs 传 false 时先沿用旧结果，停手后再调 refresh()。
     *  fade 是过渡秒数：上一个动作从最后一次 seek 的时刻接着播，下一次 seek 起按时间混到新动作。 */
    function setAction(next, { springs = true, fade = 0 } = {}) {
      const before = action, beforeTable = table;
      source = next; action = normal(next);
      if (tables.has(next)) { table = tables.get(next); stale = false; prepareEffects(); }
      else if (!springs && table && before.frames === action.frames && before.fps === action.fps) { stale = true; prepareEffects(); }
      else springsChanged();
      fading = fade > 0 ? { action: before, table: beforeTable, from: last, start: null, length: fade } : null;
      if (!fading) redraw();  // 过渡从下一次 seek 的时刻算起，这里先不画，免得拿旧动作的时刻起算
    }

    /** 预先算好几个动作的弹簧，游戏里换动作时不卡。角色数据改了要重新调用。 */
    function prepare(clips) {
      for (const clip of clips) if (!tables.has(clip)) tables.set(clip, bake(rig, normal(clip)));
    }

    /** 换角色数据。只改显隐、透明度、次序、微调时马上生效；改了网格、骨架或贴图才重建。
     *  springs 传 false 时先沿用旧的弹簧结果，等松手后再调一次 refresh()。
     *  要等贴图载入时，这期间又换过一次就以后来的为准。 */
    let asked = 0;
    function setCharacter(next, { springs = true } = {}) {
      const turn = ++asked;
      const commit = () => {
        if (turn !== asked) return;
        const before = rig, old = new Map(before.parts.map(a => [a.id, a]));
        rig = next;
        const same = before.bones === next.bones && before.volumes === next.volumes && before.eyes === next.eyes && before.mouth === next.mouth && before.responses === next.responses;
        const textures = before.parts.length !== next.parts.length || next.parts.some(a => {
          const b = old.get(a.id);
          return !b || b.texture !== a.texture || b.rect[2] !== a.rect[2] || b.rect[3] !== a.rect[3];
        });
        const light = same && !textures && before.physics === next.physics && next.parts.every(a => {
          const b = old.get(a.id);
          return a === b || [...new Set([...Object.keys(a), ...Object.keys(b)])].every(k => LIGHT.has(k) || a[k] === b[k]);
        });
        if (light) {
          const now = new Map(next.parts.map(a => [a.id, a]));
          for (const a of pieces) {
            const b = now.get(a.id);
            for (const k of LIGHT) a[k] = b[k];
            a.tune = tune(a);
          }
          pieces.sort((a, b) => a.z - b.z);
        } else {
          if (textures) uploadAtlas();
          build();
          tables = new WeakMap(); fading = null;
          if (springs || !fits()) springsChanged(); else stale = true;
          const used = new Set(next.parts.map(a => a.texture));
          for (const path of images.keys()) if (!used.has(path)) images.delete(path);
        }
        redraw();
      };
      if (next.parts.every(a => images.has(a.texture))) { commit(); return Promise.resolve(); }
      return load(next.parts).then(commit);
    }

    function setPixelRatio(value) { ratio = value; if (resize()) redraw(); }

    // ---- 给编辑器用的查询，都按最后画出来的那一帧 ----
    function alphaAt(u, v) {
      if (!alphaMap) {
        const sheet = global.document.createElement('canvas');
        sheet.width = sheet.height = atlasSize;
        const ctx = sheet.getContext('2d', { willReadFrequently: true });
        for (const a of rig.parts) ctx.drawImage(fitted(images.get(a.texture), a.rect[2], a.rect[3]), ...slots.get(a.id));
        const data = ctx.getImageData(0, 0, atlasSize, atlasSize).data;
        alphaMap = new Uint8Array(atlasSize * atlasSize);
        for (let i = 0; i < alphaMap.length; i++) alphaMap[i] = data[i * 4 + 3];
      }
      const x = Math.max(0, Math.min(atlasSize - 1, Math.floor(u * atlasSize))), y = Math.max(0, Math.min(atlasSize - 1, Math.floor(v * atlasSize)));
      return alphaMap[y * atlasSize + x];
    }

    /** 点中了哪些部件，从最上面的往下排。at 是点中的静止坐标。 */
    function pick(x, y, threshold = 40) {
      const hits = [], { xy, uv, indices } = mesh;
      for (let n = pieces.length - 1; n >= 0; n--) {
        const a = pieces[n];
        for (let t = a.from; a.count && t < a.from + a.count; t += 3) {
          const i = indices[t], j = indices[t + 1], k = indices[t + 2];
          const ax = xy[2 * i], ay = xy[2 * i + 1], bx = xy[2 * j] - ax, by = xy[2 * j + 1] - ay, cx = xy[2 * k] - ax, cy = xy[2 * k + 1] - ay;
          const area = bx * cy - by * cx;
          if (!area) continue;
          const w1 = ((x - ax) * cy - (y - ay) * cx) / area, w2 = (bx * (y - ay) - by * (x - ax)) / area;
          if (w1 < 0 || w2 < 0 || w1 + w2 > 1) continue;
          const mix = (data, stride, o) => data[i * stride + o] + (data[j * stride + o] - data[i * stride + o]) * w1 + (data[k * stride + o] - data[i * stride + o]) * w2;
          let alpha = alphaAt(mix(uv, 7, 0), mix(uv, 7, 1)) * a.shownAlpha;
          const z = mix(uv, 7, 2);
          if (z >= 0) {
            if (z > 0) alpha *= alphaAt(z, mix(uv, 7, 3)) / 255;
            alpha *= clamp(Math.min(mix(uv, 7, 4), mix(uv, 7, 5)) + .5);
          }
          if (alpha >= threshold) { hits.push({ id: a.id, at: [mix(rest, 8, 0), mix(rest, 8, 1)] }); break; }
        }
      }
      return hits;
    }

    /** 一个部件变形后的网格：(columns + 1) × (rows + 1) 个顶点，静止时均匀铺满 rect。没画出来时返回 null。 */
    function geometry(id) {
      const a = pieces.find(b => b.id === id);
      if (!a || !a.count) return null;
      const [columns, rows, ...rect] = a.grid;
      return { xy: mesh.xy.slice(a.first * 2, a.last * 2), indices: a.indices.map(i => i - a.first), columns, rows, rect };
    }

    /** 变形后的弹簧折线。 */
    function chain(id) {
      const c = setup.chains[id];
      if (!c) return null;
      const n = c.line.length, path = new Float64Array(2 * n), moved = shown.springs?.[id];
      trace(c, matrices, projected, path, 0);
      return c.line.map((_, r) => [path[2 * r] + (moved?.xy[2 * r] || 0), path[2 * r + 1] + (moved?.xy[2 * r + 1] || 0)]);
    }

    /** 每根骨头的关节位置；有长度的骨头带另一端。 */
    function skeleton() {
      const ends = new Map(rig.bones.filter(b => b.kind === 'ik').map(b => [b.second, b]));
      const list = rig.bones.map(b => {
        const from = apply(matrices[b.id], b.at), to = b.kind === 'ik' ? b.hinge : b.kind === 'span' ? b.to : null;
        return { id: b.id, parent: b.parent || null, at: from, to: to && apply(matrices[b.id], to) };
      });
      for (const [id, b] of ends) list.push({ id, parent: b.id, at: apply(matrices[id], b.hinge), to: apply(matrices[id], b.to) });
      return list;
    }

    const onResize = () => { if (!ratio && resize()) redraw(); };
    const onLost = event => event.preventDefault();
    const onRestored = () => { backend = choose(); atlasSize = 0; uploadAtlas(); backend.geometry(mesh); redraw(); };
    function destroy() {
      stop();
      global.removeEventListener?.('resize', onResize);
      canvas.removeEventListener?.('webglcontextlost', onLost);
      canvas.removeEventListener?.('webglcontextrestored', onRestored);
      backend.release();
      images.clear();
    }

    resize();
    await load(rig.parts);
    uploadAtlas();
    build();
    springsChanged();
    global.addEventListener?.('resize', onResize);
    canvas.addEventListener?.('webglcontextlost', onLost);
    canvas.addEventListener?.('webglcontextrestored', onRestored);
    seek(0);
    if (options.autoplay !== false) { origin = undefined; again = () => at(last); running = global.requestAnimationFrame(tick); }
    return {
      seek, pose, probe, redraw, setAction, prepare, setCharacter, setPixelRatio, pick, geometry, chain, skeleton, destroy,
      refresh() { springsChanged(); redraw(); },
      get renderer() { return backend.kind; },
      get stale() { return stale; },
      get fading() { return fading !== null; },
    };
  }

  global.MeshPlayer = { create, solve, evaluate, sample, read, bake, locate, settle: (rig, values) => settle(rig, chainsOf(rig).list, values) };
})(globalThis);
