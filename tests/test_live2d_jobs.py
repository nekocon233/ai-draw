"""从图片新建：清单整理、任务状态、制作服务领任务、断线处理和归属隔离。"""
import io
import json
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from agent_bridge_support import add_round
from server.database import get_db
import zipfile

from server.live2d import additions, jobs, store
from server.live2d.planner import ACTION_EXAMPLE, EXAMPLE, PlanError, action_rig, make_action_plan, make_plan, normalize_action_plan, normalize_plan, parse_action_reply, parse_reply
from server.models import Live2DJob
from test_live2d import Live2DCase, bundle, character, png
from utils.llm import LLMServiceUnavailable


def picture(size=(768, 1024), background=(255, 255, 255), fmt='PNG'):
    image = Image.new('RGB', size, background)
    image.paste((40, 60, 90), (size[0] // 4, size[1] // 4, size[0] // 2, size[1] // 2))
    buffer = io.BytesIO()
    image.save(buffer, format=fmt)
    return buffer.getvalue()


class PlannerTests(unittest.TestCase):
    def test_example_survives_normalizing(self):
        plan = normalize_plan(EXAMPLE)
        self.assertEqual([image['id'] for image in plan['images']], ['fox_ears', 'legs', 'sword', 'face'])
        self.assertEqual(plan['images'][0]['labels'], ['左狐耳', '右狐耳'])
        self.assertEqual(normalize_plan(plan), plan)  # 用户保存过的再整理一遍也不变
        self.assertEqual([pose['id'] for pose in plan['poses']], ['rub_nose'])

    def test_gaps_are_filled_and_junk_is_dropped(self):
        plan = normalize_plan({'images': [
            {'id': '左 手', 'title': '左手', 'draw': '一只手', 'split': 'pair', 'engine': 'seethrough', 'seethrough': ['ghost'], 'z': 'x'},
            {'id': 'hand', 'title': '手', 'draw': '一只手', 'seethrough': ['handwear-l', 'handwear-l'], 'engine': 'seethrough'}, {'id': 'hand', 'title': '手', 'draw': '又一只手'}, {'title': '没有内容'}, 'x', None,
        ], 'hints': 'x', 'story': [{'text': '呼吸'}, {'time': '1 秒'}, 4]})
        first, second, third = plan['images']
        self.assertEqual((first['id'], first['labels'], first['engine'], first['z']), ('part', ['左左手', '右左手'], 'nanobanana', 5.0))
        self.assertEqual((second['seethrough'], second['engine'], second['z']), (['handwear-l'], 'seethrough', 6.1))
        self.assertEqual(third['id'], 'hand_2')
        self.assertEqual((plan['hints'], plan['poses'], plan['story']), ([], [], [{'time': '', 'text': '呼吸'}]))
        for value in (None, [], {}, {'images': []}, {'images': [{}]}, {'images': 'x'}):
            with self.assertRaises(PlanError):
                normalize_plan(value)

    def test_side_plans_do_not_request_two_eyes_or_exclude_profile_motion(self):
        prompts = []
        def complete(prompt, *, system, **options):
            prompts.append((prompt, system))
            return json.dumps(EXAMPLE if len(prompts) <= 2 else ACTION_EXAMPLE)

        model = SimpleNamespace(complete=complete)
        make_plan("image", model=model, view="side")
        make_plan("image", model=model)
        make_action_plan("image", "rig", "走路", model, side=True)
        make_action_plan("image", "rig", "攻击", model)
        self.assertNotIn("两只完全空白", "".join(prompts[0]))
        self.assertIn("那一只眼睛", prompts[0][1])
        self.assertIn("两只完全空白", prompts[1][1])
        self.assertNotIn("正面或四分之三侧面", prompts[2][1])
        self.assertIn("同侧的腿反向摆", prompts[2][1])
        self.assertNotIn("takeoff", prompts[3][1])
        self.assertIn("正面或四分之三侧面", prompts[3][1])

    def test_reply_is_found_inside_other_text_and_retried_once(self):
        text = '好的：\n```json\n' + json.dumps(EXAMPLE, ensure_ascii=False) + '\n```'
        self.assertEqual(parse_reply(text)['name'], '狐耳忍者')
        replies = iter(['抱歉', text])
        calls = []
        model = SimpleNamespace(complete=lambda prompt, **options: calls.append((prompt, options)) or next(replies))
        self.assertEqual(make_plan('data:image/png;base64,AA==', '想要跳舞', model)['name'], '狐耳忍者')
        self.assertEqual(len(calls), 2)
        self.assertIn('想要跳舞', calls[0][0])
        broken = SimpleNamespace(complete=lambda *_, **__: '{"images": [')
        with self.assertRaises(PlanError):
            make_plan('data:image/png;base64,AA==', '', broken)


def action_package(action_id='attack', parts=None, controls=None, **more):
    """制作服务交来的动作包：一个出拳动作，加一件拳头和一个换拳头的滑块。"""
    parts = parts if parts is not None else [{'id': 'fist', 'label': '拳头', 'texture': 'textures/fist.png', 'rect': [40, 30, 8, 6], 'z': 3, 'mesh': [4, 3], 'bind': 'head', 'opacity': ['punchOn', .5, .51]}]
    field = {'label': '换拳头', 'min': 0, 'max': 1, 'unit': '比例', 'default': 0}
    adds = {'parts': parts, 'controls': controls if controls is not None else {'punchOn': {'label': '换拳头', 'fields': [field]}, 'faceX': {'label': '脸转向右', 'fields': [{'min': -25, 'max': 12}]}},
            'panels': [{'id': 'pose', 'label': '姿势', 'fields': [['punchOn', 0]]}], 'groups': [{'id': 'hand', 'label': '手', 'parts': ['fist']}], 'stage': [-8, -20, 100, 80], **more}
    action = {'id': action_id, 'label': '挥拳', 'fps': 24, 'frames': 26, 'loop': False, 'channels': {'faceX': [[0, 0], [10, 8], [26, 0]], 'punchOn': [[0, 0], [8, 1], [20, 1], [26, 0]]}, 'events': [[9, 'hit']], 'ease': {'faceX': [[10, 'in']]}}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('action.json', json.dumps(action, ensure_ascii=False))
        archive.writestr('additions.json', json.dumps(adds, ensure_ascii=False))
        for part in parts:
            archive.writestr(part['texture'], png(tuple(part['rect'][2:])))
    return buffer.getvalue()


class ActionPlanTests(unittest.TestCase):
    def test_example_survives_and_junk_is_kept_in_range(self):
        plan = normalize_action_plan(ACTION_EXAMPLE)
        self.assertEqual((plan['id'], plan['loop'], plan['seconds'], plan['images'], plan['hints']), ('attack', False, 1.1, [], []))
        self.assertEqual([item['id'] for item in plan['poses']], ['punch'])
        messy = normalize_action_plan({'id': '攻击 Attack!', 'seconds': 99, 'loop': 'yes', 'events': [{'time': 50, 'name': 'hit'}, {'name': ''}, 'x'],
                                       'poses': [{'title': f'图{index}', 'ask': '只改……'} for index in range(6)], 'story': [{'time': '0～1 秒', 'text': '挥'}]})
        self.assertEqual((messy['id'], messy['seconds'], messy['loop'], messy['events'], len(messy['poses'])), ('attack', 20.0, False, [{'time': 20.0, 'name': 'hit'}], 3))
        self.assertEqual(normalize_action_plan({'id': '攻击'})['id'], 'action')
        with self.assertRaises(PlanError):
            parse_action_reply('{"story": []}')

    def test_the_planner_sees_the_sliders_and_the_actions(self):
        text = action_rig({'character': character(), 'actions': [{'id': 'idle', 'label': '待机', 'fps': 24, 'frames': 48}]})
        self.assertIn('faceX「脸转向右」：脸转向右-12～12°', text)
        self.assertIn('待机（2.0 秒，循环）', text)


class ActionMergeTests(unittest.TestCase):
    def document(self):
        return {'character': character(), 'actions': [{'id': 'idle', 'label': '待机', 'fps': 24, 'frames': 48, 'loop': True, 'channels': {}}], 'active': 'idle'}

    def test_only_new_things_are_added_and_ranges_only_widen(self):
        package = additions.read_package(action_package())
        merged, name = additions.merge(self.document(), package, {'textures/fist.png': ('textures/fist-0123456789.png', (8, 6))})
        rig = merged['character']
        self.assertEqual((name, merged['active'], [item['id'] for item in merged['actions']]), ('attack', 'attack', ['idle', 'attack']))
        self.assertEqual(rig['parts'][-1]['texture'], 'textures/fist-0123456789.png')
        self.assertEqual((rig['controls']['faceX']['fields'][0]['min'], rig['controls']['faceX']['fields'][0]['max'], rig['controls']['faceX']['label']), (-25, 12, '脸转向右'))
        self.assertEqual((rig['panels'][0]['fields'][-1], rig['groups'][-1]['id'], rig['stage']), (['punchOn', 0], 'hand', [-8, -20, 100, 92]))  # 画布取并集
        self.assertEqual(store.check_document(merged)['active'], 'attack')
        self.assertEqual(additions.free_action_id('attack', {'idle', 'attack'}), 'attack-2')
        self.assertEqual(additions.free_action_id('../x', set()), 'action')

    def test_an_old_part_gains_a_switch_only_on_a_new_slider(self):
        stored = {'textures/fist.png': ('textures/fist-0123456789.png', (8, 6))}
        package = additions.read_package(action_package(patches=[{'id': 'head', 'opacity': ['punchOn', .51, .5]}]))
        merged, _ = additions.merge(self.document(), package, stored)
        self.assertEqual(next(part for part in merged['character']['parts'] if part['id'] == 'head')['opacity'], ['punchOn', .51, .5])
        self.assertEqual(store.check_document(merged)['active'], 'attack')
        for patches in ([{'id': 'head', 'opacity': ['punchOn', .5, .51]}], [{'id': 'head', 'opacity': ['faceX', .51, .5]}], [{'id': 'nobody', 'opacity': ['punchOn', .51, .5]}]):
            with self.subTest(patches=patches), self.assertRaises(store.ProjectError):
                additions.merge(self.document(), additions.read_package(action_package(patches=patches)), stored)
        taken = self.document()
        taken['character']['parts'][1]['opacity'] = ['faceX', 20, 30]
        with self.assertRaises(store.ProjectError):
            additions.merge(taken, package, stored)

    def test_clashing_ids_and_wrong_sizes_are_refused(self):
        clash = additions.read_package(action_package(parts=[{'id': 'head', 'label': '头', 'texture': 'textures/h.png', 'rect': [0, 0, 4, 4], 'z': 1, 'mesh': [4, 4], 'bind': 'head'}]))
        with self.assertRaises(store.ProjectError):
            additions.merge(self.document(), clash, {'textures/h.png': ('textures/h-0123456789.png', (4, 4))})
        package = additions.read_package(action_package())
        with self.assertRaises(store.ProjectError):
            additions.merge(self.document(), package, {'textures/fist.png': ('textures/fist-0123456789.png', (9, 6))})
        with self.assertRaises(store.ProjectError):
            additions.read_package(b'not a zip')


class Live2DJobTests(Live2DCase):
    routers = ('live2d', 'live2d_jobs')

    def setUp(self):
        super().setUp()
        jobs._presence.clear()
        for target in ('server.live2d.jobs.get_file_storage', 'server.api.live2d_jobs.get_file_storage'):
            patcher = patch(target, return_value=self.storage)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.plan = normalize_plan(EXAMPLE)
        planner = patch('server.api.live2d_jobs.make_plan', side_effect=lambda image, wish='', view='front': json.loads(json.dumps(self.plan)))
        self.make_plan = planner.start()
        self.addCleanup(planner.stop)
        acting = patch('server.api.live2d_jobs.make_action_plan', side_effect=lambda image, rig, wish, side=False: normalize_action_plan(ACTION_EXAMPLE))
        self.make_action_plan = acting.start()
        self.addCleanup(acting.stop)

    def post(self, path, body=None, **options):
        return self.client.post(f'/api/live2d{path}', json=body, **options)

    def get(self, path):
        return self.client.get(f'/api/live2d{path}').json()

    def create(self, data=None, **form):
        response = self.client.post('/api/live2d/jobs', files={'file': ('a.png', data or picture(), 'image/png')}, data=form)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['job_id']

    def claim(self, accept=('split', 'build', 'redraw'), worker='host', **options):
        response = self.post('/worker/claim', {'worker': worker, 'accept': list(accept), 'abilities': {'astra': True}, 'wait': 0, **options})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()['job']

    def upload(self, data, **form):
        return self.client.post('/api/live2d/projects/import', files={'file': ('a.zip', data, 'application/zip')}, data=form)

    def split(self, job_id, **options):
        """走到“看拆层结果”这一步。"""
        self.claim()
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'split', **options}).status_code, 200)
        self.assertEqual(self.claim()['job_id'], job_id)
        file = self.client.post(f'/api/live2d/worker/jobs/{job_id}/files', files={'file': ('x.png', png((768, 1024)))}, data={'path': 'layers/sword.png'}).json()['file']
        layers = {'layers': [{'name': 'sword', 'item': 'sword', 'label': '弯刀', 'z': 5.6, 'engine': 'nanobanana', 'file': file, 'check': {'ok': True}}]}
        self.assertEqual(self.post(f'/worker/jobs/{job_id}/release', {'layers': layers}).status_code, 200)
        return file

    # ---------------------------------------------------------------- 新建和清单
    def test_upload_becomes_a_reviewable_plan(self):
        job = self.get(f"/jobs/{self.create(wish='打喷嚏')}")
        self.assertEqual((job['status'], job['stage'], job['name'], job['error']), ('review', 'plan', '狐耳忍者', None))
        self.assertEqual(job['options']['wish'], '打喷嚏')
        self.assertFalse(job['options']['cutout'])
        self.assertEqual(self.make_plan.call_args.args[1], '打喷嚏')
        self.assertEqual([event.value['status'] for event in self.events if event.field == 'live2d_job'], ['planning', 'review'])
        self.assertEqual(self.get('/jobs')['jobs'][0]['job_id'], job['job_id'])

    def test_large_pictures_shrink_and_coloured_backgrounds_are_cut_out(self):
        with patch('server.api.live2d_jobs.apply_background_removal', side_effect=lambda frames, options: [frame.resize(frame.size) for frame in frames]) as cut:
            job = self.get(f"/jobs/{self.create(picture((1500, 2000), (90, 160, 90), 'JPEG'))}")
        self.assertEqual(cut.call_count, 1)
        self.assertIn('自动抠掉背景', job['plan']['problems'][0])
        with Image.open(self.folder(job['job_id']) / job['source_image'].rsplit('/', 1)[-1]) as image:
            self.assertEqual((image.size, image.getextrema()[3]), ((960, 1280), (255, 255)))

    def test_unusable_pictures_are_refused_without_leftovers(self):
        for data, text in ((picture((300, 400)), '太小'), (picture((2000, 400)), '太长或太宽'), (b'GIF89a', '打不开')):
            response = self.client.post('/api/live2d/jobs', files={'file': ('a.png', data, 'image/png')})
            self.assertEqual((response.status_code, text in response.json()['detail']), (422, True), response.text)
        self.assertEqual(self.get('/jobs')['jobs'], [])
        self.assertEqual([path for path in (self.storage.upload_dir / 'live2d').rglob('*') if path.is_file()], [])

    def test_chat_results_can_be_used_only_by_their_owner(self):
        (self.storage.upload_dir / 'generated/1').mkdir(parents=True)
        (self.storage.upload_dir / 'generated/1/a.png').write_bytes(picture())
        add_round(self.sessions, 'session-a', 1, 'msg-a', ['/uploads/generated/1/a.png'], create_session=True)
        response = self.client.post('/api/live2d/jobs', data={'url': '/uploads/generated/1/a.png', 'message_id': 'msg-a-reply'})
        self.assertEqual(response.status_code, 200, response.text)
        with self.sessions() as db:
            self.assertEqual(db.query(Live2DJob).one().source_message_id, 'msg-a-reply')
        self.user = 2
        self.assertEqual(self.client.post('/api/live2d/jobs', data={'url': '/uploads/generated/1/a.png'}).status_code, 403)
        for url in ('', 'https://example.com/a.png', '/uploads/../.env'):
            self.assertEqual(self.client.post('/api/live2d/jobs', data={'url': url}).status_code, 403)

    def test_failed_planning_can_be_repeated(self):
        self.make_plan.side_effect = LLMServiceUnavailable('down')
        job_id = self.create()
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['status'], '没有回应' in job['error']), ('failed', True))
        self.make_plan.side_effect = RuntimeError('别的错')
        self.post(f'/jobs/{job_id}/plan', {'wish': ''})
        self.assertIn('重新列一次', self.get(f'/jobs/{job_id}')['error'])
        self.make_plan.side_effect = lambda image, wish='', view='front': self.plan
        self.post(f'/jobs/{job_id}/plan', {'wish': '转圈'})
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['status'], job['error'], job['options']['wish']), ('review', None, '转圈'))

    def test_edits_are_cleaned_and_only_allowed_in_review(self):
        job_id = self.create()
        plan = {**self.plan, 'images': self.plan['images'][:2] + [{'title': '坏的'}]}
        saved = self.client.put(f'/api/live2d/jobs/{job_id}', json={'name': ' 新名 ', 'plan': plan, 'options': {'mode': 'nanobanana', 'agent': 'evil', 'effort': 'ultra', 'model': 'evil', 'credits': 99999, 'only': ['x'], 'chat_session': 'x'}}).json()
        self.assertEqual((saved['name'], len(saved['plan']['images'])), ('新名', 3))  # 没写完的先留着，开始时再检查
        self.assertEqual({key: saved['options'].get(key) for key in ('mode', 'agent', 'effort', 'model', 'credits', 'only', 'chat_session')}, {'mode': 'nanobanana', 'agent': 'astra', 'effort': None, 'model': None, 'credits': 3000, 'only': None, 'chat_session': None})
        self.assertEqual(self.client.put(f'/api/live2d/jobs/{job_id}', json={'plan': {'images': []}}).status_code, 422)
        self.claim()
        self.post(f'/jobs/{job_id}/start', {'stage': 'split', 'plan': self.plan})
        self.assertEqual(self.client.put(f'/api/live2d/jobs/{job_id}', json={'name': 'x'}).status_code, 409)

    # ---------------------------------------------------------------- 制作服务
    def test_work_needs_a_worker_online(self):
        job_id = self.create()
        state = self.get('/jobs')
        self.assertEqual((state['worker']['online'], state['enabled']), (False, True))  # 有过任务，按钮还在
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'split'}).status_code, 503)
        self.assertIsNone(self.claim())
        self.assertEqual(self.get('/jobs')['worker'], {'online': True, 'worker': 'host', 'abilities': {'astra': True}})
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'build'}).status_code, 422)  # 还没拆层

    def test_split_round_trip(self):
        job_id = self.create()
        file = self.split(job_id, options={'mode': 'mixed'})
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['status'], job['stage'], job['layers']['layers'][0]['file']), ('review', 'split', file))
        self.assertRegex(file, r'^layers/sword-[0-9a-f]{10}\.png$')
        self.assertTrue((self.folder(job_id) / file).is_file())
        # 只重画一张，带上说明
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'split', 'only': ['nothing']}).status_code, 422)
        self.post(f'/jobs/{job_id}/start', {'stage': 'split', 'only': ['sword', 'nothing'], 'notes': {'sword': '刀短一点', 'nothing': 'x'}})
        claimed = self.claim()
        self.assertEqual((claimed['options']['only'], claimed['options']['notes']), (['sword'], {'sword': '刀短一点'}))
        self.assertEqual(self.post(f'/worker/jobs/{job_id}/progress', {'worker': 'host', 'text': '画弯刀', 'percent': 40, 'options': {'chat_session': 'session-x', 'mode': 'evil'}}).json(), {'stop': False})
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['progress']['text'], job['progress']['percent'], job['options']['chat_session'], job['options']['mode']), ('画弯刀', 40, 'session-x', 'mixed'))
        self.post(f'/worker/jobs/{job_id}/release', {'layers': {'layers': [{'name': 'sword', 'item': 'sword', 'label': '弯刀', 'z': 5.6, 'file': 'new'}], 'extras': [{'id': 'closed', 'file': 'e'}]}})
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual(([layer['file'] for layer in job['layers']['layers']], job['layers']['extras'][0]['id'], job['options']['only']), (['new'], 'closed', None))

    def test_stopping_returns_the_job_to_the_user(self):
        job_id = self.create()
        self.claim()
        self.post(f'/jobs/{job_id}/start', {'stage': 'split'})
        self.assertEqual((self.post(f'/jobs/{job_id}/stop').json()['status'], self.claim()), ('review', None))  # 还没领走，直接撤回
        self.post(f'/jobs/{job_id}/start', {'stage': 'split'})
        self.claim()
        self.assertTrue(self.post(f'/jobs/{job_id}/stop').json()['stopping'])
        self.assertEqual(self.client.delete(f'/api/live2d/jobs/{job_id}').status_code, 409)
        self.assertEqual(self.post(f'/worker/jobs/{job_id}/progress', {'worker': 'host', 'text': 'x'}).json(), {'stop': True})
        self.post(f'/worker/jobs/{job_id}/release', {'error': '已停止'})
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['status'], job['stage'], job['stopping'], job['error']), ('review', 'plan', False, '已停止'))
        self.assertEqual(self.client.delete(f'/api/live2d/jobs/{job_id}').json(), {'success': True})
        self.assertFalse(self.folder(job_id).exists())

    def test_anything_but_a_running_job_can_be_deleted(self):
        job_id = self.create()
        self.claim()
        for status in ('planning', 'review', 'failed', 'queued', 'done'):
            other = jobs.new_job_id()
            with self.sessions() as db:
                db.add(Live2DJob(job_id=other, user_id=1, kind='create', name=status, status=status, stage='plan', source_file='source-a.png', options={}))
                db.commit()
            self.assertEqual(self.client.delete(f'/api/live2d/jobs/{other}').json(), {'success': True}, status)
        self.assertEqual([job['job_id'] for job in self.get('/jobs')['jobs']], [job_id])

    def test_a_job_deleted_while_planning_leaves_nothing_behind(self):
        deleted = []

        def planning(folder, source, wish, cutout, view='front'):  # 抠背景要一会儿，用户这时把任务删了，抠好的图之后才写进去
            with self.sessions() as db:
                db.query(Live2DJob).filter_by(job_id=folder.name).delete()
                db.commit()
            jobs.remove_files(1, folder.name)
            deleted.append(folder.name)
            return self.plan, store.store_image(folder, 'source', picture(), jobs.MAX_EDGE)

        with patch('server.api.live2d_jobs._plan_now', side_effect=planning):
            job_id = self.create()
        self.assertEqual((deleted, self.get('/jobs')['jobs'], self.folder(job_id).exists()), ([job_id], [], False))

    def test_a_restarted_worker_gets_its_jobs_back(self):
        drawing, building, stopping = self.create(), self.create(), self.create()
        self.split(building)
        self.post(f'/jobs/{drawing}/start', {'stage': 'split'})
        self.post(f'/jobs/{building}/start', {'stage': 'build'})
        self.post(f'/jobs/{stopping}/start', {'stage': 'split'})
        self.assertEqual({self.claim()['job_id'] for _ in range(3)}, {drawing, building, stopping})
        self.post(f'/jobs/{stopping}/stop')
        self.assertIsNone(self.claim(['redraw'], worker='another', restarted=True))  # 别的机器重启不影响这些
        self.assertEqual(self.get(f'/jobs/{drawing}')['status'], 'running')
        self.assertEqual(self.claim(['build'], restarted=True)['job_id'], building)
        self.assertEqual(self.get(f'/jobs/{drawing}')['status'], 'queued')
        job = self.get(f'/jobs/{stopping}')
        self.assertEqual((job['status'], job['error']), ('review', '已停止'))  # 用户已经按了停止的不再接着做

    def test_silent_workers_lose_their_jobs_and_stuck_plans_fail(self):
        job_id, stuck = self.create(), self.create()
        self.claim()
        self.post(f'/jobs/{job_id}/start', {'stage': 'split'})
        self.claim()
        with self.sessions() as db:
            db.query(Live2DJob).filter(Live2DJob.job_id == job_id).update({'heartbeat_at': datetime.now() - timedelta(seconds=jobs.LOST_SECONDS + 5)})
            db.query(Live2DJob).filter(Live2DJob.job_id == stuck).update({'status': 'planning', 'updated_at': datetime.now() - timedelta(seconds=jobs.PLANNING_SECONDS + 5)})
            db.commit()
        with patch.object(jobs, 'STARTED', datetime.now()):  # 后端刚启动，停着的时候本来就收不到心跳
            found = {job['job_id']: job for job in self.get('/jobs')['jobs']}
        self.assertEqual((found[job_id]['status'], found[stuck]['status']), ('running', 'failed'))
        with patch.object(jobs, 'STARTED', datetime.now() - timedelta(days=1)):
            found = {job['job_id']: job for job in self.get('/jobs')['jobs']}
        self.assertEqual(found[job_id]['status'], 'review')
        # 清单是在后端里列的，后端重启过就一定断了，不用等二十分钟
        with self.sessions() as db:
            db.query(Live2DJob).filter(Live2DJob.job_id == stuck).update({'status': 'planning', 'error': None, 'updated_at': datetime.now() - timedelta(seconds=30)})
            db.commit()
        with patch.object(jobs, 'STARTED', datetime.now()):
            self.assertEqual(self.get(f'/jobs/{stuck}')['status'], 'failed')
        self.assertEqual(self.post(f'/worker/jobs/{job_id}/progress', {'worker': 'host'}).status_code, 409)

    def test_finished_jobs_are_swept_after_a_while(self):
        old, recent = self.create(), self.create()
        with self.sessions() as db:
            db.query(Live2DJob).filter(Live2DJob.job_id == old).update({'status': 'done', 'updated_at': datetime.now() - timedelta(days=jobs.DONE_DAYS + 1)})
            db.query(Live2DJob).filter(Live2DJob.job_id == recent).update({'status': 'done'})
            db.commit()
        self.assertEqual(self.get('/jobs')['jobs'], [])
        self.assertEqual((self.folder(old).exists(), self.folder(recent).exists()), (False, True))

    def test_delivery_creates_the_project(self):
        add_round(self.sessions, 'session-a', 1, 'msg-a', ['/uploads/generated/1/a.png'], create_session=True)
        job_id = self.create()
        with self.sessions() as db:
            row = db.query(Live2DJob).one()
            row.source_session_id, row.source_message_id = 'session-a', 'msg-a-reply'
            db.commit()
        self.split(job_id)
        self.post(f'/jobs/{job_id}/start', {'stage': 'build', 'options': {'agent': 'astra', 'effort': 'xhigh', 'model': 'opus', 'credits': 200}})
        self.assertEqual(self.claim(['split']), None)
        options = self.claim(['build'])['options']
        self.assertEqual((options['credits'], options['effort'], options['model']), (200, 'xhigh', 'opus'))
        bad = self.client.post(f'/api/live2d/worker/jobs/{job_id}/project', files={'file': ('a.zip', b'x')}, data={'report': '{}'})
        self.assertEqual((bad.status_code, self.get(f'/jobs/{job_id}')['status']), (415, 'running'))
        done = self.client.post(f'/api/live2d/worker/jobs/{job_id}/project', files={'file': ('a.zip', bundle())}, data={'report': json.dumps({'ssim': .98})}).json()
        job, project = self.get(f'/jobs/{job_id}'), self.get(f"/projects/{done['project_id']}")
        self.assertEqual((job['status'], job['project_id'], job['report']), ('done', done['project_id'], {'ssim': .98}))
        self.assertEqual((project['name'], project['origin']['message_id']), ('狐耳忍者', 'msg-a-reply'))
        self.assertEqual(self.get('/jobs')['jobs'], [])
        # 从工程找得到制作过程，改了图层还能再做一版，原来的工程不动
        self.assertEqual(self.get(f"/jobs?project_id={done['project_id']}")['made_by'], job_id)
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'build'}).status_code, 200)
        self.claim(['build'])
        again = self.client.post(f'/api/live2d/worker/jobs/{job_id}/project', files={'file': ('a.zip', bundle())}, data={'report': '{}'}).json()['project_id']
        self.assertEqual((again != done['project_id'], self.get(f'/projects/{again}')['name'], self.get(f"/projects/{done['project_id']}")['name']), (True, '狐耳忍者 2', '狐耳忍者'))

    def test_a_finished_character_can_be_revised_once_by_the_same_conversation(self):
        job_id = self.create()
        self.assertEqual(self.post(f'/jobs/{job_id}/revise', {'prompt': '放大范围'}).status_code, 503)  # 制作服务不在线
        self.split(job_id)
        self.assertEqual(self.post(f'/jobs/{job_id}/revise', {'prompt': '放大范围'}).status_code, 409)  # 还没做好
        self.post(f'/jobs/{job_id}/start', {'stage': 'build', 'options': {'agent': 'astra', 'credits': 100}})
        self.claim(['build'])
        report = {'minutes': 54, 'stalled': 3, 'credits': 182.4}
        first = self.client.post(f'/api/live2d/worker/jobs/{job_id}/project', files={'file': ('a.zip', bundle())}, data={'report': json.dumps(report)}).json()['project_id']
        self.assertEqual(self.post(f'/jobs/{job_id}/revise', {'prompt': '  '}).status_code, 422)
        self.assertEqual(self.post(f'/jobs/{job_id}/revise', {'prompt': 'x', 'credits': 99999}).status_code, 422)
        job = self.post(f'/jobs/{job_id}/revise', {'prompt': '  转头放到 ±20°  ', 'name': '狐耳忍者·大幅度', 'credits': 300}).json()
        self.assertEqual((job['status'], job['stage'], job['name']), ('queued', 'build', '狐耳忍者·大幅度'))
        options = self.claim(['build'])['options']
        revise = options['revise']
        self.assertEqual((options['credits'], revise['prompt'], revise['minutes'], revise['stalled'], revise['credits'], len(revise['id'])), (482, '转头放到 ±20°', 54, 3, 182.4, 12))
        second = self.client.post(f'/api/live2d/worker/jobs/{job_id}/project', files={'file': ('a.zip', bundle())}, data={'report': '{}'}).json()['project_id']
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['status'], job['project_id'], 'revise' in job['options']), ('done', second, False))
        self.assertEqual((self.get(f'/projects/{first}')['name'], self.get(f'/projects/{second}')['name']), ('狐耳忍者', '狐耳忍者·大幅度'))
        # 停下或做不成时也去掉这次请求，之后照常开始的制作不会接着改
        self.post(f'/jobs/{job_id}/revise', {'prompt': '再改改'})
        self.assertEqual(self.post(f'/jobs/{job_id}/stop').json()['status'], 'review')
        self.assertNotIn('revise', self.get(f'/jobs/{job_id}')['options'])
        with self.sessions() as db:
            row = db.query(Live2DJob).filter_by(job_id=job_id).one()
            row.status, row.options = 'done', {**row.options, 'agent': 'agy'}
            db.commit()
        self.assertEqual(self.post(f'/jobs/{job_id}/revise', {'prompt': '改改'}).status_code, 422)

    def test_own_layers_must_match_the_picture(self):
        job_id = self.create()
        self.split(job_id)
        url = f'/api/live2d/jobs/{job_id}/layers/sword'
        self.assertEqual(self.client.post(url, files={'file': ('x.png', png((100, 100)))}).status_code, 422)
        self.assertEqual(self.client.post(f'{url}x', files={'file': ('x.png', png((768, 1024)))}).status_code, 404)
        layer = self.client.post(url, files={'file': ('x.png', png((768, 1024), (1, 2, 3, 255)))}).json()['layers']['layers'][0]
        self.assertEqual((layer['engine'], layer['check'], layer['label']), ('manual', {'ok': True}, '弯刀'))
        self.assertEqual((layer['box'], layer['size']), ([0, 0, 768, 1024], [768, 1024]))

    def test_redrawing_a_part_offers_a_candidate(self):
        project = self.upload(bundle(extra={'source.png': picture()})).json()['project_id']
        self.assertEqual(self.post(f'/projects/{project}/redraw', {'part': 'head'}).status_code, 503)
        self.claim()
        self.assertEqual(self.post(f'/projects/{project}/redraw', {'part': 'nobody'}).status_code, 404)
        job_id = self.post(f'/projects/{project}/redraw', {'part': 'head', 'note': '补全下巴', 'mode': 'whole'}).json()['job_id']
        claimed = self.claim(['redraw'])
        self.assertEqual((claimed['job_id'], claimed['project_id'], claimed['options']['part'], claimed['options']['group'], claimed['options']['mode']), (job_id, project, 'head', '头', 'whole'))
        self.post(f'/worker/jobs/{job_id}/release', {'layers': {'layers': [{'name': 'head', 'item': 'head', 'file': 'layers/a.png', 'rect': [1, 2, 3, 4]}]}})
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['status'], job['stage'], job['layers']['layers'][0]['rect']), ('review', 'redraw', [1, 2, 3, 4]))
        self.assertEqual(self.get('/jobs')['jobs'], [])  # 重画不混进“新建中”的列表
        self.assertEqual([(item['job_id'], item['part']) for item in self.get(f'/jobs?project_id={project}')['jobs']], [(job_id, 'head')])
        self.assertEqual(self.get('/jobs')['redraws'], [])  # 已经画完，不算正在画
        again = self.post(f'/projects/{project}/redraw', {'part': 'head'}).json()['job_id']
        self.assertEqual([item['job_id'] for item in self.get('/jobs')['redraws']], [again])
        self.claim(['redraw'])
        self.post(f'/worker/jobs/{again}/release', {'error': '没有画出来'})
        self.assertEqual((self.get(f'/jobs/{again}')['status'], self.get(f'/jobs/{again}')['error']), ('failed', '没有画出来'))
        self.assertEqual(self.client.delete(f'/api/live2d/projects/{project}').status_code, 200)
        self.assertFalse(self.folder(job_id).exists() or self.folder(again).exists())  # 工程删了，没处理的重画也不用留

    def test_an_action_is_planned_drawn_built_and_merged_into_the_project(self):
        project = self.upload(bundle(extra={'source.png': picture()})).json()['project_id']
        self.assertEqual(self.post('/projects/nothing/actions', {'wish': '出拳'}).status_code, 404)
        job_id = self.post(f'/projects/{project}/actions', {'wish': '挥拳攻击', 'options': {'effort': 'high', 'credits': 50}}).json()['job_id']
        job = self.get(f'/jobs/{job_id}')
        self.assertEqual((job['kind'], job['status'], job['stage'], job['name'], job['project_id'], job['plan']['id']), ('action', 'review', 'plan', '挥拳攻击', project, 'attack'))
        self.assertEqual((job['options']['wish'], job['options']['effort'], job['options']['credits']), ('挥拳攻击', 'high', 50))
        self.assertIn('faceX「脸转向右」', self.make_action_plan.call_args.args[1])
        self.assertEqual(self.get('/jobs')['jobs'], [])  # 不混进“新建中”的列表
        self.assertEqual([item['job_id'] for item in self.get(f'/jobs?project_id={project}')['actions']], [job_id])
        # 分镜能改，按动作的规则整理；要画的姿势图没画之前不能开始排动作
        edited = self.client.put(f'/api/live2d/jobs/{job_id}', json={'plan': {**job['plan'], 'seconds': 0.9, 'images': [{'title': 'x'}]}}).json()['plan']
        self.assertEqual((edited['seconds'], edited['images']), (0.9, []))
        self.claim()
        refused = self.post(f'/jobs/{job_id}/start', {'stage': 'build'})
        self.assertEqual(refused.status_code, 422)
        self.assertIn('向前出拳', refused.json()['detail'])
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'split'}).status_code, 200)
        self.assertEqual(self.claim(['split'])['job_id'], job_id)
        file = self.client.post(f'/api/live2d/worker/jobs/{job_id}/files', files={'file': ('x.png', png((768, 1024)))}, data={'path': 'extras/punch.png'}).json()['file']
        self.post(f'/worker/jobs/{job_id}/release', {'layers': {'extras': [{'id': 'punch', 'kind': 'pose', 'title': '向前出拳', 'engine': 'nanobanana', 'file': file, 'check': {'ok': True}}]}})
        self.assertEqual((self.get(f'/jobs/{job_id}')['status'], self.get(f'/jobs/{job_id}')['stage']), ('review', 'split'))
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'build'}).status_code, 200)
        claimed = self.claim(['build'])
        self.assertEqual((claimed['kind'], claimed['project_id'], claimed['options']['effort']), ('action', project, 'high'))
        # 制作期间用户又改了工程：交上来的只加新东西，用户的改动留着
        detail = self.get(f'/projects/{project}')
        renamed = {**detail['document'], 'character': {**detail['document']['character'], 'parts': [{**part, 'label': '大头'} if part['id'] == 'head' else part for part in detail['document']['character']['parts']]}}
        self.assertEqual(self.client.put(f'/api/live2d/projects/{project}', json={'revision': detail['revision'], 'document': renamed}).status_code, 200)
        url = f'/api/live2d/worker/jobs/{job_id}/action'
        clash = self.client.post(url, files={'file': ('a.zip', action_package(parts=[{'id': 'head', 'label': '头', 'texture': 'textures/h.png', 'rect': [0, 0, 4, 4], 'z': 1, 'mesh': [4, 4], 'bind': 'head'}]))}, data={'report': '{}'})
        self.assertEqual((clash.status_code, self.get(f'/jobs/{job_id}')['status'], self.get(f'/projects/{project}')['revision']), (422, 'running', 2))
        done = self.client.post(url, files={'file': ('a.zip', action_package())}, data={'report': json.dumps({'minutes': 21})})
        self.assertEqual(done.json(), {'action': 'attack', 'revision': 3})
        job, after = self.get(f'/jobs/{job_id}'), self.get(f'/projects/{project}')
        self.assertEqual((job['status'], job['report'], job['action']), ('done', {'minutes': 21, 'action': 'attack', 'revision': [2, 3]}, 'attack'))
        rig = after['document']['character']
        self.assertEqual((after['revision'], after['document']['active'], [item['id'] for item in after['document']['actions']]), (3, 'attack', ['idle', 'attack']))
        self.assertEqual(([part['label'] for part in rig['parts'] if part['id'] == 'head'], rig['parts'][-1]['id'], after['part_count']), (['大头'], 'fist', 4))
        self.assertTrue((self.storage.upload_dir / 'live2d' / '1' / project / rig['parts'][-1]['texture']).is_file())
        self.assertEqual(after['document']['actions'][1]['events'], [[9, 'hit']])
        # 再做一版：编号重了就加 -2
        self.assertEqual(self.post(f'/jobs/{job_id}/start', {'stage': 'build'}).status_code, 200)
        self.claim(['build'])
        self.assertEqual(self.client.post(url, files={'file': ('a.zip', action_package(parts=[], controls={}))}, data={'report': '{}'}).json()['action'], 'attack-2')
        # 工程删了，加动作的任务也一起删
        self.assertEqual(self.client.delete(f'/api/live2d/projects/{project}').status_code, 200)
        self.assertFalse(self.folder(job_id).exists())
        self.assertEqual(self.client.get(f'/api/live2d/jobs/{job_id}').status_code, 404)

    def test_a_side_view_character_is_planned_and_acted_as_one(self):
        job_id = self.create(wish='', view='side')
        self.assertEqual((self.get(f'/jobs/{job_id}')['options']['view'], self.make_plan.call_args.kwargs['view']), ('side', 'side'))
        self.assertEqual(self.get(f"/jobs/{self.create()}")['options']['view'], 'front')
        self.assertEqual(self.client.post('/api/live2d/jobs', files={'file': ('a.png', picture(), 'image/png')}, data={'view': 'top'}).status_code, 422)
        # 侧面角色（character.facing）加动作时，写分镜的人知道它是横版的
        side = {**character(), 'facing': 'right'}
        project = self.upload(bundle(rig=side, extra={'source.png': picture()})).json()['project_id']
        self.post(f'/projects/{project}/actions', {'wish': '走路'})
        self.assertTrue(self.make_action_plan.call_args.kwargs['side'])
        front = self.upload(bundle(extra={'source.png': picture()})).json()['project_id']
        self.post(f'/projects/{front}/actions', {'wish': '攻击'})
        self.assertFalse(self.make_action_plan.call_args.kwargs['side'])

    def test_multi_view_action_job_is_bound_to_its_original_view(self):
        front = self.imported(extra={'source.png': picture()})
        side = self.imported(rig={**character(), 'facing': 'right'}, extra={'source.png': picture()})
        pair = self.post(f"/projects/{front['project_id']}/combine", {
            'other_id': side['project_id'], 'revision': 1, 'other_revision': 1,
        }).json()['views']
        active = pair['side']
        job = self.post(f'/projects/{active}/actions', {'wish': '侧面攻击'}).json()['job_id']
        self.assertTrue(self.make_action_plan.call_args.kwargs['side'])
        self.claim()
        plan = self.get(f'/jobs/{job}')['plan']
        plan['poses'] = []
        self.assertEqual(self.post(f'/jobs/{job}/start', {'stage': 'build', 'plan': plan}).status_code, 200)
        self.assertEqual(self.claim(['build'])['project_id'], active)
        done = self.client.post(f'/api/live2d/worker/jobs/{job}/action', files={'file': ('a.zip', action_package())})
        self.assertEqual(done.status_code, 200, done.text)
        self.assertEqual(self.get(f'/projects/{active}')['document']['active'], 'attack')
        for key in (pair['front'], front['project_id'], side['project_id']):
            self.assertEqual(self.get(f'/projects/{key}')['document']['active'], 'idle')
            self.assertEqual(self.get(f'/jobs?project_id={key}')['actions'], [])
        self.assertEqual(self.client.delete(f"/api/live2d/projects/{pair['front']}").status_code, 200)
        self.assertEqual(self.client.get(f'/api/live2d/jobs/{job}').status_code, 404)

    def test_an_action_plan_can_be_rewritten_and_needs_a_project_picture(self):
        bare = self.upload(bundle()).json()['project_id']
        self.assertEqual(self.post(f'/projects/{bare}/actions', {'wish': '点头'}).status_code, 422)
        project = self.upload(bundle(extra={'source.png': picture()})).json()['project_id']
        job_id = self.post(f'/projects/{project}/actions', {'wish': '点头', 'name': '点点头'}).json()['job_id']
        self.assertEqual(self.get(f'/jobs/{job_id}')['name'], '点点头')  # 自己起的名字不被分镜换掉
        replanned = self.post(f'/jobs/{job_id}/plan', {'wish': '用力点两下头'}).json()
        self.assertEqual(replanned['status'], 'planning')
        self.assertEqual((self.get(f'/jobs/{job_id}')['status'], self.make_action_plan.call_args.args[2]), ('review', '用力点两下头'))
        self.assertEqual(self.client.post(f'/api/live2d/worker/jobs/{job_id}/action', files={'file': ('a.zip', action_package())}).status_code, 409)  # 没在做的任务交不了

    def test_jobs_and_workers_stay_within_one_account(self):
        job_id = self.create()
        self.claim()
        self.post(f'/jobs/{job_id}/start', {'stage': 'split'})
        self.user = 2
        self.assertFalse(self.get('/jobs')['enabled'])
        self.assertIsNone(self.claim(worker='other'))
        for method, path in (('get', ''), ('delete', ''), ('post', '/stop'), ('post', '/start')):
            self.assertIn(getattr(self.client, method)(f'/api/live2d/jobs/{job_id}{path}', **({'json': {'stage': 'split'}} if method == 'post' else {})).status_code, (404,))
        self.assertEqual(self.post(f'/worker/jobs/{job_id}/progress', {'worker': 'other'}).status_code, 404)
        self.assertEqual(self.client.post(f'/api/live2d/worker/jobs/{job_id}/files', files={'file': ('x.png', png())}, data={'path': 'layers/a.png'}).status_code, 404)

    def test_worker_files_stay_in_the_job_folder(self):
        job_id = self.create()
        self.claim()
        self.post(f'/jobs/{job_id}/start', {'stage': 'split'})
        self.claim()
        for path in ('../x.png', 'layers/../../x.png', 'other/x.png', 'layers/x.txt', 'layers/X.png'):
            self.assertEqual(self.client.post(f'/api/live2d/worker/jobs/{job_id}/files', files={'file': ('x.png', png())}, data={'path': path}).status_code, 422)

    def test_a_job_is_not_given_to_a_closed_connection(self):
        job_id = self.create()
        self.claim()
        self.post(f'/jobs/{job_id}/start', {'stage': 'split'})

        async def gone(request):
            return True

        with patch('fastapi.Request.is_disconnected', gone):
            self.assertIsNone(self.claim())
        self.assertEqual(self.get(f'/jobs/{job_id}')['status'], 'queued')
        self.assertEqual(self.claim()['job_id'], job_id)

    def test_unfinished_rows_are_kept_until_the_start(self):
        job_id = self.create()
        self.claim()
        plan = self.get(f'/jobs/{job_id}')['plan']
        plan['images'].append({'id': 'part_1', 'title': '新图层', 'draw': '', 'use': True})
        plan['hints'].append({'id': 'hint_1', 'title': '', 'ask': '', 'use': False})
        plan['story'].append({'time': '', 'text': ''})
        saved = self.client.put(f'/api/live2d/jobs/{job_id}', json={'plan': plan}).json()['plan']
        self.assertEqual((saved['images'][-1]['id'], saved['hints'][-1]['id'], saved['story'][-1]), ('part_1', 'hint_1', {'time': '', 'text': ''}))
        refused = self.post(f'/jobs/{job_id}/start', {'stage': 'split'})
        self.assertEqual((refused.status_code, '“新图层”还没写' in refused.text), (422, True))
        saved['images'][-1]['draw'] = '一只小鸟'
        started = self.post(f'/jobs/{job_id}/start', {'stage': 'split', 'plan': saved}).json()['plan']
        self.assertEqual((started['images'][-1]['draw'], len(started['hints']), started['story'][-1]['text'] != ''), ('一只小鸟', len(plan['hints']) - 1, True))

    def test_changing_the_order_in_the_plan_moves_finished_layers(self):
        job_id = self.create()
        self.split(job_id)
        with self.sessions() as db:
            row = db.query(Live2DJob).filter(Live2DJob.job_id == job_id).one()
            row.layers = {**row.layers, 'layers': [{**row.layers['layers'][0], 'z': 1.5, 'note': '前后次序按原图调整过'}]}
            db.commit()
        plan = self.get(f'/jobs/{job_id}')['plan']
        sword = next(item for item in plan['images'] if item['id'] == 'sword')
        layer = lambda: self.client.put(f'/api/live2d/jobs/{job_id}', json={'plan': plan}).json()['layers']['layers'][0]
        sword['title'] = '弯刀'
        self.assertEqual((layer()['z'], 'note' in layer()), (1.5, True))  # 只改了名字，自动调整过的次序还在
        sword['z'] = 9
        self.assertEqual((layer()['z'], 'note' in layer()), (9, False))

    def test_files_are_handled_without_holding_the_job_row(self):
        """锁着任务行去存文件，报进度的请求会在主循环上等锁，整个后端就卡住了。"""
        sessions, busy, real_store, real_unpack = [], [], jobs.store_file, store.unpack

        def tracked():
            with self.sessions() as db:
                sessions.append(db)
                yield db

        def watch(real):
            return lambda *args, **options: (busy.append(sessions[-1].in_transaction()), real(*args, **options))[1]

        self.client.app.dependency_overrides[get_db] = tracked
        with patch('server.live2d.jobs.store_file', side_effect=watch(real_store)), patch('server.live2d.store.unpack', side_effect=watch(real_unpack)):
            job_id = self.create()
            self.split(job_id)
            self.client.post(f'/api/live2d/jobs/{job_id}/layers/sword', files={'file': ('x.png', png((768, 1024)))})
            self.post(f'/jobs/{job_id}/start', {'stage': 'build'})
            self.claim(['build'])
            self.assertEqual(self.client.post(f'/api/live2d/worker/jobs/{job_id}/project', files={'file': ('a.zip', bundle())}, data={'report': '{}'}).status_code, 200)
        self.assertEqual(busy, [False, False, False])


if __name__ == '__main__':
    unittest.main()
