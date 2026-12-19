"""Live2D 工程：格式检查、导入工程包、保存冲突、归属隔离和贴图清理。"""
import copy
import importlib
import io
import json
import os
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from agent_bridge_support import add_round, add_users, memory_database, temporary_storage
from server.ai_draw_service import get_ai_draw_service
from server.auth import get_current_user
from server.database import get_db
from server.generation.events import EventPublisher
from server.live2d import store
from server.live2d.schema import check_action, check_character, loop_notes
from server.models import Live2DProject
from utils.media_file_references import delete_unreferenced_media


def png(size=(12, 10), color=(200, 40, 60, 255), mode='RGBA'):
    buffer = io.BytesIO()
    Image.new(mode, size, color if mode == 'RGBA' else color[:3]).save(buffer, format='PNG')
    return buffer.getvalue()


def character():
    """两根骨头、一条弹簧、三个部件的最小角色。"""
    field = lambda label, low, high, unit='°': {'label': label, 'min': low, 'max': high, 'unit': unit, 'default': 0}
    return {
        'version': 1, 'name': '小测试', 'stage': [-8, -8, 80, 80], 'atlas': 512,
        'controls': {
            'faceX': {'label': '脸转向右', 'fields': [field('脸转向右', -12, 12)]},
            'hip': {'label': '胯部', 'fields': [field('横移', -10, 10, 'px'), field('纵移', -10, 10, 'px')]},
            'swayTail': {'label': '马尾', 'fields': [field('向右摆', -1, 1, '比例')]},
        },
        'responses': [{'id': 'inside', 'driver': 'faceX', 'keys': [[-12, 1], [12, -1]]}],
        'bones': [
            {'id': 'hip', 'at': [32, 50], 'control': 'hip'},
            {'id': 'head', 'kind': 'local', 'at': [32, 20], 'parent': 'hip', 'control': [0, ['inside', 0, 2]]},
        ],
        'volumes': {'turn': {'center': [32, 20, 10, 10], 'yaw': 'faceX', 'pitch': 0}},
        'physics': {'hz': 120, 'warmup': 1, 'chains': {'tail': {
            'line': [[40, 20], [42, 26], [44, 32]], 'hz': 2.2, 'damping': .5, 'inertia': [1, 1], 'wind': [3, 1], 'limit': [8, 8],
            'phase': 0, 'follow': .5, 'air': 1, 'gravity': 10, 'sway': [['swayTail', 0, 6], 0],
        }}},
        'parts': [
            {'id': 'body', 'label': '身体', 'texture': 'textures/body.png', 'rect': [26, 30, 12, 10], 'z': 1, 'mesh': [6, 5], 'bind': {'axis': [0, 1], 'keys': [[30, 'head'], [38, 'hip']]}},
            {'id': 'head', 'label': '头', 'texture': 'textures/head.png', 'rect': [26, 14, 12, 10], 'z': 2, 'mesh': [6, 5], 'bind': 'head', 'volume': 'turn', 'depth': [10, 5]},
            {'id': 'tail', 'label': '马尾', 'texture': 'textures/tail.png', 'rect': [38, 20, 12, 10], 'z': 0, 'mesh': [4, 4], 'bind': 'head', 'spring': 'tail'},
        ],
        'groups': [{'id': 'head', 'label': '头', 'parts': ['head', 'tail']}],
        'panels': [{'id': 'pose', 'label': '姿势', 'fields': [['faceX', 0], ['hip', 1]]}],
        'handles': [{'label': '头', 'parts': ['head'], 'drag': [['faceX', 0]], 'shift': []}],
    }


def action():
    return {'label': '待机', 'fps': 24, 'frames': 48, 'loop': True, 'channels': {'faceX': [[0, 0], [24, 6], [48, 0]], 'hip': {'waves': [[[1, 2, 0]], [[2, 1, 90, 3]]]}}, 'wind': [[.5, 2, 0]], 'effects': []}


def bundle(rig=None, actions=None, textures=None, extra=None, prefix=''):
    rig = rig or character()
    files = {'character.json': json.dumps(rig, ensure_ascii=False), **{f'actions/{name}.json': json.dumps(value) for name, value in (actions or {'idle': action()}).items()}}
    files.update(textures if textures is not None else {part['texture']: png(color=(index * 60, 80, 120, 255)) for index, part in enumerate(rig['parts'])})
    files.update(extra or {})
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        for name, data in files.items():
            archive.writestr(prefix + name, data)
    return buffer.getvalue()


class Live2DSchemaTests(unittest.TestCase):
    def test_minimal_character_and_action_pass(self):
        self.assertEqual(check_character(character()), [])
        self.assertEqual(check_action(action(), character()), [])

    def test_broken_references_are_named(self):
        cases = {
            '没有叫 nobody 的骨头': lambda c: c['parts'][1].update(bind='nobody'),
            '没有叫 hop 的通道': lambda c: c['bones'][0].update(control='hop'),
            '没有叫 rope 的弹簧': lambda c: c['parts'][2].update(spring='rope'),
            '没有叫 side 的体积': lambda c: c['parts'][1].update(volume='side'),
            '编号重复': lambda c: c['parts'].append(dict(c['parts'][0])),
            '要写在它前面': lambda c: c['bones'].reverse(),
            '宽和高应该是': lambda c: c['parts'][0].update(rect=[0, 0, 12.5, 10]),
            '应该写成 textures/名字.png': lambda c: c['parts'][0].update(texture='../../secret.png'),
            '网格太密': lambda c: c['parts'][0].update(rect=[0, 0, 2048, 2048], mesh=[1, 1]),
            '已经在别的组里': lambda c: c['groups'].append({'id': 'again', 'label': '又', 'parts': ['head']}),
            '而且要在 controls 里': lambda c: c['panels'][0]['fields'].append(['hip', 5]),
            '和上一个点重合': lambda c: c['physics']['chains']['tail'].update(line=[[1, 1], [1, 1], [2, 2]]),
        }
        for expected, damage in cases.items():
            with self.subTest(expected):
                data = character()
                damage(data)
                self.assertTrue(any(expected in problem for problem in check_character(data)), check_character(data))

    def test_expression_presets_name_real_channels(self):
        data = character()
        data['expressions'] = {'smile': {'label': '微笑', 'values': {'faceX': [4], 'hip': [1, -2]}}}
        self.assertEqual(check_character(data), [])
        cases = {
            '没有通道 blush': {'smile': {'label': '微笑', 'values': {'blush': [1]}}},
            '应该是 1～2 个数字': {'smile': {'label': '微笑', 'values': {'hip': [1, 2, 3]}}},
            '编号只能用': {'1st': {'label': '一', 'values': {'faceX': [1]}}},
            '应该是 1～30 个字': {'smile': {'label': '', 'values': {'faceX': [1]}}},
            '应该有 1～200 项': {'smile': {'label': '空', 'values': {}}},
        }
        for expected, presets in cases.items():
            with self.subTest(expected):
                data = character()
                data['expressions'] = presets
                self.assertTrue(any(expected in problem for problem in check_character(data)), check_character(data))

    def test_hostile_types_are_reported_not_raised(self):
        for path in (('parts',), ('bones',), ('controls',), ('physics',), ('stage',), ('groups',), ('volumes',), ('eyes',), ('mouth',), ('handles',)):
            for value in (None, 3, 'x', [], {}, [[]], [{}], [{'id': []}], {'a': []}, [{'id': {}, 'parts': 4}], float('nan')):
                data = character()
                data[path[0]] = value
                self.assertIsInstance(check_character(data), list)
        for key in ('id', 'bind', 'volume', 'spring', 'eye', 'mask', 'opacity', 'texture', 'rect', 'mesh', 'depth', 'adjust'):
            for value in (3, [], {}, [[]], {'keys': 4}, 'zz', float('inf')):
                data = character()
                data['parts'][0][key] = value
                self.assertIsInstance(check_character(data), list)
        for value in (None, 3, [], {'fps': 'x'}, {**action(), 'channels': {'faceX': [[]]}}, {**action(), 'channels': {'faceX': {'waves': 4}}}, {**action(), 'effects': [{}]}, {**action(), 'wind': [3]}):
            self.assertTrue(check_action(value, character()))

    def test_nan_and_infinity_are_rejected(self):
        data = character()
        data['parts'][0]['z'] = float('nan')
        self.assertTrue(check_character(data))
        moved = action()
        moved['channels']['faceX'][1][1] = float('inf')
        self.assertTrue(check_action(moved, character()))

    def test_action_events_are_frame_and_name_pairs(self):
        self.assertEqual(check_action({**action(), 'events': [[0, 'start'], [12, '命中']]}, character()), [])
        for events in ([[99, 'late']], [[3]], [['3', 'x']], [[3, '']], 'hit'):
            with self.subTest(events=events):
                self.assertTrue(check_action({**action(), 'events': events}, character()))

    def test_ease_marks_sit_on_existing_keyframes(self):
        keyed = {**action(), 'channels': {'faceX': [[0, 0], [12, 5], [48, 0]], 'hip': {'waves': [[[1, 2, 0]]]}}}
        self.assertEqual(check_action({**keyed, 'ease': {'faceX': [[12, 'in'], [0, 'both']]}}, character()), [])
        for ease in ({'faceX': [[13, 'in']]}, {'faceX': [[12, 'fast']]}, {'faceX': [[12]]}, {'hip': [[0, 'in']]}, {'nothing': [[0, 'in']]}, {'faceX': 'in'}):
            with self.subTest(ease=ease):
                self.assertTrue(check_action({**keyed, 'ease': ease}, character()))

    def test_side_characters_name_their_facing_and_cycles_their_travel(self):
        self.assertEqual(check_character({**character(), 'facing': 'right'}), [])
        self.assertTrue(check_character({**character(), 'facing': 'up'}))
        self.assertEqual(check_action({**action(), 'travel': 180.5}, character()), [])
        for travel in (-3, 'far', 99999):
            with self.subTest(travel=travel):
                self.assertTrue(check_action({**action(), 'travel': travel}, character()))

    def test_keyframes_must_run_forward_and_stay_inside(self):
        for rows, expected in (([[0, 0], [0, 1]], '从小到大'), ([[2, 0], [4, 1]], '第 0 帧'), ([[0, 0], [99, 0]], '超过了总帧数'), ([[0, 0, 0]], '每行应该是')):
            broken = {**action(), 'channels': {'faceX': rows}}
            self.assertTrue(any(expected in problem for problem in check_action(broken, character())))

    def test_loop_seam_is_only_a_reminder(self):
        open_ended = {**action(), 'channels': {'faceX': [[0, 0], [48, 5]]}}
        self.assertEqual(check_action(open_ended, character()), [])
        self.assertEqual(len(loop_notes(open_ended, character())), 1)
        full_turn = {**action(), 'channels': {'faceX': [[0, 0], [48, 360]]}}
        self.assertEqual(loop_notes(full_turn, character()), [])


class Live2DCase(unittest.TestCase):
    """带临时数据库、临时上传目录和已登录用户的接口测试。routers 写要装上的路由。"""

    routers = ('live2d',)

    def setUp(self):
        self.engine, self.sessions = memory_database(self)
        add_users(self.sessions, 'one', 'two')
        self.storage = temporary_storage(self)
        for target in ('server.live2d.store.get_file_storage', 'server.live2d.export.get_file_storage'):
            patcher = patch(target, return_value=self.storage)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.user, self.events = 1, []
        publisher = EventPublisher()
        publisher.subscribe(self.events.append)
        app = FastAPI()
        for name in self.routers:
            app.include_router(importlib.import_module(f'server.api.{name}').router, prefix='/api')

        def database():
            with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = database
        app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=self.user, username=f'user{self.user}')
        app.dependency_overrides[get_ai_draw_service] = lambda: SimpleNamespace(events=publisher)
        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def upload(self, data, **form):
        return self.client.post('/api/live2d/projects/import', files={'file': ('a.zip', data, 'application/zip')}, data=form)

    def imported(self, **options):
        response = self.upload(bundle(**options))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def folder(self, project_id, user=1):
        return self.storage.upload_dir / 'live2d' / str(user) / project_id


class Live2DViewTests(Live2DCase):
    root = '/api/live2d/projects/'

    def combine(self, one, two, **options):
        return self.client.post(self.root + one['project_id'] + '/combine', json={
            'other_id': two['project_id'], 'revision': one['revision'], 'other_revision': two['revision'], **options})

    def test_combined_project_owns_two_independent_copies_with_one_card(self):
        front = self.imported(extra={'source.png': png((64, 64))})
        side = self.imported(rig={**character(), 'facing': 'left'}, actions={'walk': {**action(), 'travel': 45}})
        response = self.combine(side, front, name='小测试 · 全身', height=380, default_view='side')
        self.assertEqual(response.status_code, 200, response.text)
        combined = response.json()
        views = combined['views']
        self.assertEqual((combined['view'], views['front'], views['default_view'], views['height']), ('front', combined['project_id'], 'side', 380))
        self.assertEqual(len({front['project_id'], side['project_id'], views['front'], views['side']}), 4)
        listing = self.client.get(self.root[:-1]).json()['projects']
        self.assertEqual((len(listing), listing[0]['part_count'], listing[0]['views']), (3, 6, views))
        for view, old in [('front', front), ('side', side)]:
            url = self.root + views[view]
            self.assertEqual(self.client.delete(self.root + old['project_id']).status_code, 200)
            d = self.client.get(url).json()
            self.assertEqual((d['view'], d['document'], d['name']), (view, old['document'], combined['name']))
            self.assertTrue((self.folder(views[view]) / d['document']['character']['parts'][0]['texture']).is_file())
            self.assertEqual(self.client.get(url + '/original').json()['document'], old['document'])
        self.assertTrue((self.storage.upload_dir / combined['source_image'].removeprefix('/uploads/')).is_file())
        # 改侧面的动作和正面并行保存，改名、默认朝向和身高则让另一侧过期。
        data = copy.deepcopy(side['document'])
        data['actions'][0]['travel'] = 55
        a, b = [self.root + views[v] for v in ('front', 'side')]
        self.assertEqual(self.client.get(a + '?view=side').json()['project_id'], views['side'])
        self.assertEqual(self.client.get(b + '?view=front').json()['project_id'], views['front'])
        self.assertEqual(self.client.put(b, json={'revision': 1, 'document': data}).status_code, 200)
        self.assertEqual(self.client.get(a).json()['revision'], 1)
        self.assertEqual(self.client.put(a, json={'revision': 1, 'document': data}).status_code, 422)
        saved = self.client.put(a, json={'revision': 1, 'name': '新名', 'view_settings': {'default_view': 'front', 'height': 420}})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(self.client.put(b, json={'revision': 2, 'document': data}).status_code, 409)
        after = self.client.get(b).json()
        self.assertEqual((after['name'], after['views']['height'], after['views']['default_view'], after['document']), ('新名', 420, 'front', data))
        self.assertEqual(self.client.get(a).json()['document'], front['document'])
        duplicated = self.client.post(b + '/duplicate').json()
        self.assertEqual(duplicated['views']['height'], 420)
        self.assertEqual(self.client.delete(b).status_code, 409)
        self.assertEqual(self.client.delete(a).status_code, 200)
        for key in ('front', 'side'):
            self.assertFalse(self.folder(views[key]).exists())
            self.assertEqual(self.client.get(self.root + views[key]).status_code, 404)
            self.assertEqual(self.client.get(self.root + duplicated['views'][key]).status_code, 200)
        self.assertEqual(len(self.client.get(self.root[:-1]).json()['projects']), 1)

    def test_views_reject_stale_mismatched_and_foreign_sources_and_rollback_files(self):
        front, other = self.imported(), self.imported()
        side = self.imported(rig={**character(), 'facing': 'right'})
        self.assertEqual(self.combine(front, front).status_code, 422)
        self.assertEqual(self.combine(front, other).status_code, 422)
        self.assertEqual(self.combine(front, side, other_revision=2).status_code, 409)
        self.assertEqual(self.combine(front, side, height=-1).status_code, 422)
        self.user = 2
        theirs = self.imported()
        self.assertEqual(self.combine(theirs, side).status_code, 404)
        self.user = 1
        before = list(self.folder(front['project_id']).parent.iterdir())
        (self.folder(side['project_id']) / side['document']['character']['parts'][0]['texture']).unlink()
        self.assertEqual(self.combine(front, side).status_code, 422)
        self.assertCountEqual(list(self.folder(front['project_id']).parent.iterdir()), before)
        self.assertEqual(len(self.client.get(self.root[:-1]).json()['projects']), 3)

    def test_two_view_web_backup_with_colliding_texture_names(self):
        files = {'project.json': json.dumps({'views': {'height': 399, 'default_view': 'side'}})}
        with zipfile.ZipFile(io.BytesIO(bundle(rig={**character(), 'facing': 'right'}, actions={'run': action()}))) as z:
            files.update({'views/side/' + name: z.read(name) for name in z.namelist()})
        files['views/side/textures/body.png'] = png(color=(9, 108, 90, 255))
        main = self.imported(extra=files, prefix='actor/')
        self.assertEqual(main['views']['height'], 399)
        side = self.client.get(self.root + main['views']['side']).json()
        self.assertEqual(side['document']['active'], 'run')
        self.assertNotEqual(main['document']['character']['parts'][0]['texture'], side['document']['character']['parts'][0]['texture'])
        self.user = 2
        self.assertEqual(self.client.get(self.root + main['views']['side']).status_code, 404)
        self.assertEqual(self.client.get(self.root[:-1]).json()['projects'], [])
        self.user = 1
        files['views/side/textures/body.png'] = b'broken'
        self.assertEqual(self.upload(bundle(extra=files)).status_code, 422)
        del files['views/side/character.json']
        self.assertEqual(self.upload(bundle(extra=files)).status_code, 422)
        self.assertEqual(len(list(self.folder(main['project_id']).parent.iterdir())), 2)


class Live2DProjectTests(Live2DCase):
    def test_import_stores_textures_by_content_and_keeps_the_original(self):
        project = self.imported(extra={'source.png': png((64, 64)), 'index.html': '<script>1</script>', 'engine.js': 'x'}, prefix='mage/')
        self.assertEqual((project['name'], project['revision'], project['part_count']), ('小测试', 1, 3))
        paths = [part['texture'] for part in project['document']['character']['parts']]
        for path in paths:
            self.assertRegex(path, r'^textures/(body|head|tail)-[0-9a-f]{10}\.png$')
            self.assertTrue((self.folder(project['project_id']) / path).is_file())
        self.assertEqual(project['base_url'], f"/uploads/live2d/1/{project['project_id']}/")
        self.assertRegex(project['source_image'], r'/source-[0-9a-f]{10}\.png$')
        self.assertEqual(project['document']['active'], 'idle')
        self.assertEqual(project['document']['actions'][0]['label'], '待机')
        stored = sorted(path.relative_to(self.folder(project['project_id'])).as_posix() for path in self.folder(project['project_id']).rglob('*') if path.is_file())
        self.assertEqual(len(stored), 4)
        original = self.client.get(f"/api/live2d/projects/{project['project_id']}/original").json()['document']
        self.assertEqual(original, project['document'])
        self.assertEqual(self.imported()['name'], '小测试 2')

    def test_import_refuses_bad_bundles_and_leaves_nothing_behind(self):
        broken = character()
        broken['parts'][1]['bind'] = 'nobody'
        cases = [
            (b'not a zip', 415, 'ZIP'),
            (bundle(rig=broken), 422, 'nobody'),
            (bundle(textures={'textures/body.png': png()}), 422, '缺少贴图'),
            (bundle(textures={part['texture']: png((20, 20)) for part in character()['parts']}), 422, '贴图是 20×20'),
            (bundle(textures={part['texture']: b'GIF89a' for part in character()['parts']}), 422, 'PNG'),
            (bundle(actions={'idle': {**action(), 'channels': {'nothing': [[0, 0]]}}}), 422, 'controls 里没有这个通道'),
            (bundle(extra={'copy/character.json': '{}'}), 422, '正好有一个'),
            (bundle(extra={'character.json': '{'}), 422, 'JSON'),
        ]
        for data, status, text in cases:
            with self.subTest(text):
                response = self.upload(data)
                self.assertEqual(response.status_code, status, response.text)
                self.assertIn(text, response.json()['detail'])
        self.assertEqual(self.client.get('/api/live2d/projects').json(), {'projects': []})
        self.assertEqual([path for path in (self.storage.upload_dir / 'live2d').rglob('*') if path.is_file()], [])

    def test_archive_names_cannot_escape_the_project(self):
        project = self.imported(extra={'../../../evil.png': png(), 'textures/../../evil.png': png(), '/abs.png': png()})
        files = [path.name for path in self.storage.upload_dir.rglob('*.png')]
        self.assertEqual(len(files), 3)
        self.assertFalse(any('evil' in name or 'abs' in name for name in files), files)
        self.assertEqual(project['part_count'], 3)

    def test_oversized_archives_are_refused(self):
        with patch.object(store, 'MAX_BUNDLE_ENTRIES', 3):
            self.assertEqual(self.upload(bundle()).status_code, 413)
        with patch.object(store, 'MAX_UNPACKED_BYTES', 100):
            self.assertEqual(self.upload(bundle()).status_code, 413)
        with patch.object(store, 'MAX_BUNDLE_BYTES', 100):
            self.assertEqual(self.upload(bundle()).status_code, 413)

    def test_projects_belong_to_their_owner(self):
        project_id = self.imported()['project_id']
        self.user = 2
        self.assertEqual(self.client.get('/api/live2d/projects').json()['projects'], [])
        url = f'/api/live2d/projects/{project_id}'
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.get(f'{url}/original').status_code, 404)
        self.assertEqual(self.client.put(url, json={'revision': 1, 'name': '偷改'}).status_code, 404)
        self.assertEqual(self.client.post(f'{url}/duplicate').status_code, 404)
        self.assertEqual(self.client.post(f'{url}/textures', files={'file': ('a.png', png())}).status_code, 404)
        self.assertEqual(self.client.post(f'{url}/thumbnail', files={'file': ('a.png', png())}).status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)
        self.user = 1
        self.assertEqual(self.client.get(url).json()['name'], '小测试')

    def test_save_counts_revisions_and_detects_conflicts(self):
        project = self.imported()
        url = f"/api/live2d/projects/{project['project_id']}"
        document = copy.deepcopy(project['document'])
        document['character']['parts'][0]['adjust'] = [3, 0, 0, 1, 1]
        saved = self.client.put(url, json={'revision': 1, 'document': document, 'name': ' 改名 '})
        self.assertEqual((saved.status_code, saved.json()['revision'], saved.json()['name']), (200, 2, '改名'))
        stale = self.client.put(url, json={'revision': 1, 'document': project['document']})
        self.assertEqual(stale.status_code, 409)
        current = self.client.get(url).json()
        self.assertEqual(current['document']['character']['parts'][0]['adjust'], [3, 0, 0, 1, 1])
        self.assertNotIn('adjust', self.client.get(f'{url}/original').json()['document']['character']['parts'][0])

    def test_invalid_documents_are_not_saved(self):
        project = self.imported()
        url = f"/api/live2d/projects/{project['project_id']}"
        broken = copy.deepcopy(project['document'])
        broken['character']['parts'][0]['z'] = 'front'
        response = self.client.put(url, json={'revision': 1, 'document': broken})
        self.assertEqual(response.status_code, 422)
        self.assertIn('部件 body.z', response.json()['detail'])
        missing = copy.deepcopy(project['document'])
        missing['character']['parts'][0]['texture'] = 'textures/never-uploaded.png'
        self.assertEqual(self.client.put(url, json={'revision': 1, 'document': missing}).status_code, 422)
        doubled = copy.deepcopy(project['document'])
        doubled['actions'].append(doubled['actions'][0])
        self.assertEqual(self.client.put(url, json={'revision': 1, 'document': doubled}).status_code, 422)
        self.assertEqual(self.client.get(url).json()['revision'], 1)

    def test_values_the_database_cannot_hold_are_refused(self):
        project = self.imported()
        url = f"/api/live2d/projects/{project['project_id']}"
        odd = copy.deepcopy(project['document'])
        odd['character']['comment'] = float('nan')  # 格式检查不认识的字段也不能混进去
        body = json.dumps({'revision': 1, 'document': odd})
        self.assertEqual(self.client.put(url, content=body, headers={'Content-Type': 'application/json'}).status_code, 422)
        self.assertEqual(self.upload(bundle(extra={'notcharacter.json': '{}'})).status_code, 200)

    def test_texture_upload_converts_to_rgba_and_refuses_other_files(self):
        project = self.imported()
        url = f"/api/live2d/projects/{project['project_id']}/textures"
        body = self.client.post(url, files={'file': ('x.png', png((14, 9), mode='RGB'))}, data={'part': 'body'}).json()
        self.assertRegex(body['texture'], r'^textures/body-[0-9a-f]{10}\.png$')
        self.assertEqual((body['width'], body['height']), (14, 9))
        with Image.open(self.folder(project['project_id']) / body['texture']) as image:
            self.assertEqual(image.mode, 'RGBA')
        odd = self.client.post(url, files={'file': ('x.png', png())}, data={'part': '../../左手'}).json()['texture']
        self.assertRegex(odd, r'^textures/[A-Za-z0-9_]+-[0-9a-f]{10}\.png$')
        self.assertEqual(self.client.post(url, files={'file': ('x.png', b'<svg/>')}).status_code, 422)
        self.assertEqual(self.client.post(url, files={'file': ('x.png', png((3000, 4)))}).status_code, 413)

    def test_unused_textures_are_swept_after_a_week_but_the_original_stays(self):
        project = self.imported()
        project_id, url = project['project_id'], f"/api/live2d/projects/{project['project_id']}"
        fresh = self.client.post(f'{url}/textures', files={'file': ('x.png', png((12, 10), (1, 2, 3, 255)))}, data={'part': 'body'}).json()['texture']
        unused = self.client.post(f'{url}/textures', files={'file': ('x.png', png((12, 10), (9, 9, 9, 255)))}, data={'part': 'body'}).json()['texture']
        document = copy.deepcopy(project['document'])
        replaced = document['character']['parts'][0]['texture']
        document['character']['parts'][0]['texture'] = fresh
        old = time.time() - 8 * 24 * 3600
        for path in (self.folder(project_id) / 'textures').glob('*.png'):
            os.utime(path, (old, old))
        self.assertEqual(self.client.put(url, json={'revision': 1, 'document': document}).status_code, 200)
        left = {path.name for path in (self.folder(project_id) / 'textures').glob('*.png')}
        self.assertIn(fresh.split('/')[-1], left)
        self.assertIn(replaced.split('/')[-1], left)  # 最初版本还在用
        self.assertNotIn(unused.split('/')[-1], left)

    def test_a_bundle_remembers_the_action_order(self):
        clips = {'attack': action(), 'idle': action()}
        data = bundle(actions=clips, extra={'project.json': json.dumps({'active': 'idle', 'actions': ['idle', 'attack']})})
        document = self.upload(data).json()['document']
        self.assertEqual(([item['id'] for item in document['actions']], document['active']), (['idle', 'attack'], 'idle'))
        for odd in ('[]', '{"actions": 3, "active": 5}', '{"actions": [1, "attack"], "active": "nobody"}'):
            document = self.upload(bundle(actions=clips, extra={'project.json': odd})).json()['document']
            self.assertEqual((sorted(item['id'] for item in document['actions']), document['active']), (['attack', 'idle'], 'attack'))

    def test_a_texture_replaced_today_survives_so_undo_still_saves(self):
        """期限从换下来那一刻算：八天前上传、今天才换掉的贴图不能马上删，不然一撤销就存不了。"""
        project = self.imported()
        project_id, url = project['project_id'], f"/api/live2d/projects/{project['project_id']}"
        upload = lambda shade: self.client.post(f'{url}/textures', files={'file': ('x.png', png((12, 10), (shade, 2, 3, 255)))}, data={'part': 'body'}).json()['texture']

        def save(revision, texture):
            document = copy.deepcopy(project['document'])
            document['character']['parts'][0]['texture'] = texture
            return self.client.put(url, json={'revision': revision, 'document': document}).status_code

        first, second = upload(1), upload(2)
        self.assertEqual(save(1, first), 200)
        old = time.time() - 8 * 24 * 3600
        os.utime(self.folder(project_id) / first, (old, old))
        self.assertEqual((save(2, second), save(3, first)), (200, 200))
        # 同样的图再传一次，也重新计时
        os.utime(self.folder(project_id) / second, (old, old))
        self.assertEqual(upload(2), second)
        self.assertEqual((save(4, first), (self.folder(project_id) / second).is_file()), (200, True))

    def test_duplicate_and_delete_handle_files(self):
        project = self.imported()
        url = f"/api/live2d/projects/{project['project_id']}"
        thumbnail = self.client.post(f'{url}/thumbnail', files={'file': ('t.png', png((64, 64)))}).json()['thumbnail']
        self.assertEqual(self.client.get(url).json()['updated_at'], project['updated_at'])
        copied = self.client.post(f'{url}/duplicate').json()
        self.assertEqual(copied['name'], '小测试 副本')
        self.assertTrue(copied['thumbnail'].endswith(thumbnail.rsplit('/', 1)[-1]))
        self.assertEqual(self.client.delete(url).json(), {'success': True})
        self.assertFalse(self.folder(project['project_id']).exists())
        kept = self.client.get(f"/api/live2d/projects/{copied['project_id']}").json()
        self.assertTrue((self.folder(copied['project_id']) / kept['document']['character']['parts'][0]['texture']).is_file())

    def test_chat_cleanup_never_touches_project_files(self):
        project = self.imported()
        texture = project['base_url'] + project['document']['character']['parts'][0]['texture']
        with self.sessions() as db:
            delete_unreferenced_media(db, [texture])
        self.assertTrue((self.storage.upload_dir / texture.removeprefix('/uploads/')).is_file())

    def test_origin_disappears_with_its_round(self):
        project = self.imported()
        add_round(self.sessions, 'session-a', 1, 'msg-a', ['/uploads/generated/1/a.png'], create_session=True)
        with self.sessions() as db:
            row = db.query(Live2DProject).filter(Live2DProject.project_id == project['project_id']).one()
            row.source_session_id, row.source_message_id = 'session-a', 'msg-a-reply'
            db.commit()
        url = f"/api/live2d/projects/{project['project_id']}"
        self.assertEqual(self.client.get(url).json()['origin'], {'session_id': 'session-a', 'message_id': 'msg-a-reply'})
        with self.sessions() as db:
            row = db.query(Live2DProject).filter(Live2DProject.project_id == project['project_id']).one()
            row.source_message_id = 'msg-gone'
            db.commit()
        self.assertIsNone(self.client.get(url).json()['origin'])


if __name__ == '__main__':
    unittest.main()
