"""Live2D 导出：分批收帧、合成各种格式、回填聊天。"""
import io
import json
import os
import shutil
import subprocess
import time
import unittest
from unittest.mock import patch

from PIL import Image

from agent_bridge_support import add_round
from server.live2d import export
from server.models import GeneratedImage, Live2DProject
from test_live2d import Live2DCase

HAS_FFMPEG = bool(shutil.which('ffmpeg') and shutil.which('ffprobe'))


def frame(index, size=(40, 30)):
    """半透明描边的方块，逐帧右移。"""
    image = Image.new('RGBA', size, (0, 0, 0, 0))
    image.paste((20, 18, 40, 120), (4 + index, 6, 16 + index, 20))
    image.paste((220, 60, 90, 255), (5 + index, 7, 15 + index, 19))
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


class Live2DExportTests(Live2DCase):
    def setUp(self):
        super().setUp()
        self.project = self.imported()
        self.url = f"/api/live2d/projects/{self.project['project_id']}"

    def start(self, format='gif', frames=6, width=40, height=30, fps=20, **options):
        return self.client.post(f'{self.url}/renders', json={'format': format, 'frames': frames, 'width': width, 'height': height, 'fps': fps, **options})

    def send(self, render_id, start, images):
        return self.client.post(f'{self.url}/renders/{render_id}/frames', data={'start': str(start)}, files=[('files', (f'{i}.png', data, 'image/png')) for i, data in enumerate(images)])

    def rendered(self, frames=6, **options):
        render_id = self.start(frames=frames, **options).json()['render_id']
        self.assertEqual(self.send(render_id, 4, [frame(i) for i in range(4, frames)]).json(), {'received': frames - 4})  # 批次可以乱序
        self.assertEqual(self.send(render_id, 0, [frame(i) for i in range(4)]).status_code, 200)
        response = self.client.post(f'{self.url}/renders/{render_id}/finish')
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        path = self.storage.upload_dir / body['url'].removeprefix('/uploads/')
        self.assertEqual(body['bytes'], path.stat().st_size)
        self.assertFalse((self.folder(self.project['project_id']) / 'render' / render_id).exists())
        return body, path

    def test_gif_has_hard_edges_and_the_right_timing(self):
        body, path = self.rendered(format='gif')
        self.assertRegex(body['url'], r'^/uploads/gif/1/小测试_[0-9a-f]{32}\.gif$')
        with Image.open(path) as image:
            self.assertEqual((image.n_frames, image.size, image.info['duration']), (6, (40, 30), 50))
            first = image.convert('RGBA')
        self.assertEqual(first.getpixel((0, 0))[3], 0)
        edge = first.getpixel((4, 10))
        self.assertEqual(edge[3], 255)
        self.assertLess(max(edge[:3]), 60)  # 半透明的墨线边不混进白色

    def test_background_colour_fills_the_picture(self):
        _, path = self.rendered(format='gif', background='#00ff00')
        with Image.open(path) as image:
            self.assertEqual(image.convert('RGBA').getpixel((0, 0)), (0, 255, 0, 255))

    def test_apng_keeps_soft_alpha(self):
        _, path = self.rendered(format='apng')
        with Image.open(path) as image:
            self.assertEqual(image.n_frames, 6)
            self.assertEqual(image.convert('RGBA').getpixel((4, 10)), (20, 18, 40, 120))

    def test_sheet_lays_out_rows_and_records_its_grid(self):
        body, path = self.rendered(format='sheet', rows=2, action='待机')
        self.assertEqual((body['columns'], body['rows'], body['sheet_width'], body['sheet_height']), (3, 2, 120, 60))
        with Image.open(path) as image:
            self.assertEqual(image.size, (120, 60))
            self.assertEqual(image.getpixel((80 + 10 + 5, 30 + 10)), (220, 60, 90, 255))
            record = json.loads(image.text['ai-draw'])
        self.assertEqual((record['frames'], record['cols'], record['rows'], record['fps'], record['action']), (6, 3, 2, 20.0, '待机'))

    @unittest.skipUnless(HAS_FFMPEG, 'ffmpeg 不可用')
    def test_mp4_has_even_size_exact_frames_and_the_background(self):
        render_id = self.start(format='mp4', frames=5, width=41, height=31, fps=24, background='#102030').json()['render_id']
        self.send(render_id, 0, [frame(i, (41, 31)) for i in range(5)])
        body = self.client.post(f'{self.url}/renders/{render_id}/finish').json()
        path = self.storage.upload_dir / body['url'].removeprefix('/uploads/')
        probe = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_frames', '-show_streams', '-of', 'json', str(path)], capture_output=True, text=True, check=True).stdout)['streams'][0]
        self.assertEqual((probe['width'], probe['height'], probe['nb_read_frames'], probe['r_frame_rate'], probe['pix_fmt']), (42, 32, '5', '24/1', 'yuv420p'))
        corner = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(path), '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True, check=True).stdout[:3]
        self.assertTrue(all(abs(a - b) <= 6 for a, b in zip(corner, (16, 32, 48))), list(corner))

    def test_bad_requests_are_refused_before_any_drawing(self):
        for options in ({'width': 8}, {'width': 5000}, {'frames': 900, 'width': 2000, 'height': 2000}, {'background': 'red'}, {'format': 'sheet', 'frames': 600, 'width': 400, 'height': 400, 'rows': 1}, {'format': 'sheet', 'rows': 9}):
            with self.subTest(options):
                self.assertEqual(self.start(**options).status_code, 422)
        self.assertEqual(self.start(format='exe').status_code, 422)

    def test_frames_must_match_and_all_arrive(self):
        render_id = self.start(frames=3).json()['render_id']
        self.assertEqual(self.send(render_id, 0, [frame(0, (20, 20))]).status_code, 422)
        self.assertEqual(self.send(render_id, 3, [frame(0)]).status_code, 422)
        self.assertEqual(self.send(render_id, 0, [b'nope']).status_code, 422)
        self.send(render_id, 0, [frame(0)])
        response = self.client.post(f'{self.url}/renders/{render_id}/finish')
        self.assertEqual((response.status_code, '还有 2 帧' in response.json()['detail']), (422, True))
        self.assertEqual(self.client.delete(f'{self.url}/renders/{render_id}').json(), {'success': True})
        self.assertEqual(self.client.post(f'{self.url}/renders/{render_id}/finish').status_code, 404)
        self.assertEqual(self.send('../../../x', 0, [frame(0)]).status_code, 404)

    def test_another_user_cannot_reach_a_render(self):
        render_id = self.start(frames=1).json()['render_id']
        self.user = 2
        self.assertEqual(self.send(render_id, 0, [frame(0)]).status_code, 404)
        self.assertEqual(self.client.post(f'{self.url}/renders/{render_id}/finish').status_code, 404)
        self.client.delete(f'{self.url}/renders/{render_id}')
        self.user = 1
        self.assertEqual(self.send(render_id, 0, [frame(0)]).status_code, 200)

    def test_abandoned_renders_are_swept(self):
        old = self.start().json()['render_id']
        folder = self.folder(self.project['project_id']) / 'render'
        past = time.time() - export.ABANDONED_SECONDS - 60
        os.utime(folder / old, (past, past))
        fresh = self.start().json()['render_id']
        self.assertEqual({path.name for path in folder.iterdir()}, {fresh})

    def test_failed_encoding_reports_and_keeps_the_frames(self):
        render_id = self.start(format='mp4', frames=1).json()['render_id']
        self.send(render_id, 0, [frame(0)])
        with patch('server.live2d.export.subprocess.run', side_effect=OSError('没有 ffmpeg')):
            self.assertEqual(self.client.post(f'{self.url}/renders/{render_id}/finish').status_code, 500)
        self.assertTrue((self.folder(self.project['project_id']) / 'render' / render_id / '00001.png').is_file())

    def test_results_can_join_the_round_the_project_came_from(self):
        add_round(self.sessions, 'session-a', 1, 'msg-a', ['/uploads/generated/1/a.png'], create_session=True)
        body, _ = self.rendered(format='gif')
        self.assertEqual(self.client.post(f'{self.url}/attach', json={'url': body['url']}).status_code, 404)
        with self.sessions() as db:
            row = db.query(Live2DProject).one()
            row.source_session_id, row.source_message_id = 'session-a', 'msg-a-reply'
            db.commit()
        for _ in range(2):  # 点两次也只放一份
            self.assertEqual(self.client.post(f'{self.url}/attach', json={'url': body['url']}).json(), {'session_id': 'session-a', 'message_id': 'msg-a-reply'})
        with self.sessions() as db:
            self.assertEqual([(image.image_index, image.file_path) for image in db.query(GeneratedImage).order_by(GeneratedImage.image_index)], [(0, '/uploads/generated/1/a.png'), (1, body['url'])])
        self.assertEqual((self.events[-1].field, self.events[-1].value['session_id'], self.events[-1].user_id), ('agent_session', 'session-a', 1))
        for url in ('/uploads/gif/2/other.gif', 'https://example.com/a.gif', '/etc/passwd'):
            self.assertEqual(self.client.post(f'{self.url}/attach', json={'url': url}).status_code, 403)


if __name__ == '__main__':
    unittest.main()
