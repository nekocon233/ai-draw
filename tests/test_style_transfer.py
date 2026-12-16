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
from server.style import imaging, prompt, runner, store, views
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

    def test_round_trip_keeps_size_alpha_and_colours(self):
        target = shapes()
        canvas, alpha, placement = imaging.place(target, 1.25)
        self.assertEqual(canvas.size, (imaging.CANVAS, imaging.CANVAS))
        back = imaging.crop_back(np.array(canvas), placement, target, keep_alpha=True)
        self.assertEqual(back.size, target.size)
        original, result = np.array(target), np.array(back)
        np.testing.assert_array_equal(result[..., 3] > 0, original[..., 3] > 0)
        solid = original[..., 3] == 255
        self.assertLess(np.abs(result[solid, :3].astype(int) - original[solid, :3]).mean(), 8)
        opaque = imaging.crop_back(np.array(canvas), placement, target.convert('RGB').convert('RGBA'), keep_alpha=False)
        self.assertEqual(opaque.mode, 'RGB')

    def test_ring_outside_the_alpha_keeps_only_dark_lines(self):
        target = shapes(width=2)
        canvas, _, placement = imaging.place(target, 1.25)
        thick = canvas.copy()
        ImageDraw.Draw(thick).ellipse([placement.offset[0] + 25 - 2, placement.offset[1] + 37 - 2,
                                       placement.offset[0] + 125 + 2, placement.offset[1] + 162 + 2], outline=(90, 10, 5), width=5)
        back = np.array(imaging.crop_back(np.array(thick), placement, target, keep_alpha=True))
        grown = (back[..., 3] > 0) & (np.array(target)[..., 3] == 0)
        self.assertTrue(grown.any())  # 外面加粗的深色线留下来了
        self.assertTrue((back[grown, :3].astype(int).sum(axis=1) < 400).all())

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
