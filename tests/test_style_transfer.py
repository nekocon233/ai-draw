"""风格迁移：图像处理、文件、接口归属和排队（假的 GPT Image）。"""
import asyncio
import base64
import importlib
import io
import unittest
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import numpy as np
import openai
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from agent_bridge_support import add_users, memory_database, temporary_storage
from server.ai_draw_service import get_ai_draw_service
from server.auth import get_current_user
from server.database import get_db
from server.generation.events import EventPublisher
from server.models import StyleCandidate, StyleProject, StyleTarget
from server.style import compose, imaging, prompt, runner, store, views
from server.style.store import StyleError


def shapes(size=(220, 160), boxes=((20, 30, 100, 130),), outline=(0, 0, 0), fill=(240, 150, 150), width=6, scale=1.0,
           background=(0, 0, 0, 0), detail=True):
    """透明底上画几个带描线的椭圆，里面再画一道线。scale 整张放大，模拟分辨率不同的新图。"""
    image = Image.new('RGBA', (round(size[0] * scale), round(size[1] * scale)), background)
    draw = ImageDraw.Draw(image)
    for box in boxes:
        left, top, right, bottom = (round(value * scale) for value in box)
        draw.ellipse((left, top, right, bottom), fill=fill + (255,), outline=outline + (255,), width=max(1, round(width * scale)))
        if detail:
            middle = (top + bottom) // 2
            draw.line((left + (right - left) // 4, middle, right - (right - left) // 4, middle), fill=outline + (255,), width=max(1, round(width * scale * 0.6)))
    return image


def png(image):
    return imaging.png_bytes(image)


def b64(image):
    return base64.b64encode(png(image)).decode('ascii')


class ImagingTests(unittest.TestCase):
    def test_objects_are_split_paired_and_aligned(self):
        boxes = ((20, 30, 100, 130), (140, 20, 230, 140), (270, 40, 350, 140))
        old = shapes((380, 170), boxes)
        ImageDraw.Draw(old).ellipse((104, 30, 112, 38), fill=(0, 0, 0, 255))  # 小发饰：归到最近的大块
        new = Image.new('RGBA', (600, 260), (0, 0, 0, 0))
        new.alpha_composite(shapes((380, 170), boxes, outline=(120, 20, 10), scale=1.5), (10, 5))
        old_pieces, new_pieces = imaging.split_objects(old), imaging.split_objects(new)
        self.assertEqual((len(old_pieces), len(new_pieces)), (3, 3))
        self.assertGreaterEqual(old_pieces[0].box[2], 112)  # 发饰在第一块里
        pairs = imaging.pair_pieces(old_pieces, new_pieces)
        self.assertEqual([round(a.center[0]) < round(b.center[0]) for (a, _), (b, _) in zip(pairs, pairs[1:])], [True, True])
        for old_piece, new_piece in pairs:
            aligned, align = imaging.align_pair(old_piece.image, new_piece.image)
            self.assertEqual(aligned.size, old_piece.image.size)
            self.assertAlmostEqual(align['s'], 1 / 1.5, delta=0.02)
            self.assertGreater(align['iou'], 0.93)

    def test_manual_alignment_is_measured(self):
        old, new = shapes(), shapes(outline=(120, 20, 10))
        _, auto = imaging.align_pair(old, new)
        _, moved = imaging.align_pair(old, new, {'s': 1.0, 'dx': 12, 'dy': 0})
        self.assertGreater(auto['iou'], 0.98)
        self.assertLess(moved['iou'], auto['iou'])
        self.assertEqual((moved['dx'], moved['dy']), (12.0, 0.0))

    def test_white_background_is_understood_and_noise_is_refused(self):
        white = shapes(background=(255, 255, 255, 255))
        pieces = imaging.split_objects(white.convert('RGB').convert('RGBA'))
        self.assertEqual(len(pieces), 1)
        self.assertEqual(pieces[0].image.getchannel('A').getextrema(), (0, 255))
        noise = Image.fromarray(np.random.default_rng(1).integers(0, 255, (120, 120, 3), dtype=np.uint8)).convert('RGBA')
        with self.assertRaisesRegex(ValueError, '背景'):
            imaging.split_objects(noise)

    def test_scale_follows_the_old_line_width(self):
        self.assertEqual(imaging.group_scale([6.88]), 1.25)
        self.assertEqual(imaging.group_scale([None]), round(imaging.TARGET_LINE / imaging.DEFAULT_LINE, 3))
        self.assertEqual(imaging.group_scale([2.0]), imaging.MAX_SCALE)
        self.assertEqual(imaging.group_scale([7.0], override=0.5), 0.5)
        self.assertEqual(imaging.fit_scale((400, 300), 1.25), 1.25)
        self.assertEqual(imaging.fit_scale((2000, 500), 1.25), 0.5)

    def test_round_trip_crops_the_target_region_back(self):
        target = shapes()
        canvas, alpha, placement = imaging.place(target, 1.25)
        self.assertEqual(canvas.size, (imaging.CANVAS, imaging.CANVAS))
        back = imaging.crop_region(np.array(canvas), placement, target.size)
        self.assertEqual((back.size, back.mode), (target.size, 'RGB'))
        original, result = np.array(target), np.array(back).astype(int)
        solid = original[..., 3] == 255
        self.assertLess(np.abs(result[solid] - original[solid, :3]).mean(), 8)
        self.assertGreater(result[original[..., 3] == 0].mean(), 250)  # 透明处是模型的白底

    def test_identical_output_is_clean_and_problems_are_found(self):
        old_ink = imaging.ink_lab(shapes())
        new_ink = imaging.ink_lab(shapes(outline=(140, 20, 10)))
        target = shapes()
        canvas, alpha, placement = imaging.place(target, 1.25)
        source = np.array(canvas)
        same = imaging.measure(source, source, alpha, 1.25, (old_ink, new_ink))
        self.assertEqual((same['iou'], same['line_shift'], same['kept']), (1.0, 0.0, 1.0))
        self.assertEqual([flag['code'] for flag in imaging.problems(same, 1.25)], ['unchanged'])  # 线还是黑的
        recoloured = np.array(imaging.place(shapes(outline=(140, 20, 10)), 1.25)[0])
        good = imaging.measure(source, recoloured, alpha, 1.25, (old_ink, new_ink))
        self.assertEqual(imaging.problems(good, 1.25), [])
        shifted = imaging.measure(source, np.roll(recoloured, 8, axis=1), alpha, 1.25, (old_ink, new_ink))
        self.assertIn('shifted', [flag['code'] for flag in imaging.problems(shifted, 1.25)])
        extra = recoloured.copy()
        extra[60:160, 60:160] = (120, 20, 10)
        self.assertIn('extra', [flag['code'] for flag in imaging.problems(imaging.measure(source, extra, alpha, 1.25), 1.25)])
        self.assertIn('large', [flag['code'] for flag in imaging.problems(good, 0.5)])
        self.assertLess(imaging.rank(good, []), imaging.rank(shifted, imaging.problems(shifted, 1.25)))

    def test_whole_image_shift_is_moved_back(self):
        target = shapes()
        canvas, alpha, _ = imaging.place(target, 1.25)
        recoloured = np.array(imaging.place(shapes(outline=(140, 20, 10)), 1.25)[0])
        shifted = np.full_like(recoloured, 255)
        shifted[3:, 4:] = recoloured[:-3, :-4]  # 往右 4、往下 3 个画布像素
        output, metrics = imaging.settle(np.array(canvas), shifted, alpha, 1.25)
        self.assertAlmostEqual(metrics['corrected'][0], 3.2, delta=0.2)
        self.assertAlmostEqual(metrics['corrected'][1], 2.4, delta=0.2)
        self.assertLess(metrics['line_shift'], 0.3)
        self.assertNotIn('shifted', [flag['code'] for flag in imaging.problems(metrics, 1.25)])
        self.assertLess(np.abs(output.astype(int) - recoloured).mean(), 2)
        _, far = imaging.settle(np.array(canvas), np.roll(recoloured, 40, axis=1), alpha, 1.25)
        self.assertNotIn('corrected', far)  # 挪得太远多半是画错了，不动
        _, clean = imaging.settle(np.array(canvas), recoloured, alpha, 1.25)
        self.assertNotIn('corrected', clean)

    def test_new_line_along_a_cut_is_flagged(self):
        whole = shapes(size=(200, 160), boxes=((20, 20, 180, 140),), detail=False)
        cut = np.array(whole)
        cut[:, 100:, 3] = 0  # 右半边切掉：切口上没有描线
        target = Image.fromarray(cut, 'RGBA')
        canvas, alpha, placement = imaging.place(target, 1.25)
        output = canvas.copy()
        x = placement.offset[0] + round(100 * 1.25) - 4
        ImageDraw.Draw(output).line((x, placement.offset[1] + 30, x, placement.offset[1] + 170), fill=(120, 20, 10), width=7)
        metrics = imaging.measure(np.array(canvas), np.array(output), alpha, 1.25)
        self.assertGreater(metrics['cut_ink'], imaging.CUT_LIMIT)
        self.assertIn('cut', [flag['code'] for flag in imaging.problems(metrics, 1.25)])
        clean = imaging.measure(np.array(canvas), np.array(canvas), alpha, 1.25)
        self.assertLess(clean['cut_ink'], imaging.CUT_LIMIT)

    def test_large_examples_are_cropped_to_the_same_window(self):
        old = shapes(size=(1400, 900), boxes=((40, 40, 400, 400), (900, 300, 1380, 880)))
        new = shapes(size=(1400, 900), boxes=((40, 40, 400, 400), (900, 300, 1380, 880)), outline=(140, 20, 10))
        old_canvas, new_canvas = imaging.example_canvases(old, new, 1.0)
        self.assertEqual(old_canvas.size, (imaging.CANVAS, imaging.CANVAS))
        same = imaging.border_mask(np.array(old_canvas)) == imaging.border_mask(np.array(new_canvas))
        self.assertGreater(same.mean(), 0.99)
        left = imaging.densest_window(old, (1000, 900))[0]
        self.assertTrue(380 <= left <= 400, left)  # 右下那个更大、线更多，整个框进来

    def test_output_canvas_accepts_other_sizes(self):
        self.assertEqual(imaging.output_canvas(Image.new('RGBA', (1254, 1254), (0, 0, 0, 0))).shape, (1024, 1024, 3))
        letterboxed = imaging.output_canvas(Image.new('RGB', (1536, 1024), (10, 10, 10)))
        self.assertEqual(tuple(letterboxed[0, 0]), (255, 255, 255))


WINE, PINK = (90, 30, 25), (240, 150, 150)


def lab(rgb):
    return compose.to_lab(np.array([[rgb]], np.float32))[0, 0]


def drawn(original, ink=WINE):
    """假装是模型画的：原图铺在白底上，黑线换成 ink。返回 float 的 RGB 和线的位置，测试再往上加毛病。"""
    rgb = compose.over_white(np.array(original))
    dark = rgb.sum(axis=2) < 200
    rgb[dark] = ink
    return rgb, dark


def picture(rgb):
    return Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8))


class ComposeTests(unittest.TestCase):
    def test_alpha_is_the_original_and_texture_is_flattened(self):
        original = shapes(size=(220, 170), boxes=((20, 20, 200, 150),))
        rgb, dark = drawn(original)
        inside = (np.array(original)[..., 3] == 255) & ~dark
        stripes = np.zeros(dark.shape, bool)
        stripes[:, ::5] = True
        rgb[inside & stripes] -= 22  # 模型在填色里加的排线
        rgb[inside] += np.random.default_rng(3).normal(0, 6, (int(inside.sum()), 1))  # 和颗粒
        out, info = compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings(colors='original'))
        result = np.array(out)
        np.testing.assert_array_equal(result[..., 3], np.array(original)[..., 3])
        core = inside & ~compose.dilate(dark, 8)
        self.assertGreater(core.sum(), 1000)
        self.assertLess(result[core, :3].astype(float).std(axis=0).max(), 1.0)
        self.assertLess(np.abs(result[core, :3].astype(float).mean(axis=0) - PINK).max(), 2)
        middle = dark & ~compose.dilate(~dark, 1)
        self.assertLess(np.abs(result[middle, :3].astype(float).mean(axis=0) - WINE).max(), 8)  # 线用模型画的
        self.assertEqual(info['mode'], 'compose')

    def test_specks_and_lines_along_cuts_are_dropped(self):
        whole = np.array(shapes(size=(200, 160), boxes=((20, 20, 180, 140),), detail=False))
        whole[:, 100:, 3] = 0  # 右半边切掉：切口上没有描线
        original = Image.fromarray(whole, 'RGBA')
        rgb, _ = drawn(original)
        rgb[30:130, 95:99] = WINE  # 模型沿切口补的线
        specks = ((60, 50), (90, 70), (75, 40))
        for y, x in specks:
            rgb[y:y + 2, x:x + 2] = WINE  # 填色里的散点
        out, info = compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings())
        result = np.array(out).astype(float)
        self.assertLess(np.abs(result[40:120, 95:99, :3] - PINK).max(), 3)
        for y, x in specks:
            self.assertLess(np.abs(result[y:y + 2, x:x + 2, :3] - PINK).max(), 3)
        self.assertGreater(info['dropped'], 0)
        np.testing.assert_array_equal(result[..., 3], whole[..., 3])

    def test_missing_lines_come_back_and_black_blocks_take_the_new_ink(self):
        original = shapes(size=(220, 170), boxes=((20, 20, 200, 150),))
        ImageDraw.Draw(original).ellipse((120, 35, 160, 70), fill=(0, 0, 0, 255))  # 一大块黑（眼睛）
        rgb, dark = drawn(original)
        inner = dark.copy()
        inner[:70] = inner[100:] = False
        inner[:, :50] = inner[:, 170:] = False  # 中间那道线
        rgb[inner] = PINK  # 模型漏画了
        palette = compose.Palette(np.zeros((0, 3), np.float32), np.zeros((0, 3), np.float32), np.zeros(0, np.float32),
                                  ink=lab(WINE), ink_old=lab((0, 0, 0)))
        kept, info = compose.compose(original, picture(rgb), palette, compose.Settings(colors='original'))
        bare, _ = compose.compose(original, picture(rgb), palette, compose.Settings(colors='original', restore=False))
        middle = inner & ~compose.dilate(~inner, 1)
        self.assertLess(np.array(kept)[middle, :3].astype(float).sum(axis=1).mean(), 300)
        self.assertLess(np.abs(np.array(bare)[middle, :3].astype(float) - PINK).max(), 10)
        self.assertGreater(info['restored'], 0.02)
        for image in (kept, bare):
            eye = np.array(image)[48:58, 135:145, :3].astype(float)
            self.assertLess(np.abs(eye - WINE).max(), 8)  # 新画风里没有纯黑

    def test_palette_follows_the_majority_and_skips_redesigns(self):
        grey, blue, orange = (173, 168, 185), (133, 140, 190), (250, 200, 120)

        def pair(fill, box):
            return shapes(boxes=(box,), fill=grey), shapes(boxes=(box,), fill=fill, outline=WINE)

        palette = compose.Palette.learn([pair(blue, (20, 20, 200, 150)), pair(blue, (30, 20, 190, 150)), pair(orange, (80, 50, 150, 110))])
        self.assertLess(np.linalg.norm(palette.map(lab(grey)[None, None])[0, 0] - lab(blue)), 1.5)
        green = lab((10, 200, 30))
        np.testing.assert_allclose(palette.map(green[None, None])[0, 0], green, atol=0.2)
        self.assertLess(np.linalg.norm(palette.ink - lab(WINE)), 3)
        self.assertLess(palette.ink_old[0], 10)
        self.assertEqual(len(palette.changes()), 1)
        kept = compose.Palette.learn([pair(blue, (20, 20, 200, 150))]).map(lab(grey)[None, None], fills=False)[0, 0]
        self.assertLess(np.linalg.norm(kept - lab(grey)), 0.5)  # 「保持原图颜色」

    def test_reference_colours_win_and_unknown_colours_follow_the_model(self):
        # 参考图里有棕色（没变），没有紫色；模型把棕色画成了橙色，把紫色画成了蓝色
        brown, purple, orange, blue = (169, 77, 34), (150, 90, 170), (250, 130, 40), (90, 110, 220)
        original = Image.new('RGBA', (200, 120), (0, 0, 0, 0))
        draw = ImageDraw.Draw(original)
        draw.rectangle((10, 10, 99, 109), fill=brown + (255,))
        draw.rectangle((100, 10, 189, 109), fill=purple + (255,))
        rgb = compose.over_white(np.array(original))
        rgb[10:110, 10:100] = orange
        rgb[10:110, 100:190] = blue
        palette = compose.Palette(lab(brown)[None], lab(brown)[None], np.ones(1, np.float32))
        result = np.array(compose.compose(original, picture(rgb), palette, compose.Settings())[0]).astype(float)
        self.assertLess(np.abs(result[30:90, 30:80, :3].mean(axis=(0, 1)) - brown).max(), 3)  # 参考图说棕色不变
        self.assertLess(np.abs(result[30:90, 120:170, :3].mean(axis=(0, 1)) - blue).max(), 3)  # 参考图里没有的听模型的
        model = np.array(compose.compose(original, picture(rgb), palette, compose.Settings(colors='model'))[0]).astype(float)
        self.assertLess(np.abs(model[30:90, 30:80, :3].mean(axis=(0, 1)) - orange).max(), 3)
        self.assertEqual(palette.trust(np.stack([lab(brown), lab(purple)])[None]).round(2).tolist(), [[1.0, 0.0]])

    def test_white_stays_white_when_following_the_references(self):
        # 泡泡：原图里面是纯白；模型画了边上发粉的渐变
        original = Image.new('RGBA', (120, 120), (0, 0, 0, 0))
        ImageDraw.Draw(original).rectangle((10, 10, 109, 109), fill=(255, 255, 255, 255))
        rgb = compose.over_white(np.array(original))
        yy, xx = np.mgrid[0:120, 0:120]
        edge = np.clip(np.hypot(yy - 60, xx - 60) / 50.0, 0, 1)[..., None]
        rgb[10:110, 10:110] = (255 - 40 * edge * np.array((0.2, 1.0, 0.8)))[10:110, 10:110]
        result = np.array(compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings())[0]).astype(float)
        self.assertGreater(result[30:90, 30:90, :3].min(), 252)

    def test_model_colours_are_flat_per_colour_and_texture_brings_them_back(self):
        original = shapes(size=(220, 170), boxes=((20, 20, 200, 150),))
        ImageDraw.Draw(original).ellipse((120, 40, 170, 80), fill=(250, 240, 200, 255))  # 第二种颜色：奶白
        rgb, dark = drawn(original)
        source = np.array(original)
        pink = (np.abs(source[..., :3].astype(int) - PINK).max(axis=2) == 0) & (source[..., 3] == 255)
        cream = (np.abs(source[..., :3].astype(int) - (250, 240, 200)).max(axis=2) == 0)
        orange, yellow = np.array((250, 130, 40), float), np.array((255, 250, 150), float)
        rgb[pink] = orange + np.random.default_rng(5).normal(0, 6, (int(pink.sum()), 1))  # 模型换了颜色，还带颗粒
        rgb[cream] = yellow
        rgb[60:63, 40:110] = WINE  # 填色里一道模型的排线，离原图的线远
        out, _ = compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings(colors='model'))
        result = np.array(out).astype(float)
        core = pink & ~compose.dilate(dark, 8) & ~compose.dilate(rgb.sum(axis=2) < 300, 3)
        self.assertLess(np.abs(result[core, :3].mean(axis=0) - orange).max(), 4)  # 用模型的颜色
        self.assertLess(result[core, :3].std(axis=0).max(), 1.0)  # 整块平涂
        inner = cream & ~compose.dilate(~cream, 3)
        self.assertLess(np.abs(result[inner, :3].mean(axis=0) - yellow).max(), 4)
        self.assertLess(np.abs(result[60:63, 50:100, :3] - orange).max(), 25)  # 排线不是颜色
        textured, _ = compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings(colors='model', texture=1.0))
        textured = np.array(textured).astype(float)
        self.assertLess(np.abs(textured[core, :3] - rgb[core]).mean(), 2)  # 纹理拉满就是模型画的填色原样
        self.assertGreater(textured[60:63, 50:100, :3].sum(axis=2).min(), 300)  # 被去掉的线不会跟着纹理回来
        np.testing.assert_array_equal(textured[..., 3], source[..., 3])

    def test_nearly_equal_original_colours_take_one_model_colour(self):
        # 原图左右两半差 1 个色值，看着是一种红；模型只在右半边画了高光
        original = Image.new('RGBA', (200, 120), (0, 0, 0, 0))
        draw = ImageDraw.Draw(original)
        draw.rectangle((10, 10, 99, 109), fill=(246, 92, 89, 255))
        draw.rectangle((100, 10, 189, 109), fill=(246, 93, 90, 255))
        rgb = compose.over_white(np.array(original))
        rgb[10:110, 10:100] = (250, 120, 60)
        rgb[10:110, 100:190] = (252, 150, 110)
        result = np.array(compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings(colors='model'))[0]).astype(float)
        left, right = result[30:90, 30:90, :3].mean(axis=(0, 1)), result[30:90, 120:180, :3].mean(axis=(0, 1))
        self.assertLess(np.abs(left - right).max(), 1.5)  # 不会多出一条原图没有的分界

    def test_model_colours_fall_back_where_the_model_only_drew_lines(self):
        # 特效：原图是浅色描边、没有黑线；模型把描边画成了深色线，填色换得更黄
        light, fill_old, fill_new = (230, 170, 80), (250, 240, 120), (255, 225, 40)
        original = Image.new('RGBA', (160, 160), (0, 0, 0, 0))
        ImageDraw.Draw(original).ellipse((20, 20, 140, 140), fill=fill_old + (255,), outline=light + (255,), width=6)
        source = np.array(original)
        rgb = compose.over_white(source)
        band = (np.abs(source[..., :3].astype(int) - light).max(axis=2) == 0) & (source[..., 3] == 255)
        body = (np.abs(source[..., :3].astype(int) - fill_old).max(axis=2) == 0)
        rgb[band] = WINE
        rgb[body] = fill_new
        result = np.array(compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings(colors='model'))[0]).astype(float)
        middle = band & ~compose.dilate(~band, 1)
        self.assertLess(np.abs(result[middle, :3].mean(axis=0) - light).max(), 6)  # 描边保持原样，没有变成深线
        inner = body & ~compose.dilate(~body, 4)
        self.assertLess(np.abs(result[inner, :3].mean(axis=0) - fill_new).max(), 4)

    def test_half_transparent_parts_take_the_colour_under_the_white(self):
        shade = (120, 80, 40)
        original = Image.new('RGBA', (120, 120), (0, 0, 0, 0))
        ImageDraw.Draw(original).rectangle((20, 20, 100, 100), fill=shade + (191,))  # 影子：75% 不透明
        rgb = compose.over_white(np.array(original))  # 模型看到的是叠在白底上的样子，原样画回来
        result = np.array(compose.compose(original, picture(rgb), compose.Palette.empty(), compose.Settings(colors='model'))[0]).astype(float)
        self.assertLess(np.abs(result[40:80, 40:80, :3].mean(axis=(0, 1)) - shade).max(), 4)
        self.assertEqual(int(result[60, 60, 3]), 191)

    def test_settings_are_read_safely_and_keys_follow_the_examples(self):
        self.assertEqual(compose.Settings.read({}), compose.Settings())
        self.assertEqual(compose.Settings().colors, 'examples')  # 2026-12-17 用户定的：颜色尽量照参考图的变化
        self.assertEqual(compose.Settings.read({'post': {'colors': 'model'}}).colors, 'model')
        odd = compose.Settings.read({'post': {'mode': 'bad', 'colors': 'original', 'texture': 'x', 'restore': False}})
        self.assertEqual((odd.mode, odd.colors, odd.texture, odd.restore), ('compose', 'original', 0.0, False))
        self.assertEqual(compose.Settings.read({'post': {'texture': 7}}).texture, 1.0)
        one, two = (('refs/a_old.png', 'refs/a_new.png'),), (('refs/b_old.png', 'refs/b_new.png'),)
        self.assertNotEqual(compose.wanted(compose.Settings(), one), compose.wanted(compose.Settings(), two))
        self.assertNotIn('palette', compose.wanted(compose.Settings(mode='raw'), one))

    def test_raw_mode_keeps_the_model_picture(self):
        original = shapes()
        out, info = compose.compose(original, Image.new('RGB', original.size, (10, 200, 30)), compose.Palette.empty(), compose.Settings(mode='raw'))
        result = np.array(out)
        np.testing.assert_array_equal(result[..., 3], np.array(original)[..., 3])
        self.assertEqual(tuple(result[80, 60, :3]), (10, 200, 30))
        self.assertEqual(info, {'mode': 'raw'})

    def test_problems_keep_only_what_still_needs_a_look(self):
        metrics = {'line_shift': 3.0, 'shift': [0, 0], 'iou': 0.9, 'kept': 0.5, 'cut_ink': 0.9, 'extra_area': 999, 'area': 100}
        codes = [flag['code'] for flag in compose.problems(metrics, {'restored': 0.3}, 0.5, compose.Settings())]
        self.assertEqual(codes, ['shifted', 'large', 'lost'])
        self.assertEqual([flag['code'] for flag in compose.problems(metrics, {'restored': 0.05}, 1.25, compose.Settings())], ['shifted'])
        raw = [flag['code'] for flag in compose.problems(metrics, {}, 1.25, compose.Settings(mode='raw'))]
        self.assertEqual(raw, ['shifted', 'lost', 'cut', 'extra'])


class PromptAndStoreTests(unittest.TestCase):
    def test_prompt_lists_every_pair_and_strips_mentions(self):
        one = prompt.build(1, '描线换成深酒红色 <image2>@图片3。')
        self.assertIn('<image2> 和 <image3>', one)
        self.assertIn('描线换成深酒红色', one)
        self.assertNotIn('@图片3', one)
        self.assertEqual(one.count('。'), 3)
        three = prompt.build(3)
        self.assertIn('<image6> → <image7>', three)
        self.assertIn('改成新画风。', three)
        with self.assertRaises(ValueError):
            prompt.build(4)

    def test_describe_asks_with_both_pictures(self):
        calls = []
        model = SimpleNamespace(complete=lambda text, **options: calls.append(options) or '“描线改成深酒红色的蜡笔线，色块加细颗粒。”')
        self.assertEqual(prompt.describe(png(shapes()), png(shapes()), model), '描线改成深酒红色的蜡笔线，色块加细颗粒。')
        self.assertEqual(len(calls[0]['images']), 2)
        self.assertTrue(calls[0]['images'][0].startswith('data:image/png;base64,'))

    def test_names_are_cleaned_and_unsafe_ones_refused(self):
        self.assertEqual(store.safe_name('角色\\Buro\\arm.PNG'), '角色/Buro/arm.PNG')
        self.assertEqual(store.safe_name('C:\\work\\a.png'), 'work/a.png')
        self.assertEqual(store.safe_name('/./a/b.png'), 'a/b.png')
        for bad in ('../a.png', 'a/../../b.png', 'a.jpg', '', '/'):
            with self.assertRaises(StyleError):
                store.safe_name(bad)

    def test_zip_keeps_folders_skips_junk_and_reads_gbk_names(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('pack/a.png', png(shapes()))
            archive.writestr('pack/sub/b.png', png(shapes()))
            archive.writestr('__MACOSX/pack/._a.png', b'x')
            archive.writestr('pack/.hidden.png', b'x')
            archive.writestr('pack/readme.txt', b'x')
            archive.writestr('XXXX.png', png(shapes()))
        # Windows 压缩的包：文件名是 GBK 字节，没有 UTF-8 标记
        data = buffer.getvalue().replace(b'XXXX.png', '手臂.png'.encode('gbk'))
        names = [name for name, _ in store.unzip_pngs(data)]
        self.assertEqual(names, ['pack/a.png', 'pack/sub/b.png', '手臂.png'])
        evil = io.BytesIO()
        with zipfile.ZipFile(evil, 'w') as archive:
            archive.writestr('../evil.png', png(shapes()))
        with self.assertRaises(StyleError):
            store.unzip_pngs(evil.getvalue())
        with self.assertRaises(StyleError):
            store.unzip_pngs(b'not a zip')

    def test_images_are_checked(self):
        with self.assertRaises(StyleError):
            store.open_image(b'xx', '目标')
        with self.assertRaises(StyleError):
            store.open_image(png(Image.new('RGBA', (store.MAX_EDGE + 1, 2))), '目标')
        jpeg = io.BytesIO()
        Image.new('RGB', (10, 10), 'white').save(jpeg, format='JPEG')
        with self.assertRaises(StyleError):
            store.open_image(jpeg.getvalue(), '目标')
        self.assertEqual(store.open_image(jpeg.getvalue(), '旧图', ('PNG', 'JPEG')).mode, 'RGBA')


class StyleCase(unittest.TestCase):
    def setUp(self):
        self.engine, self.sessions = memory_database(self)
        add_users(self.sessions, 'one', 'two')
        self.storage = temporary_storage(self)
        patcher = patch('server.style.store.get_file_storage', return_value=self.storage)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user, self.events = 1, []
        publisher = EventPublisher()
        publisher.subscribe(self.events.append)
        app = FastAPI()
        app.include_router(importlib.import_module('server.api.style').router, prefix='/api')

        def database():
            with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=self.user, username=f'user{self.user}')
        app.dependency_overrides[get_ai_draw_service] = lambda: SimpleNamespace(events=publisher)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def call(self, method, path, expect=200, **options):
        response = self.client.request(method, f'/api/style{path}', **options)
        self.assertEqual(response.status_code, expect, response.text)
        return response.json()

    def project(self, name='MMG'):
        return self.call('POST', '/projects', json={'name': name})

    def group(self, project_id, name='角色', old=None, new=None):
        old = old or shapes()
        new = new or shapes(outline=(140, 20, 10))
        files = {'old': ('old.png', png(old), 'image/png'), 'new': ('new.png', png(new), 'image/png')}
        return self.call('POST', f'/projects/{project_id}/groups', files=files, data={'name': name})

    def targets(self, project_id, names=('a.png', 'b.png'), expect=200):
        files = [('files', (name.rsplit('/', 1)[-1], png(shapes()), 'image/png')) for name in names]
        return self.call('POST', f'/projects/{project_id}/targets', expect=expect, files=files, data={'paths': list(names)})

    def folder(self, project_id, user=1):
        return self.storage.upload_dir / 'style' / str(user) / project_id

    def finished(self, pid, target_id, flags=(), metrics=None):
        """直接放一个转好的候选进去（不经过排队）。"""
        folder = self.folder(pid)
        file = store.save(folder, 'cands', 'stc_' + 'a' * 24, png(shapes(outline=(140, 20, 10))))
        candidate_id = store.new_id('stc')
        with self.sessions() as db:
            db.add(StyleCandidate(candidate_id=candidate_id, target_id=target_id, project_id=pid, user_id=1, status='done', file=file,
                                  thumbnail=file, metrics=metrics or {'line_shift': 0.5, 'shift': [0, 0]}, flags=list(flags)))
            db.commit()
        return candidate_id


class StyleApiTests(StyleCase):
    def test_projects_belong_to_their_owner(self):
        project = self.project()
        self.assertEqual(self.project()['name'], 'MMG 2')
        self.assertEqual([item['name'] for item in self.call('GET', '/projects')['projects']], ['MMG 2', 'MMG'])
        self.user = 2
        self.assertEqual(self.call('GET', '/projects')['projects'], [])
        self.call('GET', f"/projects/{project['project_id']}", expect=404)
        self.call('POST', f"/projects/{project['project_id']}/run", expect=404, json={})
        self.call('DELETE', f"/projects/{project['project_id']}", expect=404)
        self.call('GET', '/projects/stp_nonsense', expect=404)

    def test_groups_split_align_and_adopt_waiting_targets(self):
        project = self.project()
        pid = project['project_id']
        self.targets(pid, ['chars/a.png'])
        self.assertIsNone(self.call('GET', f'/projects/{pid}')['targets'][0]['group_id'])
        boxes = ((20, 30, 100, 130), (140, 20, 230, 140))
        detail = self.group(pid, old=shapes((260, 170), boxes), new=shapes((260, 170), boxes, outline=(140, 20, 10)))
        group = detail['groups'][0]
        self.assertEqual((group['name'], len(group['examples']), group['usable']), ('角色', 2, 2))
        example = group['examples'][0]
        self.assertGreater(example['align']['iou'], 0.95)
        self.assertTrue(example['enabled'])
        for key in ('old', 'new', 'raw', 'lines'):
            self.assertTrue((self.folder(pid) / example[key]).is_file(), key)
        self.assertEqual(detail['targets'][0]['group_id'], group['id'])
        self.assertIsNotNone(detail['targets'][0]['scale'])
        moved = self.call('PATCH', f"/projects/{pid}/groups/{group['id']}", json={
            'name': '主角', 'notes': '描线换成深酒红色 <image2>', 'enabled': {example['id']: False},
            'align': {example['id']: {'s': 1.0, 'dx': 10, 'dy': 0}}, 'order': [group['examples'][1]['id']]})['groups'][0]
        self.assertEqual((moved['name'], moved['notes'], moved['usable']), ('主角', '描线换成深酒红色', 1))
        self.assertEqual(moved['examples'][1]['id'], example['id'])
        self.assertEqual(moved['examples'][1]['align']['dx'], 10.0)
        self.assertFalse((self.folder(pid) / example['new']).exists())  # 旧的对齐图删了
        added = self.call('POST', f"/projects/{pid}/groups/{group['id']}/examples",
                          files={'old': ('o.png', png(shapes()), 'image/png'), 'new': ('n.png', png(shapes(outline=(140, 20, 10))), 'image/png')})
        self.assertEqual(len(added['groups'][0]['examples']), 3)
        broken = {'old': ('o.png', b'xx', 'image/png'), 'new': ('n.png', png(shapes()), 'image/png')}
        self.call('POST', f'/projects/{pid}/groups', expect=422, files=broken)

    def test_targets_upload_with_folders_zip_and_problems(self):
        pid = self.project()['project_id']
        group = self.group(pid)['groups'][0]
        pack = io.BytesIO()
        with zipfile.ZipFile(pack, 'w') as archive:
            archive.writestr('props/desk.png', png(shapes()))
            archive.writestr('props/a.png', png(shapes()))
        files = [
            ('files', ('a.png', png(shapes()), 'image/png')),
            ('files', ('b.png', png(shapes().convert('RGB')), 'image/png')),
            ('files', ('pack.zip', pack.getvalue(), 'application/zip')),
            ('files', ('bad.png', b'not a png', 'image/png')),
            ('files', ('dup.png', png(shapes()), 'image/png')),
        ]
        detail = self.call('POST', f'/projects/{pid}/targets', files=files, data={'paths': ['chars/a.png', 'chars/b.png', 'pack.zip', 'bad.png', 'chars/a.png']})
        names = [target['name'] for target in detail['targets']]
        self.assertEqual(names, ['chars/a.png', 'chars/b.png', 'props/desk.png', 'props/a.png'])
        self.assertEqual(sorted(item['name'] for item in detail['skipped']), ['bad.png', 'chars/a.png'])
        by_name = {target['name']: target for target in detail['targets']}
        self.assertTrue(by_name['chars/a.png']['has_alpha'])
        self.assertFalse(by_name['chars/b.png']['has_alpha'])
        self.assertEqual({target['group_id'] for target in detail['targets']}, {group['id']})
        again = self.call('POST', f'/projects/{pid}/targets', files=[('files', ('a.png', png(shapes()), 'image/png'))], data={'paths': ['chars/a.png']})
        self.assertEqual((again['added'], again['skipped'][0]['reason']), ([], '同名文件已经在工程里'))
        with patch.object(store, 'MAX_TARGETS', 5):
            limited = self.targets(pid, ['x/1.png', 'x/2.png'])
        self.assertEqual((len(limited['added']), len(limited['skipped'])), (1, 1))

    def test_run_queues_candidates_and_stop_cancels_them(self):
        pid = self.project()['project_id']
        self.targets(pid, ['a.png', 'b.png'])
        self.call('POST', f'/projects/{pid}/run', expect=422, json={})  # 还没有参考组
        self.group(pid)
        self.events.clear()
        queued = self.call('POST', f'/projects/{pid}/run', json={'count': 3})
        self.assertEqual((queued['queued'], queued['counts']['queued']), (6, 6))
        self.assertEqual({event.user_id for event in self.events}, {1})
        self.assertEqual(self.events[-1].field, 'style_job')
        self.assertEqual(len(self.events[-1].value['targets']), 2)
        self.call('POST', f'/projects/{pid}/run', expect=422, json={})  # 都在排队了
        fixed = self.targets(pid, ['fixed.png'])['targets'][-1]['target_id']
        self.call('POST', f'/projects/{pid}/targets/{fixed}/manual', files={'file': ('m.png', png(shapes()), 'image/png')})
        self.call('POST', f'/projects/{pid}/run', expect=422, json={})  # 传了手修版的不再转
        one = self.call('GET', f'/projects/{pid}')['targets'][0]['target_id']
        more = self.call('POST', f'/projects/{pid}/run', json={'target_ids': [one], 'count': 1})
        self.assertEqual(more['counts']['queued'], 7)
        stopped = self.call('POST', f'/projects/{pid}/stop')
        self.assertEqual(stopped['counts']['queued'], 0)
        with self.sessions() as db:
            self.assertEqual(db.query(StyleCandidate).filter(StyleCandidate.status == 'cancelled').count(), 7)

    def test_groups_without_examples_cannot_run(self):
        pid = self.project()['project_id']
        group = self.group(pid)['groups'][0]
        self.targets(pid, ['a.png'])
        example = group['examples'][0]['id']
        self.call('PATCH', f"/projects/{pid}/groups/{group['id']}", json={'enabled': {example: False}})
        detail = self.call('POST', f'/projects/{pid}/run', expect=422, json={})
        self.assertIn('a.png', detail['detail'])

    def test_picks_manual_fixes_and_examples_from_targets(self):
        pid = self.project()['project_id']
        group = self.group(pid)['groups'][0]
        target = self.targets(pid, ['a.png'])['targets'][0]
        tid = target['target_id']
        good = self.finished(pid, tid)
        worse = self.finished(pid, tid, flags=[{'code': 'cut', 'text': '切口补了线'}])
        view = self.call('GET', f'/projects/{pid}')['targets'][0]
        self.assertEqual((view['auto_id'], view['picked_id']), (good, None))
        picked = self.call('PATCH', f'/projects/{pid}/targets', json={'picks': {tid: worse}})['targets'][0]
        self.assertEqual(picked['picked_id'], worse)
        self.call('PATCH', f'/projects/{pid}/targets', expect=422, json={'picks': {tid: 'stc_' + 'b' * 24}})
        self.call('POST', f'/projects/{pid}/targets/{tid}/manual', expect=422, files={'file': ('m.png', png(Image.new('RGBA', (5, 5))), 'image/png')})
        manual = self.call('POST', f'/projects/{pid}/targets/{tid}/manual', files={'file': ('m.png', png(shapes(outline=(140, 20, 10))), 'image/png')})
        self.assertTrue(manual['targets'][0]['manual'].startswith('manual/'))
        with_example = self.call('POST', f'/projects/{pid}/targets/{tid}/example', json={})
        examples = with_example['groups'][0]['examples']
        self.assertEqual((len(examples), examples[-1]['source'], examples[-1]['enabled']), (2, 'target', True))
        self.assertEqual(examples[-1]['align']['s'], 1.0)
        self.call('DELETE', f'/projects/{pid}/targets/{tid}/manual')
        self.assertIsNone(self.call('GET', f'/projects/{pid}')['targets'][0]['manual'])
        second = self.call('POST', f'/projects/{pid}/groups', files={'old': ('o.png', png(shapes()), 'image/png'), 'new': ('n.png', png(shapes()), 'image/png')})
        other = second['groups'][1]['id']
        moved = self.call('PATCH', f'/projects/{pid}/targets', json={'target_ids': [tid], 'group_id': other})
        self.assertEqual(moved['targets'][0]['group_id'], other)
        after = self.call('DELETE', f"/projects/{pid}/groups/{other}")
        self.assertEqual(after['targets'][0]['group_id'], group['id'])

    def test_deleting_targets_and_projects_removes_their_files(self):
        pid = self.project()['project_id']
        self.group(pid)
        targets = self.targets(pid, ['a.png', 'b.png'])['targets']
        self.finished(pid, targets[0]['target_id'])
        source = self.folder(pid) / targets[0]['file']
        self.assertTrue(source.is_file())
        left = self.call('DELETE', f'/projects/{pid}/targets', json={'target_ids': [targets[0]['target_id']]})
        self.assertEqual([target['name'] for target in left['targets']], ['b.png'])
        self.assertFalse(source.exists())
        with self.sessions() as db:
            self.assertEqual(db.query(StyleCandidate).count(), 0)
        self.call('DELETE', f'/projects/{pid}')
        self.assertFalse(self.folder(pid).exists())
        with self.sessions() as db:
            self.assertEqual((db.query(StyleProject).count(), db.query(StyleTarget).count()), (0, 0))

    def test_describe_saves_the_notes(self):
        pid = self.project()['project_id']
        group = self.group(pid)['groups'][0]
        with patch('server.style.prompt.describe', return_value='描线改成深酒红色的蜡笔线。') as describe:
            detail = self.call('POST', f"/projects/{pid}/groups/{group['id']}/describe")
        self.assertEqual(detail['groups'][0]['notes'], '描线改成深酒红色的蜡笔线。')
        self.assertEqual(describe.call_count, 1)

    def test_post_settings_and_the_learned_palette(self):
        pid = self.project()['project_id']
        self.assertEqual(self.call('GET', f'/projects/{pid}')['settings']['post'], {'mode': 'compose', 'colors': 'examples', 'texture': 0.0, 'restore': True})
        changed = self.call('PATCH', f'/projects/{pid}', json={'settings': {'post': {'colors': 'original', 'texture': 0.4}}})
        self.assertEqual(changed['settings']['post'], {'mode': 'compose', 'colors': 'original', 'texture': 0.4, 'restore': True})
        kept = self.call('PATCH', f'/projects/{pid}', json={'settings': {'post': {'restore': False}, 'count': 3}})['settings']
        self.assertEqual((kept['post']['colors'], kept['post']['restore'], kept['count']), ('original', False, 3))
        self.call('PATCH', f'/projects/{pid}', expect=422, json={'settings': {'post': {'texture': 2}}})
        self.call('PATCH', f'/projects/{pid}', expect=422, json={'settings': {'post': {'mode': 'other'}}})
        self.assertEqual(self.call('PATCH', f'/projects/{pid}', json={'settings': {'post': None}})['settings']['post']['colors'], 'examples')
        group = self.group(pid, old=shapes(fill=(173, 168, 185)), new=shapes(fill=(133, 140, 190), outline=WINE))['groups'][0]
        palette = self.call('GET', f"/projects/{pid}/groups/{group['id']}/palette")
        self.assertEqual(len(palette['changes']), 1)
        self.assertEqual(palette['changes'][0]['old'], '#ada8b9')
        self.assertLess(np.linalg.norm(lab(tuple(int(palette['changes'][0]['new'][i:i + 2], 16) for i in (1, 3, 5))) - lab((133, 140, 190))), 1.5)
        self.assertIsNotNone(palette['ink'])
        self.user = 2
        self.call('GET', f"/projects/{pid}/groups/{group['id']}/palette", expect=404)

    def test_settings_and_names_update(self):
        pid = self.project()['project_id']
        detail = self.call('PATCH', f'/projects/{pid}', json={'name': '老 MMG', 'settings': {'count': 3, 'scale': 1.5}})
        self.assertEqual((detail['name'], detail['settings']['count'], detail['settings']['scale']), ('老 MMG', 3, 1.5))
        back = self.call('PATCH', f'/projects/{pid}', json={'settings': {'scale': None}})
        self.assertEqual((back['settings']['count'], back['settings']['scale']), (3, None))
        self.call('PATCH', f'/projects/{pid}', expect=422, json={'settings': {'count': 9}})


def connection_error():
    return openai.APIConnectionError(request=httpx.Request('POST', 'http://proxy/v1/images/edits'))


def status_error(kind, status):
    request = httpx.Request('POST', 'http://proxy/v1/images/edits')
    return kind('出错了', response=httpx.Response(status, request=request), body=None)


class StyleRunnerTests(StyleCase):
    def setUp(self):
        super().setUp()
        self.published = []
        self.calls = []
        self.answers = []

    def generate(self, text, images):
        self.calls.append((text, len(images)))
        if self.answers:
            answer = self.answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer
        # 原样交回目标画布，再把线换成深红色：形状不变、线色变了
        canvas = np.array(Image.open(io.BytesIO(base64.b64decode(images[0]))).convert('RGB'))
        dark = canvas.sum(axis=2) < 200
        canvas[dark] = (140, 20, 10)
        return b64(Image.fromarray(canvas))

    def make_runner(self, parallel=2):
        return runner.Runner(self.sessions, lambda user, payload: self.published.append((user, payload)), self.generate, parallel)

    def seeded(self, count=2, names=('a.png', 'b.png')):
        pid = self.project()['project_id']
        self.group(pid)
        self.targets(pid, names)
        self.call('POST', f'/projects/{pid}/run', json={'count': count})
        return pid

    def statuses(self):
        with self.sessions() as db:
            return sorted(status for (status,) in db.query(StyleCandidate.status).all())

    def go(self, work, rounds=6):
        async def main():
            for _ in range(rounds):
                await work.fill()
                await work.drain()
        asyncio.run(main())

    def test_candidates_are_converted_measured_and_announced(self):
        pid = self.seeded()
        work = self.make_runner()
        self.go(work)
        self.assertEqual(self.statuses(), ['done'] * 4)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.calls[0][1], 3)  # 目标 + 一对样例
        detail = self.call('GET', f'/projects/{pid}')
        target = detail['targets'][0]
        self.assertIsNotNone(target['auto_id'])
        candidate = target['candidates'][0]
        self.assertEqual(candidate['flags'], [])
        self.assertGreater(candidate['metrics']['iou'], 0.97)
        self.assertEqual(candidate['request']['prompt_version'], prompt.VERSION)
        with Image.open(self.folder(pid) / candidate['file']) as result:
            self.assertEqual(result.size, (target['width'], target['height']))
        self.assertTrue(all(user == 1 for user, _ in self.published))
        self.assertEqual(self.published[-1][1]['counts']['done'], 4)

    def test_results_keep_the_model_picture_and_follow_new_settings(self):
        pid = self.seeded(count=1, names=('a.png',))
        work = self.make_runner(parallel=1)
        self.go(work, rounds=1)
        detail = self.call('GET', f'/projects/{pid}')
        target, first = detail['targets'][0], detail['targets'][0]['candidates'][0]
        folder = self.folder(pid)
        raw = first['request']['raw']
        self.assertTrue((folder / raw).is_file())
        self.assertEqual((first['request']['post']['mode'], first['request']['post_info']['mode']), ('compose', 'compose'))
        self.assertEqual(detail['counts']['refining'], 0)
        with Image.open(folder / first['file']) as result, Image.open(folder / target['file']) as source:
            np.testing.assert_array_equal(np.array(result.convert('RGBA'))[..., 3], np.array(source.convert('RGBA'))[..., 3])
        self.assertEqual(asyncio.run(work.refine()), 0)  # 都是最新的
        changed = self.call('PATCH', f'/projects/{pid}', json={'settings': {'post': {'mode': 'raw'}}})
        self.assertEqual(changed['counts']['refining'], 1)
        calls = len(self.calls)
        asyncio.run(work.refine_all())
        self.assertEqual(len(self.calls), calls)  # 不再调模型
        after = self.call('GET', f'/projects/{pid}')
        again = after['targets'][0]['candidates'][0]
        self.assertEqual((after['counts']['refining'], again['request']['post']['mode'], again['request']['raw']), (0, 'raw', raw))
        self.assertNotEqual(again['file'], first['file'])
        self.assertTrue((folder / again['file']).is_file())
        self.assertFalse((folder / first['file']).exists())  # 换下来的成品删了
        self.assertEqual(self.published[-1][1]['counts']['refining'], 0)
        self.call('DELETE', f'/projects/{pid}/targets', json={'target_ids': [target['target_id']]})
        self.assertFalse((folder / raw).exists())

    def test_older_results_are_reprocessed_and_errors_are_not_retried(self):
        pid = self.project()['project_id']
        self.group(pid)
        tid = self.targets(pid, ['a.png'])['targets'][0]['target_id']
        self.finished(pid, tid)
        with self.sessions() as db:
            old_file = db.query(StyleCandidate).one().file
        self.assertEqual(self.call('GET', f'/projects/{pid}')['counts']['refining'], 1)
        work = self.make_runner()
        with patch.object(runner, 'rework', side_effect=RuntimeError('坏了')):
            self.assertEqual(asyncio.run(work.refine()), 1)
        self.assertEqual(asyncio.run(work.refine()), 0)  # 同样的设置出过错，不再试
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).one()
            self.assertEqual((candidate.request['post']['error'], candidate.file), ('坏了', old_file))
        self.assertEqual(self.call('GET', f'/projects/{pid}')['counts']['refining'], 0)
        self.call('PATCH', f'/projects/{pid}', json={'settings': {'post': {'texture': 0.5}}})
        asyncio.run(work.refine_all())
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).one()
            request, file = candidate.request, candidate.file
        self.assertEqual(request['raw'], old_file)  # 以前的成品留着当模型原图
        self.assertEqual(request['post']['texture'], 0.5)
        self.assertNotIn('error', request['post'])
        self.assertTrue((self.folder(pid) / old_file).is_file())
        self.assertTrue((self.folder(pid) / file).is_file())

    def test_restart_puts_running_work_back(self):
        self.seeded(count=1)
        with self.sessions() as db:
            db.query(StyleCandidate).update({StyleCandidate.status: 'running'})
            db.commit()
        self.assertEqual(self.make_runner().recover(), 2)
        self.assertEqual(self.statuses(), ['queued', 'queued'])

    def test_outage_requeues_and_pauses_instead_of_failing(self):
        self.seeded(count=2)
        self.answers = [connection_error() for _ in range(3)]
        work = self.make_runner(parallel=1)
        self.go(work, rounds=3)
        self.assertNotIn('failed', self.statuses())
        self.assertTrue(work.info()['paused'])
        self.assertIn('连不上', work.info()['reason'])
        with self.sessions() as db:
            waiting = db.query(StyleCandidate).filter(StyleCandidate.retry_at.isnot(None)).all()
            self.assertEqual(len(waiting), 3)
            self.assertEqual({item.attempts for item in waiting}, {0})

    def test_server_errors_retry_three_times_then_fail(self):
        self.seeded(count=1, names=('a.png',))
        self.answers = [status_error(openai.InternalServerError, 502) for _ in range(4)]
        work = self.make_runner(parallel=1)
        for _ in range(4):
            with self.sessions() as db:
                db.query(StyleCandidate).update({StyleCandidate.retry_at: None})
                db.commit()
            self.go(work, rounds=1)
        with self.sessions() as db:
            candidate = db.query(StyleCandidate).one()
            self.assertEqual((candidate.status, candidate.attempts), ('failed', 4))
            self.assertIn('502', candidate.error)

    def test_refusals_fail_at_once_and_rate_limits_pause(self):
        self.seeded(count=1)
        self.answers = [status_error(openai.BadRequestError, 400), status_error(openai.RateLimitError, 429)]
        work = self.make_runner(parallel=1)
        self.go(work, rounds=2)
        self.assertEqual(self.statuses(), ['failed', 'queued'])
        self.assertIn('限流', work.info()['reason'])

    def test_users_take_turns(self):
        self.seeded(count=2, names=('a.png',))
        self.user = 2
        self.seeded(count=2, names=('b.png',))
        order = []
        original = runner.Runner._claim

        def watch(work):
            found, job = original(work)
            if job:
                order.append(job.user_id)
            return found, job

        with patch.object(runner.Runner, '_claim', watch):
            self.go(self.make_runner(parallel=1), rounds=4)
        self.assertEqual(order, [1, 2, 1, 2])

    def test_results_for_deleted_targets_are_thrown_away(self):
        pid = self.seeded(count=1, names=('a.png',))
        work = self.make_runner(parallel=1)

        def delete_then_answer(text, images):
            self.call('DELETE', f'/projects/{pid}')
            return images[0]

        work.generate = delete_then_answer
        self.go(work, rounds=1)
        self.assertFalse(self.folder(pid).exists())
        self.assertEqual([payload for _, payload in self.published if payload['project_id'] == pid and payload['counts']['done']], [])

    def test_errors_are_classified(self):
        self.assertEqual(runner.classify(connection_error())[0], 'offline')
        self.assertEqual(runner.classify(status_error(openai.RateLimitError, 429))[0], 'rate')
        self.assertEqual(runner.classify(status_error(openai.AuthenticationError, 401))[0], 'auth')
        self.assertEqual(runner.classify(status_error(openai.InternalServerError, 503))[0], 'server')
        self.assertEqual(runner.classify(status_error(openai.BadRequestError, 400))[0], 'refused')
        self.assertEqual(runner.classify(asyncio.TimeoutError())[0], 'server')
        self.assertEqual(runner.classify(ValueError('坏了'))[0], 'server')


class ViewTests(unittest.TestCase):
    def test_auto_pick_prefers_clean_and_close_results(self):
        make = lambda cid, status, flags, shift: SimpleNamespace(candidate_id=cid, status=status, flags=flags, id=len(cid),
                                                                metrics={'line_shift': shift, 'shift': [0, 0], 'ink_to_new': 5})
        candidates = [make('c1', 'done', [{'code': 'cut'}], 0.1), make('c22', 'done', [], 0.9), make('c333', 'failed', [], 0.0)]
        self.assertEqual(views.auto_pick(candidates), 'c22')
        self.assertIsNone(views.auto_pick([make('c1', 'queued', [], 0)]))
        large = [make('c1', 'done', [{'code': 'large'}], 0.5), make('c22', 'done', [], 0.9)]
        self.assertEqual(views.auto_pick(large), 'c1')  # 目标太大不算这张的毛病


if __name__ == '__main__':
    unittest.main()
