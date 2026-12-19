"""制作服务的测试：不联网、不画图、不调用 AI。

/opt/live2d-worker/venv/bin/python -B -m unittest discover -s tools/live2d_worker/tests
"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import numpy as np
import requests
from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import action  # noqa: E402
import agents  # noqa: E402
import build  # noqa: E402
import critic  # noqa: E402
import images  # noqa: E402
import nano  # noqa: E402
import redraw  # noqa: E402
import seethrough  # noqa: E402
import settings  # noqa: E402
import split  # noqa: E402
import worker  # noqa: E402
from backend import Backend, NotMine  # noqa: E402
from task import Task  # noqa: E402

INK, RED, BLUE, SKIN = (16, 18, 34), (200, 40, 50), (50, 90, 200), (255, 222, 200)
SIZE = (240, 320)


def canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("RGB", SIZE, (255, 255, 255))
    return image, ImageDraw.Draw(image)


def body(draw) -> None:
    draw.rectangle([70, 150, 170, 280], fill=RED, outline=INK, width=5)
    for y in range(160, 275, 12):  # 有花纹才量得出偏移
        draw.line([(80, y), (160, y + 5)], fill=(120, 10, 20), width=3)


def arms(draw, offset: int = 0) -> None:
    draw.rectangle([30 + offset, 160, 60 + offset, 250], fill=BLUE, outline=INK, width=5)
    draw.rectangle([180 + offset, 160, 210 + offset, 250], fill=BLUE, outline=INK, width=5)


def head(draw, eyes=(255, 255, 255)) -> None:
    draw.ellipse([60, 40, 180, 160], fill=SKIN, outline=INK, width=5)
    for x in (95, 125):
        draw.ellipse([x, 80, x + 20, 112], fill=eyes, outline=INK, width=2)


def picture(*parts) -> Image.Image:
    image, draw = canvas()
    for part in parts:
        part(draw)
    return image


SOURCE = picture(body, arms, head)
PLAN = {
    "name": "小人", "character": ["头：圆脸"], "parts": ["两只手臂分开"], "story": [{"time": "0～2 秒", "text": "站着"}, {"time": "7～8.5 秒", "text": "回到开头"}],
    "images": [
        {"id": "torso", "title": "身体", "draw": "红色的身体", "skip": "头", "split": "none", "labels": ["身体"], "hair": False, "seethrough": ["topwear"], "engine": "seethrough", "z": 5, "use": True},
        {"id": "arms", "title": "手臂", "draw": "两条蓝色手臂", "skip": "身体", "split": "pair", "labels": ["左臂", "右臂"], "hair": False, "seethrough": ["handwear-r", "handwear-l"], "engine": "nanobanana", "z": 6, "use": True},
        {"id": "face", "title": "脸底", "draw": "脸", "skip": "眼珠", "split": "face", "labels": ["脸"], "hair": False, "seethrough": ["face"], "engine": "nanobanana", "z": 7, "use": True},
        {"id": "unused", "title": "不要的", "draw": "x", "skip": "", "split": "none", "labels": ["x"], "hair": False, "seethrough": [], "engine": "nanobanana", "z": 1, "use": False},
    ],
    "hints": [{"id": "no_arms", "title": "去掉手臂", "ask": "只去掉手臂", "use": True}],
    "expressions": [{"id": "closed", "title": "闭眼", "ask": "只改眼睛：闭上", "use": True}],
}
DRAWINGS = {"arms": lambda: picture(arms), "face": lambda: picture(head), "torso": lambda: picture(body), "no_arms": lambda: picture(body, head), "closed": lambda: picture(body, arms, lambda draw: head(draw, SKIN))}


class FakeBackend:
    """把制作服务交来的东西记下来。"""

    def __init__(self, files=None):
        self.files, self.shown, self.released, self.delivered, self.stop, self.gone = dict(files or {}), [], None, None, False, False
        self.texts = []

    def progress(self, job_id, **fields):
        if self.gone:
            raise NotMine("任务不存在")
        self.texts.append(fields.get("text"))
        if fields.get("layers") or fields.get("options"):
            self.shown.append(fields)
        return self.stop

    def upload(self, job_id, path, data):
        name = f"{path[:-4]}-{len(self.files):010x}.png"
        self.files[name] = data
        return name

    def download(self, url):
        return self.files[url.split("/job/")[-1]]

    def release(self, job_id, layers=None, error=None):
        self.released = {"layers": layers, "error": error}

    def deliver(self, job_id, bundle, report):
        self.delivered = {"bundle": bundle, "report": report}
        return "l2d_x"


LIVE_QUOTA, AGY_QUOTA = agents.live_quota, agents.agy_quota  # 平时换掉，测试不能真的去问 Codex 和 Antigravity


class Case(unittest.TestCase):
    def setUp(self):
        self.patch(agents, "live_quota", lambda: None)
        self.patch(agents, "agy_quota", lambda model: None)
        self.patch(agents, "_asked", [0.0, None])
        self.root = Path(tempfile.mkdtemp(prefix="l2d_test_"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.patch(settings, "JOBS", self.root / "jobs")
        settings.JOBS.mkdir()

    def patch(self, target, name, value):
        patcher = patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def task(self, backend=None, **job) -> Task:
        source = self.root / "source.png"
        SOURCE.save(source)
        backend = backend or FakeBackend()
        backend.files["source-1.png"] = source.read_bytes()
        job = {"job_id": "l2j_test", "name": "小人", "source_image": "/uploads/live2d/1/job/source-1.png", "base_url": "/uploads/live2d/1/job/", "plan": json.loads(json.dumps(PLAN)), "options": {"mode": "mixed"}, "layers": None, **job}
        task = Task(backend, job, pulse=backend)
        self.addCleanup(task.close)
        return task


class ImageTests(unittest.TestCase):
    def test_paper_becomes_transparent_and_the_outline_stays_dark(self):
        layer = images.cut_out(picture(body), SIZE)
        self.assertEqual((layer[10, 10, 3], layer[200, 120, 3]), (0, 255))
        rim = (layer[..., 3] > 0) & (layer[..., 3] < 250)
        self.assertLess(layer[rim][:, :3].max() if rim.any() else 0, 120)  # 半透明的边只剩墨色，放到深色底上没有白边
        np.testing.assert_allclose(layer[200, 120, :3], np.array(picture(body))[200, 120], atol=1)

    def test_enclosed_white_is_cloth_unless_the_layer_is_hair(self):
        def ring(size):
            return picture(lambda draw: (draw.ellipse([40, 40, 200, 200], fill=RED, outline=INK, width=5), draw.ellipse([120 - size, 120 - size, 120 + size, 120 + size], fill=(255, 255, 255), outline=INK, width=5)))
        middle = lambda size, **options: images.cut_out(ring(size), SIZE, **options)[120, 120, 3]
        self.assertEqual((middle(20), middle(20, hair=True)), (255, 0))
        self.assertEqual(middle(60, hair=True), 255)  # 大半都是白色，那是白衣服、白毛，不是缝隙

    def test_pairs_split_by_side_only_when_they_are_apart(self):
        left, right = images.split_sides(images.cut_out(picture(arms), SIZE))
        self.assertEqual((left[200, 45, 3], left[200, 195, 3], right[200, 45, 3], right[200, 195, 3]), (255, 0, 0, 255))
        self.assertIsNone(images.split_sides(images.cut_out(picture(body), SIZE)))
        near = picture(lambda draw: (draw.rectangle([60, 100, 114, 200], fill=BLUE, outline=INK, width=5), draw.rectangle([123, 100, 180, 200], fill=BLUE, outline=INK, width=5)))
        left, right = images.split_sides(images.cut_out(near, SIZE))  # 只隔 8 像素
        self.assertEqual((left[150, 90, 3], left[150, 150, 3], right[150, 90, 3], right[150, 150, 3]), (255, 0, 0, 255))

    def test_blank_eyes_are_filled_with_skin(self):
        layer = images.fill_eyes(images.cut_out(picture(head), SIZE))
        for x in (96, 105, 125):  # 描线圈和里面都填上
            self.assertLess(np.abs(layer[96, x, :3].astype(int) - SKIN).max(), 4)
        self.assertLess(layer[100, 61, :3].max(), 60)  # 脸的轮廓不能被填掉

    def test_review_tells_good_layers_from_bad_ones(self):
        reference = np.array(SOURCE)

        def look(**changed):
            parts = {"body": body, "arms": arms, "face": head, **changed}
            layers = [({"name": name, "label": name, "z": z, **({"face": True} if name == "face" else {})}, images.cut_out(picture(part), SIZE)) for z, (name, part) in enumerate(parts.items()) if part]
            layers = [(info, images.fill_eyes(layer) if info.get("face") else layer) for info, layer in layers]
            score, note = images.review(layers, reference)
            self.assertEqual(note.shape, reference.shape)
            return score, {info["name"]: info["check"] for info, _ in layers}

        score, checks = look()
        self.assertTrue(all(check["ok"] for check in checks.values()), checks)
        self.assertLess(score["different"], .02)
        self.assertEqual(score["missing"], 0)
        score, checks = look(arms=None)
        self.assertGreater(score["missing"], .1)
        _, checks = look(arms=lambda draw: arms(draw, -14))
        self.assertIn("轮廓外面", checks["arms"]["why"])
        _, checks = look(body=lambda draw: draw.rectangle([70, 150, 170, 280], fill=(240, 220, 90), outline=INK, width=5))
        self.assertIn("不一样", checks["body"]["why"])

    def test_a_wrong_layer_order_is_corrected(self):
        reference = np.array(SOURCE)
        wide = lambda draw: draw.rectangle([50, 100, 190, 180], fill=(250, 210, 60), outline=INK, width=5)  # 头和身体后面的一块布
        source = np.array(picture(wide, body, arms, head))
        parts = (("cloth", 8, wide), ("body", 5, body), ("arms", 6, arms), ("face", 7, head))
        layers = [({"name": name, "label": name, "z": z, **({"face": True} if name == "face" else {})}, images.cut_out(picture(part), SIZE)) for name, z, part in parts]
        images.review(layers, source)
        self.assertFalse(layers[0][0]["check"]["ok"])
        self.assertEqual(images.settle_order(layers, source), ["cloth"])
        self.assertLess(layers[0][0]["z"], 5)
        self.assertEqual([info["z"] for info, _ in layers[1:]], [5, 6, 7])
        score, _ = images.review(layers, source)
        self.assertTrue(all(info["check"]["ok"] for info, _ in layers))
        self.assertLess(score["different"], .03)
        # 次序没错的不动，哪怕这一层画错了
        good = [(dict(info), layer) for info, layer in layers[1:]]
        good[0] = (good[0][0], images.cut_out(picture(lambda draw: draw.rectangle([70, 150, 170, 280], fill=(240, 220, 90), outline=INK, width=5)), SIZE))
        images.review(good, reference)
        self.assertEqual(images.settle_order(good, reference), [])

    def test_extra_pictures_may_change_one_thing_only(self):
        reference = np.array(SOURCE)
        check = lambda image, limit=.2: images.review_extra(image, reference, limit)[1]
        self.assertTrue(check(DRAWINGS["no_arms"]())["ok"])
        self.assertIn("几乎没有改动", check(SOURCE)["why"])
        self.assertIn("比要求的多", check(DRAWINGS["no_arms"](), .01)["why"])
        moved = Image.new("RGB", SIZE, (255, 255, 255))
        moved.paste(SOURCE, (6, 0))
        self.assertIn("错开", check(moved)["why"])


class SplitTests(Case):
    def setUp(self):
        super().setUp()
        self.patch(nano, "new_session", lambda title: "session-x")
        self.asked = []
        self.drawings = dict(DRAWINGS)

    def draw(self, prompt, references, folder, session, stopped, say):
        self.asked.append((folder.name, prompt))
        self.assertEqual((session, len(references)), ("session-x", 1))
        result = self.drawings[folder.name]
        result = result(len([name for name, _ in self.asked if name == folder.name])) if result.__code__.co_argcount else result()
        if isinstance(result, Exception):
            raise result
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{len(self.asked)}.png"
        result.save(path)
        return path

    def local(self, source, stopped, waiting, seed):
        self.seeds = [*getattr(self, "seeds", []), seed]
        return {"topwear": images.cut_out(picture(body), SIZE)}

    def run_split(self, backend=None, **job):
        task = self.task(backend, **job)
        split.run(task, draw=self.draw, local=self.local)
        return task.backend

    def test_every_picture_lands_in_the_record(self):
        backend = self.run_split()
        result = backend.released["layers"]
        self.assertIsNone(backend.released["error"])
        self.assertEqual([(layer["name"], layer["label"], layer["engine"], layer["check"]["ok"]) for layer in result["layers"]],
                         [("torso", "身体", "seethrough", True), ("arms-1", "左臂", "nanobanana", True), ("arms-2", "右臂", "nanobanana", True), ("face", "脸", "nanobanana", True)])
        self.assertEqual([(extra["id"], extra["kind"], extra["check"]["ok"]) for extra in result["extras"]], [("no_arms", "hint", True), ("closed", "expression", True)])
        self.assertTrue(all(layer["file"] in backend.files for layer in [*result["layers"], *result["extras"]]))
        self.assertIn(result["missing"], backend.files)
        self.assertEqual(result["score"]["missing"], 0)
        self.assertEqual([name for name, _ in self.asked], ["arms", "face", "no_arms", "closed"])
        self.assertIn("只画两条蓝色手臂；不画身体", self.asked[0][1])
        self.assertEqual(backend.shown[0].get("options") or backend.shown[1].get("options"), {"chat_session": "session-x"})

    def test_a_pose_picture_is_drawn_and_old_plans_have_none(self):
        pose = {"id": "wave", "title": "挥手", "ask": "只改画面左边的手臂：举起来", "use": True}
        self.drawings["wave"] = lambda: picture(body, lambda draw: draw.rectangle([30, 60, 60, 150], fill=BLUE, outline=INK, width=5), lambda draw: draw.rectangle([180, 160, 210, 250], fill=BLUE, outline=INK, width=5), head)
        backend = self.run_split(plan={**json.loads(json.dumps(PLAN)), "poses": [pose]})
        info = next(info for info in backend.released["layers"]["extras"] if info["id"] == "wave")
        self.assertEqual((info["kind"], info["check"]["ok"], backend.released["error"]), ("pose", True, None))
        self.assertIn("举起来", next(prompt for name, prompt in self.asked if name == "wave"))
        self.assertEqual([item["id"] for item in split.wanted(PLAN)[1]], ["no_arms", "closed"])

    def test_bad_model_layers_are_redrawn_only_in_mixed_mode(self):
        self.local = lambda source, stopped, waiting, seed: {"topwear": images.cut_out(picture(lambda draw: draw.rectangle([70, 150, 170, 280], fill=BLUE)), SIZE)}
        backend = self.run_split()
        self.assertEqual(backend.released["layers"]["layers"][0]["engine"], "nanobanana")
        self.assertIn("上一次改了原图的设计", dict(self.asked)["torso"])
        self.asked.clear()
        backend = self.run_split(options={"mode": "seethrough"})
        layers = {layer["item"]: layer for layer in backend.released["layers"]["layers"]}
        self.assertEqual((layers["torso"]["engine"], layers["torso"]["check"]["ok"]), ("seethrough", False))
        self.assertIn("本地模型没有拆出这一件", layers["arms"]["check"]["why"])
        self.assertEqual([name for name, _ in self.asked], ["no_arms", "closed"])  # 图层都不找 Nano Banana，补画图还是要画
        self.asked.clear()
        self.run_split(options={"mode": "nanobanana"})
        self.assertEqual([name for name, _ in self.asked], ["torso", "arms", "face", "no_arms", "closed"])

    def test_a_retry_is_kept_only_when_it_is_better(self):
        worse = lambda times: picture(lambda draw: arms(draw, -14 if times == 1 else -22))
        self.drawings["arms"] = worse
        backend = self.run_split()
        arm = next(layer for layer in backend.released["layers"]["layers"] if layer["name"] == "arms-1")
        self.assertEqual(len([name for name, _ in self.asked if name == "arms"]), 2)
        first = Image.open(io.BytesIO(backend.files[arm["file"]]))
        self.assertEqual(first.getbbox()[0], images_left(worse(1)))

    def test_one_failed_picture_does_not_stop_the_rest(self):
        self.drawings["arms"] = lambda: nano.NanoError("内容没有通过")
        backend = self.run_split()
        arm = next(layer for layer in backend.released["layers"]["layers"] if layer["item"] == "arms")
        self.assertEqual((arm["file"], arm["check"]), (None, {"ok": False, "why": "没有画出来：内容没有通过"}))
        self.assertEqual(len(backend.released["layers"]["extras"]), 2)
        self.drawings["face"] = self.drawings["arms"]
        self.asked.clear()
        backend = self.run_split()
        self.assertIn("连着两张", backend.released["error"])
        self.assertEqual([name for name, _ in self.asked], ["arms", "face"])

    def test_work_continues_where_it_stopped(self):
        self.drawings["face"] = lambda: nano.NanoUnavailable("额度用完了")
        backend = self.run_split()
        self.assertEqual(backend.released["error"], "额度用完了")
        self.assertEqual({layer["item"] for layer in backend.released["layers"]["layers"]}, {"torso", "arms"})
        self.drawings["face"] = DRAWINGS["face"]
        self.asked.clear()
        again = self.run_split(backend, layers=backend.released["layers"])
        self.assertEqual([name for name, _ in self.asked], ["face", "no_arms", "closed"])
        self.assertEqual(len(again.released["layers"]["layers"]), 4)

    def test_chosen_pictures_are_redrawn_with_the_note(self):
        backend = self.run_split()
        self.asked.clear()
        before = {layer["name"]: layer["file"] for layer in backend.released["layers"]["layers"]}
        again = self.run_split(backend, layers=backend.released["layers"], options={"mode": "mixed", "only": ["arms", "torso"], "notes": {"arms": "袖口宽一点"}})
        after = {layer["name"]: layer["file"] for layer in again.released["layers"]["layers"]}
        self.assertEqual([name for name, _ in self.asked], ["arms"])
        self.assertIn("特别注意：袖口宽一点。", self.asked[0][1])
        self.assertEqual((before["face"], before["arms-1"] != after["arms-1"], self.seeds), (after["face"], True, [42, 43]))

    def test_a_deleted_chat_session_is_replaced_once(self):
        made = []
        self.patch(nano, "new_session", lambda title: made.append(title) or "session-x")
        gone, real = [], self.draw

        def draw(prompt, references, folder, session, *rest):
            if session == "session-old":
                gone.append(folder.name)
                raise nano.SessionGone("会话不存在")
            return real(prompt, references, folder, session, *rest)

        self.draw = draw
        backend = self.run_split(options={"mode": "mixed", "chat_session": "session-old"})
        self.assertEqual((backend.released["error"], gone, len(made), len(backend.released["layers"]["extras"])), (None, ["arms"], 1, 2))
        self.assertIn({"chat_session": "session-x"}, [shown.get("options") for shown in backend.shown])

    def test_a_redraw_uses_the_method_picked_for_it(self):
        backend = self.run_split()
        self.asked.clear()
        plan = json.loads(json.dumps(PLAN))
        plan["images"][0]["engine"] = "nanobanana"
        again = self.run_split(backend, plan=plan, layers=backend.released["layers"], options={"mode": "seethrough", "only": ["torso"]})
        self.assertEqual([name for name, _ in self.asked], ["torso"])
        self.assertEqual(next(layer["engine"] for layer in again.released["layers"]["layers"] if layer["item"] == "torso"), "nanobanana")

    def test_a_failed_redraw_is_reported(self):
        backend = self.run_split()
        self.drawings["arms"] = lambda: nano.NanoError("内容没有通过")
        again = self.run_split(backend, layers=backend.released["layers"], options={"mode": "mixed", "only": ["arms"]})
        self.assertIn("“手臂”没有重画出来，还是原来那张：内容没有通过", again.released["error"])
        self.assertTrue(all(layer["file"] for layer in again.released["layers"]["layers"]))

    def test_a_redrawn_layer_keeps_its_corrected_place(self):
        cloth = lambda draw: draw.rectangle([50, 100, 190, 290], fill=(250, 210, 60), outline=INK, width=5)  # 披在身后的一大块布
        self.patch(sys.modules[__name__], "SOURCE", picture(cloth, body, arms, head))
        plan = json.loads(json.dumps(PLAN))
        plan["images"].append({**plan["images"][0], "id": "cloth", "title": "披风", "labels": ["披风"], "seethrough": [], "engine": "nanobanana", "z": 9})  # 写到了最前面
        self.drawings.update(cloth=lambda: picture(cloth), no_arms=lambda: picture(cloth, body, head), closed=lambda: picture(cloth, body, arms, lambda draw: head(draw, SKIN)))
        find = lambda backend: next(layer for layer in backend.released["layers"]["layers"] if layer["item"] == "cloth")
        first = self.run_split(plan=plan)
        self.assertEqual((find(first)["z"] < 5, find(first)["note"], find(first)["check"]["ok"]), (True, images.ORDER_NOTE, True))
        self.assertEqual([name for name, _ in self.asked].count("cloth"), 1)  # 次序错了不用重画
        place = find(first)["z"]
        again = self.run_split(first, plan=plan, layers=first.released["layers"], options={"mode": "mixed", "only": ["cloth"]})
        self.assertEqual((find(again)["z"], find(again)["note"], find(again)["check"]["ok"]), (place, images.ORDER_NOTE, True))

    def test_stopping_keeps_what_is_done(self):
        backend = FakeBackend()

        def stop_now(prompt, references, folder, session, stopped, say):
            if folder.name == "face":
                backend.stop = True
                task.say("停")
                deadline = time.monotonic() + 15
                while not stopped() and time.monotonic() < deadline:
                    time.sleep(.05)
                raise nano.NanoError("已停止")
            return self.draw(prompt, references, folder, session, stopped, say)

        task = self.task(backend)
        split.run(task, draw=stop_now, local=self.local)
        self.assertIn("已停止", backend.released["error"])
        layers = backend.released["layers"]
        self.assertEqual({layer["item"] for layer in layers["layers"]}, {"torso", "arms"})
        self.assertEqual((layers["score"], layers["missing"], all(layer["check"]["ok"] for layer in layers["layers"])), (None, None, True))  # 脸还没画，先不下结论


def images_left(image: Image.Image) -> int:
    left, _ = images.split_sides(images.cut_out(image, SIZE))
    return Image.fromarray(left).getbbox()[0]


class RedrawTests(Case):
    def test_visible_pixels_stay_and_the_hidden_part_is_filled(self):
        reference = np.array(SOURCE)
        whole = images.cut_out(picture(body), SIZE)
        current = whole.copy()
        current[:165] = 0  # 头挡住的那一截没有补
        darker = np.array(picture(body)).astype(int)
        drawn = images.cut_out(Image.fromarray(np.clip(darker - 8, 0, 255).astype(np.uint8)), SIZE)
        result = redraw.keep_visible(drawn, current, reference)
        np.testing.assert_array_equal(result[200:260, 90:150], current[200:260, 90:150])
        self.assertEqual(result[156, 120, 3], 255)
        self.assertLess(np.abs(result[156, 120, :3].astype(int) - whole[156, 120, :3]).max(), 4)  # 色差校正过
        spill = drawn.copy()
        spill[200:220, 2:20] = (10, 10, 10, 255)
        self.assertEqual(redraw.keep_visible(spill, current, reference)[210, 10, 3], 0)

    def test_the_candidate_is_aligned_to_the_picture(self):
        backend = FakeBackend()
        texture = images.cut_out(picture(body), SIZE)[145:286, 65:176]
        data = io.BytesIO()
        Image.fromarray(texture).save(data, format="PNG")
        backend.files["textures/body.png"] = data.getvalue()
        backend.project = lambda project_id: {"base_url": "/uploads/live2d/1/job/", "document": {"character": {"parts": [{"id": "body", "texture": "textures/body.png", "rect": [65, 145, 111, 141]}]}}}
        self.patch(nano, "new_session", lambda title: "session-x")
        asked = []

        def draw(prompt, references, folder, session, stopped, say):
            asked.append((prompt, [path.name for path in references]))
            folder.mkdir(parents=True)
            picture(body, lambda draw: draw.ellipse([5, 5, 25, 25], fill=BLUE)).save(folder / "x.png")  # 角上多画了一团
            return folder / "x.png"

        task = self.task(backend, kind="redraw", project_id="l2d_x", options={"part": "body", "label": "身体", "group": "上身", "note": "下摆长一点", "mode": "hidden"})
        redraw.run(task, draw=draw)
        layer = backend.released["layers"]["layers"][0]
        result = np.array(Image.open(io.BytesIO(backend.files[layer["file"]])))
        self.assertEqual((layer["check"]["ok"], result.shape, result[15, 15, 3], result[200, 120, 3]), (True, (320, 240, 4), 0, 255))
        self.assertIn("「身体」（属于上身）", asked[0][0])
        self.assertIn("下摆长一点", asked[0][0])
        self.assertEqual(asked[0][1], ["source-1.png", "part_on_white.png"])
        self.assertIn({"chat_session": "session-x"}, [shown.get("options") for shown in backend.shown])


class CodexCase(Case):
    """换成假的 Codex 命令行。"""
    LIMITS = {"primary": {"used_percent": 40.0, "resets_at": 4102444800}, "secondary": {"used_percent": 10.0, "resets_at": 4102444800}, "credits": {"balance": "900.5"}}

    def setUp(self):
        super().setUp()
        for name, value in (("CODEX_HOME", self.root / "codex"), ("CODEX", self.root / "codex.js"), ("PYTHON", self.root / "venv")):
            self.patch(settings, name, value)
        (settings.CODEX_HOME / "sessions/2026/01/01").mkdir(parents=True)
        self.patch(agents, "scoped", lambda command, name: list(map(str, command)))
        self.swept = []
        self.patch(agents, "sweep_scope", self.swept.append)
        self.calls = self.root / "calls.jsonl"

    def fake_codex(self, script: str) -> None:
        settings.CODEX.write_text(f"""
const fs = require('fs')
const args = process.argv.slice(2), prompt = fs.readFileSync(0, 'utf8')
fs.appendFileSync({json.dumps(str(self.calls))}, JSON.stringify({{ args, prompt, env: Object.keys(process.env) }}) + '\\n')
const say = (event) => console.log(JSON.stringify(event))
const limits = (used, balance, week = 1) => fs.appendFileSync({json.dumps(str(settings.CODEX_HOME))} + '/sessions/2026/01/01/rollout-T1.jsonl',
  JSON.stringify({{ payload: {{ rate_limits: {{ primary: {{ used_percent: used, resets_at: 4102444800 }}, secondary: {{ used_percent: week, resets_at: 4102444800 }}, credits: {{ balance: String(balance) }} }} }} }}) + '\\n')
const wait = (ms) => new Promise((done) => setTimeout(done, ms))
;(async () => {{ {script} }})()
""", encoding="utf-8")

    def fake_agy(self, script: str) -> None:
        """事件的样子照着 agy 1.5.30 的实际输出写，断线那种是真的断了网录下来的。"""
        program = self.root / "agy.js"
        program.write_text(f"""
const fs = require('fs'), calls = {json.dumps(str(self.calls))}
fs.appendFileSync(calls, JSON.stringify({{ args: process.argv.slice(2) }}) + '\\n')
const turn = fs.readFileSync(calls, 'utf8').trim().split('\\n').length
const say = (event) => console.log(JSON.stringify(event))
const step = (step_type, state, step_index) => say({{ event: 'step_update', step_update: {{ conversation_id: 'C1', step_index, state, step_type, duration_seconds: 0 }} }})
const speak = (step_index, text_delta) => say({{ event: 'step_update', step_update: {{ conversation_id: 'C1', step_index, state: 'ACTIVE', step_type: 'agent_response', text_delta }} }})
const end = (status, rest) => say({{ event: 'result', result: {{ conversation_id: 'C1', status, response: '', num_turns: 1, ...rest }} }})
const wait = (ms) => new Promise((done) => setTimeout(done, ms))
say({{ event: 'init', conversation_id: 'C1', init: {{}} }})
;(async () => {{ {script} }})()
""", encoding="utf-8")
        self.patch(agents, "scoped", lambda command, name: ["node", str(program), *map(str, command[command.index("/home/agent/agy") + 1:])])
        self.patch(agents, "LINE_SECONDS", .2)
        self.patch(agents, "RETRY_SECONDS", 0)

    def session(self, backend=None, **options):
        task = self.task(backend, options={"mode": "mixed", **options})
        workdir = task.folder / "build"
        (workdir / "work").mkdir(parents=True)
        return agents.Session(task, workdir, agents.Run(task.folder / "run.json"), lambda minutes, steps: ("做着", 1.0))

    def sent(self):
        return [json.loads(line) for line in self.calls.read_text(encoding="utf-8").splitlines()]


class AgentTests(CodexCase):
    def test_quota_is_read_and_expires(self):
        quota = agents.Quota()
        self.assertFalse(quota.read('{"payload": {}}'))
        self.assertTrue(quota.read(json.dumps({"payload": {"rate_limits": self.LIMITS}})))
        self.assertEqual((quota.now().used, quota.balance), (40.0, 900.5))
        quota.resets_at = time.time() - 1
        self.assertEqual((quota.now().used, quota.now().week), (0.0, 10.0))
        (settings.CODEX_HOME / "sessions/2026/01/01/a.jsonl").write_text("{}\n" + json.dumps({"payload": {"rate_limits": self.LIMITS}}) + "\n", encoding="utf-8")
        self.assertEqual(agents.last_quota().summary()["used"], 40)

    def test_tail_waits_for_whole_lines(self):
        path = self.root / "log"
        tail = agents.Tail(path)
        self.assertEqual(tail.lines(), [])
        path.write_bytes("一\n二".encode("utf-8"))
        self.assertEqual(tail.lines(), ["一"])
        with open(path, "ab") as file:
            file.write("号\n".encode("utf-8"))
        self.assertEqual(tail.lines(), ["二号"])

    def test_a_finished_run_leaves_its_reply_and_notes(self):
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); limits(40, 900); say({type:'item.completed',item:{type:'agent_message',text:'先做头'}}); fs.writeFileSync('work/progress.txt','头剪好了\\n'); say({type:'item.completed',item:{type:'agent_message',text:'做完了'}})")
        session = self.session()
        with patch.dict(os.environ, {"AIDRAW_TOKEN": "secret"}):
            agents.run_codex(session, "任务书", [Path("a.png")], 0)
        self.assertEqual((session.run.thread, session.run.reply, session.run.notes), ("T1", "做完了", ["0 分　头剪好了"]))
        self.assertRegex(self.swept[0], r"^live2d-agent-[0-9a-f]{12}$")
        call = self.sent()[0]
        self.assertEqual((call["args"][0], call["prompt"], "a.png" in call["args"]), ("exec", "任务书", True))
        self.assertNotIn("AIDRAW_TOKEN", call["env"])

    def test_without_credits_it_waits_for_the_window_and_resumes(self):
        self.fake_codex("if (args[1] !== 'resume') { say({type:'thread.started',thread_id:'T1'}); limits(95, 900); await wait(20000) } else { say({type:'item.completed',item:{type:'agent_message',text:'接着做完了'}}) }")
        waited = []

        def wait(task, quota, spent=0):
            waited.append(quota.used)
            quota.used, quota.resets_at = 0.0, 0.0

        session = self.session()
        with patch.object(agents, "wait_for_quota", wait):
            agents.run_codex(session, "任务书", [Path("a.png")], 0)
        calls = self.sent()
        self.assertEqual((waited, len(calls), calls[1]["args"][:3], "-i" in calls[1]["args"]), ([95.0], 2, ["exec", "resume", "T1"], False))
        self.assertEqual(session.run.reply, "接着做完了")

    def test_credits_are_spent_only_up_to_the_allowance(self):
        self.fake_codex("if (args[1] !== 'resume') { say({type:'thread.started',thread_id:'T1'}); limits(100, 900); await wait(2500); limits(100, 860); await wait(2500); limits(100, 780); await wait(20000) }")
        waited = []

        def wait(task, quota, spent=0):
            waited.append(session.run.credits)
            quota.used, quota.resets_at = 0.0, 0.0

        session = self.session()
        with patch.object(agents, "wait_for_quota", wait):
            agents.run_codex(session, "任务书", [], 100)
        self.assertEqual(waited, [120.0])

    def test_a_balance_drop_outside_the_run_is_not_counted(self):
        # 2026-12-17 实际遇到的：额度用完后花了一些余额，接着账户里额度清零重算，余额同时变成 0
        self.fake_codex("if (args[1] !== 'resume') { say({type:'thread.started',thread_id:'T1'}); limits(100, 900); await wait(2500); limits(100, 860); await wait(2500); limits(1, 0, 0); await wait(2500); limits(2, 0, 0) }")
        session = self.session()
        agents.run_codex(session, "任务书", [], 3000)
        self.assertEqual(session.run.credits, 40.0)

    def test_the_live_quota_is_read_without_running_a_model(self):
        (settings.CODEX_HOME / "auth.json").write_text("{}", encoding="utf-8")
        # 回答的样子是 2026-12-14 用 Codex 0.177.3 真查到的
        settings.CODEX.write_text("""
if (process.argv[2] !== 'app-server') process.exit(1)
const send = (message) => console.log(JSON.stringify(message)); let rest = ''
process.stdin.on('data', (data) => {
  rest += data; const lines = rest.split('\\n'); rest = lines.pop()
  for (const message of lines.map((line) => JSON.parse(line))) {
    if (message.id === 1) send({ id: 1, result: { userAgent: 'codex' } })
    if (message.id === 2) { send({ method: 'account/updated', params: {} }); send({ id: 2, result: { ordinaryUsageAllowed: true, rateLimits: { limitId: 'codex', primary: { usedPercent: 3, windowDurationMins: 300, resetsAt: 4102444800 }, secondary: { usedPercent: 12, windowDurationMins: 10080, resetsAt: 4102444900 }, credits: { hasCredits: true, unlimited: false, balance: '28607.6501215000' }, planType: 'plus' } } }) }
  }
})""", encoding="utf-8")
        quota = LIVE_QUOTA()
        self.assertEqual((quota.used, quota.resets_at, quota.week, quota.week_resets_at, round(quota.balance, 2)), (3, 4102444800, 12, 4102444900, 28607.65))
        self.assertEqual(quota.summary()["week"], 12)
        self.patch(agents, "LIVE_SECONDS", 1)
        for broken in ("setTimeout(() => {}, 60000)", "console.log(JSON.stringify({ id: 2, error: { message: 'not logged in' } })); setTimeout(() => {}, 60000)", "process.exit(1)", "console.log('{坏的')"):
            settings.CODEX.write_text(broken, encoding="utf-8")
            self.assertIsNone(LIVE_QUOTA(), broken)

    def old_record(self):
        """重置之前记下的：每周额度已经用完。"""
        path = settings.CODEX_HOME / "sessions/2026/01/01/old.jsonl"
        path.write_text(json.dumps({"payload": {"rate_limits": {"primary": {"used_percent": 0, "resets_at": 4102444800}, "secondary": {"used_percent": 100, "resets_at": 4102444800}, "credits": {"balance": "900"}}}}) + "\n", encoding="utf-8")
        os.utime(path, (1000, 1000))

    def test_a_quota_reset_by_the_user_is_noticed_and_the_usage_is_added_up(self):
        self.old_record()
        self.patch(agents, "live_quota", lambda: agents.Quota(week_resets_at=4102444800, balance=900, at=time.time()))
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); limits(5, 900, 1); await wait(1300); limits(20, 900, 4); await wait(1300); limits(2, 900, 6); await wait(1300)")
        session = self.session()
        with patch.object(agents, "wait_for_quota", lambda *_: self.fail("额度已经重置，不该再等")):
            agents.run_codex(session, "任务书", [], 0)
        self.assertEqual((session.run.window, session.run.week, session.run.credits), (20, 6, 0))  # 5 小时额度中途恢复过，只累计涨的

    def test_a_reading_without_percentages_is_not_taken_as_zero(self):
        quota = agents.Quota()
        self.assertTrue(quota.read(json.dumps({"payload": {"rate_limits": {"primary": {"used_percent": 57, "resets_at": 4102444800}, "secondary": {"used_percent": 19, "resets_at": 4102444800}, "credits": {"balance": "0"}}}})))
        self.assertTrue(quota.read(json.dumps({"payload": {"rate_limits": {"primary": None, "secondary": {}, "credits": {"balance": "0"}}}})))  # 等额度时的空读数
        self.assertEqual((quota.used, quota.week, quota.balance), (57, 19, 0))
        # 一轮里夹着这样一行，后面的读数只累计真正涨的部分（2026-12-18 胜利那次记成了 30 点，实际 11 点）
        self.old_record()
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); limits(10, 0, 12); await wait(1300); fs.appendFileSync(%s + '/sessions/2026/01/01/rollout-T1.jsonl', JSON.stringify({ payload: { rate_limits: { primary: null, secondary: null, credits: { balance: '0' } } } }) + '\\n'); await wait(1300); limits(20, 0, 19); await wait(1300)" % json.dumps(str(settings.CODEX_HOME)))
        session = self.session()
        with patch.object(agents, "wait_for_quota", lambda *_: None):
            agents.run_codex(session, "任务书", [], 0)
        self.assertEqual((session.run.window, session.run.week), (10, 7))

    def test_waiting_ends_as_soon_as_the_quota_is_back(self):
        self.patch(agents, "live_quota", lambda: agents.Quota(week=3, at=1))
        for quota in (agents.Quota(used=100, resets_at=4102444800), agents.Quota(week=100, week_resets_at=4102444800)):
            agents.wait_for_quota(self.task(), quota)
            self.assertEqual((quota.used, quota.week), (0, 3))

    def test_the_page_sees_a_reset_without_asking_all_the_time(self):
        self.old_record()
        asked = []
        self.patch(agents, "live_quota", lambda: asked.append(1) or agents.Quota(week=2, at=time.time()))
        self.assertEqual([agents.quota_now().week for _ in range(3)], [2, 2, 2])
        self.assertEqual(len(asked), 1)
        self.patch(agents, "_asked", [0.0, None])
        self.patch(agents, "live_quota", lambda: None)  # 问不到就用记录里的
        self.assertEqual(agents.quota_now().week, 100)

    def test_waiting_for_the_network_is_not_work(self):
        now = [1000.0]
        with patch.object(agents.time, "monotonic", lambda: now[0]):
            run = agents.Run(self.root / "run.json", minutes=10, stalled=2)
            clock = agents.Clock(run)

            def after(seconds, **state):
                now[0] += seconds
                vars(clock).update(state)
                clock.tick()
                return round(run.minutes * 60), round(run.stalled * 60)

            self.assertEqual(after(140), (740, 120))  # 写一大段代码，正常
            self.assertEqual(after(60), (630, 290))  # 超过两分半没有动静：只留平常等回答的 30 秒
            clock.heard()
            self.assertEqual(after(600, busy=True), (1230, 290))  # 有命令在跑，多久都算制作
            clock.heard()
            self.assertEqual(after(50, busy=False, offline=True), (1260, 310))  # 报了断线就马上停表
            clock.heard()
            self.assertEqual((after(20), clock.offline), ((1280, 310), False))

    def test_the_agent_and_the_user_are_told_about_a_broken_line(self):
        self.patch(agents, "ANSWER_SECONDS", 0)
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); say({type:'error',message:'Reconnecting... waiting for network'}); await wait(14000); say({type:'item.completed',item:{type:'agent_message',text:'接上了'}}); await wait(1500)")
        session, said = self.session(), []
        session.run.minutes = 29.9
        with patch.object(session.task, "say", lambda text=None, **_: said.append(text)), patch.object(agents, "put", wraps=agents.put) as put:
            agents.run_codex(session, "任务书", [], 0)
        self.assertTrue(any("线路断了" in text for text in said))
        self.assertNotIn("线路断了", said[-1])
        self.assertTrue(10 < session.run.stalled * 60 < 17 and session.run.minutes < 30.1, vars(session.run))
        self.assertEqual((session.workdir / "work/clock.txt").read_text(encoding="utf-8"), "已经做了 30 分钟\n")
        self.assertEqual(put.call_count, 1)  # 没有变化就不重写

    def test_notes_for_the_agent_never_follow_its_links(self):
        outside, work = self.root / "outside", self.root / "work"
        for folder in (outside, work):
            folder.mkdir()
        (outside / "secret").write_text("原样", encoding="utf-8")
        (work / "clock.txt").symlink_to(outside / "secret")
        agents.put(work, "clock.txt", "时间")
        self.assertEqual(((work / "clock.txt").read_text(encoding="utf-8"), (work / "clock.txt").is_symlink(), (outside / "secret").read_text(encoding="utf-8")), ("时间", False, "原样"))
        (self.root / "link").symlink_to(outside)
        agents.put(self.root / "link", "clock.txt", "时间")
        agents.put(self.root / "missing", "clock.txt", "时间")
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["secret"])
        self.assertEqual([path.name for path in work.iterdir()], ["clock.txt"])

    BROKEN = "step('error_message', 'DONE', 7); end('ERROR', { error: 'There was a network issue connecting to the server, please try again.', finished_reason: 'error' }); process.exit(1)"

    def test_agy_goes_on_in_the_same_conversation_when_the_line_is_back(self):
        self.fake_agy("step('tool', 'ACTIVE', 2); await wait(1200); step('tool', 'DONE', 2); if (turn === 1) { " + self.BROKEN + " } speak(8, '第 1 轮修好了。'); speak(10, '都做'); speak(10, '完了\\n'); end('SUCCESS', { response: '第 1 轮修好了。都做完了' })")
        line, session, said = [False] * 6 + [True], self.session(), []
        with patch.object(agents, "reachable", lambda host: line.pop(0)), patch.object(session.task, "say", lambda text=None, **_: said.append(text)):
            agents.run_agy(session, "任务书")
        first, second = (call["args"] for call in self.sent())
        self.assertEqual((first[-2:], "--resume" in first), (["--print", "任务书"], False))
        self.assertEqual(second[second.index("--resume") + 1], "C1")
        self.assertIn("接着做完", second[-1])
        self.assertEqual((session.run.reply, session.steps, line), ("都做完了", 2, []))  # 只留最后的总结
        self.assertIn(agents.OFFLINE, said)
        self.assertNotEqual(said[-1], agents.OFFLINE)
        self.assertTrue(session.run.stalled * 60 >= 1, session.run.stalled)  # 干等的另外记
        self.assertTrue(session.run.minutes * 60 < 8, session.run.minutes)

    def test_the_agy_quota_is_read_for_the_right_family(self):
        # 回答的样子是 2026-12-15 用 agy 1.5.30 真查到的；没用过的窗口没有恢复时间
        buckets = lambda family, week, window: [{"id": f"{family}-weekly", "window": "weekly", **week}, {"id": f"{family}-5h", "window": "5h", **window}]
        answer = {"status": "SUCCESS", "command": {"name": "usage", "data": {"groups": [
            {"name": "Gemini Models", "buckets": buckets("gemini", {"remaining_fraction": 0.4186280369758606, "reset_time": "2026-12-15T05:58:19Z"}, {"remaining_fraction": 0.8683153390884399, "reset_time": "2026-12-14T18:36:55Z"})},
            {"name": "Claude and GPT models", "buckets": buckets("3p", {"remaining_fraction": 1}, {"reset_time": "2099-12-14T18:36:55Z"})},
        ]}}}
        program = self.root / "agy"
        program.write_text(f"#!/bin/sh\n[ \"$1 $2\" = 'usage --json' ] && cat <<'END'\n{json.dumps(answer)}\nEND\n", encoding="utf-8")
        program.chmod(0o755)
        self.patch(settings, "AGY", program)
        quota = AGY_QUOTA("gemini-4-neon-xhigh")
        self.assertEqual((round(quota.used), round(quota.week), quota.resets_at, quota.week_resets_at), (13, 58, 1797273415, 1797314299))
        quota = AGY_QUOTA("claude-opus-5-5-high")
        self.assertEqual((quota.used, quota.week, quota.week_resets_at, quota.used_up(*agents.AGY_EMPTY)), (100, 0, 0, True))
        for broken in ("echo 没登录", "echo '{}'", "exit 1"):
            program.write_text(f"#!/bin/sh\n{broken}\n", encoding="utf-8")
            self.assertIsNone(AGY_QUOTA("claude-opus-5-5-high"), broken)

    def test_agy_waits_for_its_quota_and_goes_on_with_the_chosen_model(self):
        self.fake_agy("step('tool', 'ACTIVE', 2); await wait(1200); step('tool', 'DONE', 2); if (turn === 1) { end('ERROR', { error: 'Individual quota reached.' }); process.exit(1) } speak(8, '做完了'); end('SUCCESS', {})")
        answers = [agents.Quota(used=40, week=5), agents.Quota(used=100, resets_at=4102444800, week=12), agents.Quota(used=0, week=12), agents.Quota(used=3, week=13)]
        self.patch(agents, "agy_quota", lambda model: self.assertEqual(model, "claude-opus-5-5-high") or answers.pop(0))
        session = self.session(agent="agy", model="opus")
        agents.run_agy(session, "任务书")
        calls = [json.loads(line)["args"] for line in self.calls.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([call[call.index("--model") + 1] for call in calls], ["claude-opus-5-5-high"] * 2)
        self.assertEqual(calls[1][calls[1].index("--resume") + 1], "C1")
        self.assertIn("额度恢复了", calls[1][-1])
        self.assertEqual((session.run.reply, session.run.window, session.run.week), ("做完了", 63, 8))  # 40→100，恢复后 0→3；每周 5→12→13

    def test_agy_says_when_the_weekly_quota_is_gone(self):
        self.fake_agy("end('ERROR', { error: 'Individual quota reached.' }); process.exit(1)")
        self.patch(agents, "agy_quota", lambda model: agents.Quota(used=20, week=100, week_resets_at=4102444800))
        with self.assertRaisesRegex(agents.AgentError, "这一周的 Antigravity 额度用完了"):
            agents.run_agy(self.session(agent="agy", model="opus"), "任务书")
        self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), 1)

    def test_agy_gives_up_after_a_few_tries_and_says_why(self):
        self.fake_agy("end('ERROR', { error: '服务太忙' }); process.exit(1)")
        self.patch(agents, "AGY_RESUMES", 2)
        with patch.object(agents, "reachable", lambda host: True), self.assertRaisesRegex(agents.AgentError, "agy 中断了：服务太忙"):
            agents.run_agy(self.session(), "任务书")
        self.assertEqual(len(self.sent()), 3)

    def test_agy_is_stopped_at_the_time_limit_and_by_the_user(self):
        self.fake_agy("step('tool', 'ACTIVE', 2); await wait(60000)")
        self.patch(settings, "AGY_MINUTES", .03)
        with self.assertRaisesRegex(agents.AgentError, "还没有做完"):
            agents.run_agy(self.session(), "任务书")
        self.fake_agy(self.BROKEN)
        backend = FakeBackend()
        task = self.task(backend, job_id="l2j_stop")
        (task.folder / "build/work").mkdir(parents=True)
        session = agents.Session(task, task.folder / "build", agents.Run(task.folder / "run.json"), lambda minutes, steps: ("做着", 1.0))
        with patch.object(agents, "reachable", lambda host: setattr(backend, "stop", True)), self.assertRaises(split.Stopped):  # 断线干等时也要能停
            agents.run_agy(session, "任务书")

    def test_the_chosen_effort_is_passed_on(self):
        self.fake_codex("say({type:'thread.started',thread_id:'T1'})")
        for number, (chosen, used) in enumerate((("xhigh", "xhigh"), (None, "max"), ('max" -c x="', "max"))):
            task = self.task(None, job_id=f"l2j_effort{number}", options={"effort": chosen} if chosen else {})
            workdir = task.folder / "build"
            (workdir / "work").mkdir(parents=True)
            agents.run_codex(agents.Session(task, workdir, agents.Run(task.folder / "run.json"), lambda minutes, steps: ("做着", 1.0)), "任务书", [], 0)
            self.assertIn(f'model_reasoning_effort="{used}"', self.sent()[-1]["args"])

    def test_a_reconnect_on_the_way_is_not_a_failure(self):
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); say({type:'error',message:'Reconnecting... 1/5'}); say({type:'item.completed',item:{type:'agent_message',text:'做完了'}}); say({type:'turn.completed'})")
        session = self.session()
        agents.run_codex(session, "任务书", [], 0)
        self.assertEqual(session.run.reply, "做完了")

    def test_the_agent_sees_the_balance_limit_and_the_user_is_told_when_it_is_reached(self):
        week = "fs.appendFileSync(%s + '/sessions/2026/01/01/rollout-T1.jsonl', JSON.stringify({ payload: { rate_limits: { primary: { used_percent: 20, resets_at: 4102444800 }, secondary: { used_percent: 100, resets_at: 4102444800 }, credits: { balance: String(left) } } } }) + '\\n')" % json.dumps(str(settings.CODEX_HOME))
        self.fake_codex("const spend = (left) => " + week + "; say({type:'thread.started',thread_id:'T1'}); spend(900); await wait(2500); spend(845); await wait(2500); spend(790); await wait(20000)")
        session, shown = self.session(), []
        with patch.object(agents, "put", lambda folder, name, text: shown.append(text)), self.assertRaisesRegex(agents.AgentError, "余额花到了上限 100 点，每周的 Codex 额度要到 .* 才恢复"):
            agents.run_codex(session, "任务书", [], 100)
        self.assertNotIn("余额", shown[0])
        self.assertTrue(any("余额花了 50 点，花到 100 点会被中断" in text for text in shown), shown)
        with self.assertRaisesRegex(agents.AgentError, "也可以设一个余额上限"):
            agents.wait_for_quota(session.task, agents.Quota(week=100, week_resets_at=4102444800))

    def test_a_refused_account_waits_even_with_allowance_left(self):
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); limits(60, 0); say({type:'turn.failed',error:{message:\"You've hit your usage limit.\"}}); process.exit(1)")
        waited = []

        def wait(task, quota, spent=0):
            waited.append(quota.used)
            quota.used, quota.resets_at = 0.0, 0.0

        with patch.object(agents, "wait_for_quota", wait), patch.object(agents, "MAX_WAITS", 2), self.assertRaisesRegex(agents.AgentError, "额度"):
            agents.run_codex(self.session(), "任务书", [], 500)
        self.assertEqual(waited, [100.0, 100.0])

    def test_an_outdated_reset_time_does_not_skip_the_wait(self):
        (settings.CODEX_HOME / "sessions/2026/01/01/old.jsonl").write_text(json.dumps({"payload": {"rate_limits": {"primary": {"used_percent": 30, "resets_at": 1000}, "secondary": {"used_percent": 1, "resets_at": 4102444800}}}}) + "\n", encoding="utf-8")
        self.fake_codex("say({type:'thread.started',thread_id:'T2'}); say({type:'turn.failed',error:{message:'usage limit reached'}}); process.exit(1)")
        waited = []
        with patch.object(agents, "wait_for_quota", lambda task, quota, spent=0: waited.append(quota.now().used) or setattr(quota, "used", 0.0)), patch.object(agents, "MAX_WAITS", 3), self.assertRaises(agents.AgentError):
            agents.run_codex(self.session(), "任务书", [], 0)
        self.assertEqual(waited, [100.0, 100.0, 100.0])

    def test_a_crash_is_reported_and_a_stop_ends_the_process(self):
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); say({type:'turn.failed',error:{message:'服务器出错'}}); process.exit(1)")
        with self.assertRaisesRegex(agents.AgentError, "服务器出错"):
            agents.run_codex(self.session(), "任务书", [], 0)
        self.fake_codex("say({type:'thread.started',thread_id:'T1'}); await wait(60000)")
        backend = FakeBackend()
        shutil.rmtree(settings.JOBS)
        session = self.session(backend)
        threading.Timer(2, lambda: (setattr(backend, "stop", True), session.task.say("x"))).start()
        started = time.monotonic()
        with self.assertRaises(split.Stopped):
            agents.run_codex(session, "任务书", [], 0)
        self.assertLess(time.monotonic() - started, 20)

    def test_the_command_line_sees_only_what_it_needs(self):
        agents.prepare_codex()
        text = (settings.CODEX_HOME / "config.toml").read_text(encoding="utf-8")
        self.assertIn('":workspace_roots" = { "." = "write" }', text)
        self.assertNotIn(str(settings.CODEX_HOME) + '"', text)


class AskTests(CodexCase):
    """另开对话问一次。"""
    SHAPE = {"type": "object"}
    ANSWER = "fs.writeFileSync(args[args.indexOf('--output-last-message') + 1], JSON.stringify({ flaws: [] }))"

    def ask(self, **options):
        task = self.task(options={"mode": "mixed", **options})
        picture = task.folder / "ask/a.png"  # 沙箱里只看得到这个文件夹
        picture.parent.mkdir(exist_ok=True)
        Image.new("RGB", (8, 8)).save(picture)
        run = agents.Run(task.folder / "run.json")
        return run, agents.ask(task, run, task.folder / "ask", "看图", [picture], self.SHAPE)

    def test_a_question_is_asked_apart_and_paid_from_the_same_account(self):
        quotas = [agents.Quota(used=98, week=5, balance=900, at=1), agents.Quota(used=100, week=6, balance=898.5, at=2)]  # 问到一半额度用完，开始花余额
        self.patch(agents, "live_quota", lambda: quotas.pop(0))
        self.fake_codex(self.ANSWER)
        run, reply = self.ask(credits=100)
        self.assertEqual((reply, run.window, run.week, run.credits), ({"flaws": []}, 2, 1, 1.5))
        call = self.sent()[0]
        self.assertIn("--ephemeral", call["args"])
        self.assertNotIn("resume", call["args"])
        self.assertEqual((call["prompt"], len([value for value in call["args"] if value == "-i"])), ("看图", 1))

    def test_a_balance_drop_while_the_quota_lasts_is_not_paid_by_the_question(self):
        quotas = [agents.Quota(used=100, week=77, balance=25125.3, at=1), agents.Quota(used=1, week=0, balance=0, at=2)]  # 账户里额度清零重算，余额同时变成 0
        self.patch(agents, "live_quota", lambda: quotas.pop(0))
        self.fake_codex(self.ANSWER)
        run, _ = self.ask(credits=500)
        self.assertEqual(run.credits, 0)

    def test_no_answer_is_asked_again_and_then_given_up(self):
        self.patch(agents, "reachable", lambda host: True)
        self.patch(agents, "RETRY_SECONDS", 0)
        self.fake_codex("const n = fs.readFileSync(" + json.dumps(str(self.calls)) + ", 'utf8').trim().split('\\n').length; if (n < 2) { say({ type: 'turn.failed', error: { message: '太忙' } }); process.exit(1) } " + self.ANSWER)
        self.assertEqual((self.ask()[1], len(self.sent())), ({"flaws": []}, 2))
        self.fake_codex("say({ type: 'turn.failed', error: { message: '太忙' } }); process.exit(1)")
        with self.assertRaisesRegex(agents.AgentError, "太忙"):
            self.ask()

    def test_agy_looks_with_its_own_model_and_opens_the_pictures_itself(self):
        answer = '看完了：\n```json\n{"flaws": [1]}\n```'
        self.fake_agy(f"end('SUCCESS', {{ response: {json.dumps(answer)} }})")
        self.patch(settings, "AGY", self.root / "agy")
        run, reply = self.ask(agent="agy")
        args = self.sent()[0]["args"]
        self.assertEqual((reply, args[args.index("--model") + 1], "--resume" in args), ({"flaws": [1]}, "gemini-4-neon-medium", False))
        self.assertIn("JSON Schema", args[-1])
        self.assertEqual([agents.looking_model(name) for name in ("claude-opus-5-5-high", "gemini-pro-orchestrator")], ["claude-opus-5-5-medium", "gemini-pro-orchestrator"])

    def test_it_waits_for_the_quota_instead_of_spending_credits(self):
        self.fake_codex(self.ANSWER)
        waited = []
        for credits, expected in ((0, 1), (100, 0)):
            with patch.object(agents, "live_quota", lambda: agents.Quota(used=95, resets_at=4102444800, week=5, balance=900)), patch.object(agents, "wait_for_quota", lambda *values, **_: waited.append(values[2])):
                self.ask(credits=credits)
            self.assertEqual(len(waited), expected)
            waited.clear()


def film(folder: Path) -> None:
    """两秒的逐帧图，每秒 24 帧，画布比原图四边各大 20：第 1 秒左右手臂抬起来，中间闭一下眼。"""
    folder.mkdir(parents=True)
    for index in range(49):
        lift = 60 if 18 <= index <= 30 else 0
        image = images.cut_out(picture(body, lambda draw: draw.rectangle([30, 160 - lift, 60, 250 - lift], fill=BLUE, outline=INK, width=5), lambda draw: head(draw, SKIN if 8 <= index <= 11 else (255, 255, 255))), SIZE)
        stage = np.zeros((360, 280, 4), np.uint8)
        stage[20:340, 20:260] = image
        Image.fromarray(stage).save(folder / f"f{index:04d}.png")


class CriticTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="l2d_test_"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        film(self.folder / "frames")
        picture(body, arms, head).save(self.folder / "ref.png")
        self.show = critic.Show(self.folder / "frames", self.folder / "ref.png", [-20, -20, 280, 360], 2, [60, 40, 180, 160])

    def flaw(self, **values):
        return critic.Flaw(**{"time": 1.0, "x": 45, "y": 120, "what": "手臂上多一道线", **values})

    def test_the_moments_cover_every_stage_of_the_motion(self):
        times = self.show.moments(3)
        self.assertEqual((self.show.fps, times[0]), (24, 0))
        self.assertTrue(any(.75 <= time <= 1.25 for time in times), times)
        self.assertTrue(any(.3 <= time <= .5 for time in times), times)  # 闭眼只占一小块，也要选到

    def test_pictures_show_the_same_spot_in_character_coordinates(self):
        box = (30, 90, 70, 130)
        self.assertEqual(self.show.crop(1.0, box).getpixel((15, 20)), BLUE)  # 手臂抬到这里了
        self.assertEqual(self.show.crop(None, box).getpixel((15, 20)), (255, 255, 255))  # 原图这里是背景
        self.assertEqual(self.show.crop(0, box).getpixel((15, 20)), tuple(int(critic.CLEAR[i:i + 2], 16) for i in (1, 3, 5)))
        regions = self.show.regions([0, 1.0])
        self.assertEqual(set(regions), {"头部", "身体"})
        self.assertLessEqual(max(self.show.plate(1.0, regions["头部"], "1.0").size), critic.SIDE)

    def test_the_profile_check_includes_both_shoes_at_the_exact_sample_rate(self):
        show = critic.Show(self.folder / "frames", self.folder / "ref.png", [-20, -20, 280, 360], 1.9, [60, 40, 180, 160], side=True)
        self.assertAlmostEqual(show.fps, 48 / 1.9)
        regions = show.regions([0, 1])
        self.assertLess(regions["腿和鞋"][1], regions["身体"][3])
        self.assertGreater(regions["腿和鞋"][3], regions["身体"][3])

    def test_flaws_are_checked_again_up_close(self):
        asked = []
        found = [
            {"kind": "draw", "time": 1.0, "x": 45, "y": 120, "what": "手臂上多一道线", "should": "去掉", "weight": 2},
            {"kind": "draw", "time": 99, "x": -500, "y": 9999, "what": "看错的", "should": "", "weight": 1},
            {"kind": "act", "time": 0.8, "x": 45, "y": 100, "what": "手臂甩出去", "should": "贴着身体", "weight": 3},
            {"kind": "draw", "time": 1.0, "x": 1, "y": 1, "what": " ", "should": "", "weight": 1},
            {"kind": "draw", "x": 1, "y": 1, "what": "没写时间"}, "不是对象",
        ]

        def ask(folder, prompt, pictures, shape):
            asked.append((prompt, [path.is_file() for path in pictures]))
            if shape is critic.FOUND:
                return {"flaws": found}
            return {"checked": [{"number": 1, "real": True, "weight": 2}, {"number": 2, "real": False}, {"number": "3", "real": True, "what": "左臂中间多一道黑线", "should": "删掉", "weight": 9}, {"number": 4, "real": False, "what": "", "should": "", "weight": 1}, {"number": 5, "real": True, "what": "", "should": "", "weight": 2}, {"number": 9, "real": True, "what": "没有这条", "should": "", "weight": 1}]}

        known = [self.flaw(x=50, y=125, what="没有描线"), self.flaw(x=200, y=200, what="另一处没有描线"), self.flaw(x=230, y=20, what="星星没有描线")]
        flaws = critic.find(self.show, PLAN, self.folder / "look", ask, known)
        self.assertEqual([(flaw.what, flaw.weight, flaw.kind) for flaw in flaws], [("左臂中间多一道黑线", 3, "draw"), ("另一处没有描线", 2, "draw"), ("手臂甩出去", 2, "act")])  # 同一处只留看图的人写的；星星没有描线不算
        self.assertTrue(all(all(there) for _, there in asked))
        self.assertIn("0～2 秒：站着", asked[0][0])
        self.assertIn("5. （姿势）0.8 秒 (45,100)：手臂甩出去", asked[1][0])
        self.assertIn("4. 2.0 秒 (-20,319)：看错的", asked[1][0])  # 时间和坐标收进画面里
        self.assertEqual(critic.find(self.show, PLAN, self.folder / "none", lambda *_: {"flaws": []}), [])


class CheckTests(unittest.TestCase):
    """验收工具里靠算的几项。"""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="l2d_test_"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        shutil.copytree(settings.HERE / "kit", self.root / "kit", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copyfile(settings.SCHEMA, self.root / "kit/schema.py")
        sys.path.insert(0, str(self.root / "kit"))
        self.addCleanup(sys.path.remove, str(self.root / "kit"))
        for name in ("pack", "schema"):
            self.addCleanup(sys.modules.pop, name, None)
            sys.modules.pop(name, None)
        spec = importlib.util.spec_from_file_location("kit_check", self.root / "kit/check.py")
        self.check = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.check)

    def test_loop_sampling_compares_the_exact_end_of_the_action(self):
        for seconds, target in ((15 / 24, 60), (8 / 30, 24), (10, 60), (1 / 60, 24)):
            fps = self.check.sample_rate(seconds, target)
            intervals = round(seconds * fps)
            self.assertGreater(intervals, 0)
            self.assertAlmostEqual(intervals / fps, seconds)
        self.assertEqual(self.check.sample_rate(10, 60), 60)

    def test_slider_ranges_below_the_targets_are_named(self):
        field = lambda low, high: {"label": "x", "min": low, "max": high, "unit": "°"}
        wide = {"faceX": {"fields": [field(-20, 20)]}, "faceY": {"fields": [field(-15, 15)]}, "faceZ": {"fields": [field(-15, 15)]},
                "armL": {"fields": [field(-30, 60), field(-45, 5), field(-30, 30)]}, "armR": {"fields": [field(-60, 30), field(-5, 45), field(-30, 30)]}}
        self.assertEqual(self.check.short_ranges(wide), ([], True))
        narrow = {**wide, "faceX": {"fields": [field(-12, 12)]}, "armR": {"fields": [field(-8, 5), field(-9, 12), field(-11, 11)]}}
        self.assertEqual(self.check.short_ranges(narrow), (["脸朝左右 -12～12°", "右臂肩角 -8～5°", "右臂肘角 -9～12°", "右臂腕角 -11～11°"], True))
        self.assertEqual(self.check.short_ranges({"faceX": wide["faceX"]}), ([], False))  # 没有的通道不查，手臂另外提醒
        self.check.facts.clear()
        self.check.check_ranges({"controls": narrow})
        self.assertEqual((self.check.facts[0]["id"], self.check.facts[0]["level"]), ("range", "bad"))

    def test_side_characters_are_checked_against_leg_length(self):
        field = lambda low, high, unit="°": {"label": "x", "min": low, "max": high, "unit": unit}
        arm = {"fields": [field(-45, 60), field(-5, 90), field(-30, 30)]}
        foot = {"fields": [field(-95, 95, "px"), field(0, 95, "px"), field(-30, 30)]}
        leg = {"kind": "ik", "at": [100, 200], "hinge": [104, 300], "to": [100, 400], "id": "thighN", "second": "shinN", "end": "footN", "parent": "hip"}
        wide = {"facing": "right", "bones": [leg, {**leg, "id": "thighF", "second": "shinF", "end": "footF"}], "controls": {"faceY": {"fields": [field(-15, 15)]}, "faceX": {"fields": [field(-8, 8)]},
                                                               "armN": arm, "armF": arm, "footN": foot, "footF": foot, "hip": {"fields": [field(-10, 10, "px"), field(-40, 40, "px")]}}}
        self.assertAlmostEqual(self.check.leg_length(wide), 200.16, places=1)
        self.assertEqual(self.check.short_side_ranges(wide), [])
        self.assertIn("独立", " ".join(self.check.short_side_ranges({**wide, "bones": [leg]})))
        self.assertIn("膝盖", " ".join(self.check.short_side_ranges({**wide, "bones": [{**leg, "hinge": [100, 300]}]})))
        self.assertIn("胯纵移", " ".join(self.check.short_side_ranges({**wide, "controls": {**wide["controls"], "hip": None}})))
        self.assertIn("下蹲", " ".join(self.check.short_side_ranges({**wide, "controls": {**wide["controls"], "hip": {"fields": [field(-10, 10), field(-40, 0)]}}})))
        narrow = {**wide, "facing": None, "controls": {**wide["controls"], "footN": {"fields": [field(-40, 95, "px"), field(0, 95, "px"), field(-30, 30)]}}}
        found = " | ".join(self.check.short_side_ranges(narrow))
        self.assertIn("没写 facing", found)
        self.assertIn("近侧脚前后 -40～95 像素，腿长 200，要到 -90～90", found)
        self.assertIn("腿没有用 ik", " ".join(self.check.short_side_ranges({**wide, "bones": []})))
        self.check.facts.clear()
        self.check.check_ranges(narrow, "side")
        self.assertEqual((self.check.facts[0]["label"], self.check.facts[0]["level"]), ("滑块范围（侧面）", "bad"))

    def test_a_planted_foot_must_slide_back_at_the_travel_speed(self):
        # 两只鞋在不同的高度着地，远侧脚打滑也要查出来。跑步时每帧可以移动超过 25 像素。
        leg = {"kind": "ik", "parent": "hip", "at": [100, 100], "hinge": [102, 150], "to": [100, 200]}
        rig = {"facing": "right", "bones": [{**leg, "end": key} for key in ("near", "far")],
               "parts": [{"id": key, "bind": key, "rect": [0, 0, 15, 8]} for key in ("near", "far")]}
        def frames(near, far):
            return [{"near": [200 - near * i, 180 if i < 12 else 130],
                     "far": [200 - far * i, 125 if i < 12 else 160]} for i in range(24)]
        self.assertEqual(self.check.contact_speeds(frames(2, 3), "far", 24), [-72] * 11)
        for near, far, travel, facing, level in ((2, 2, 48, "right", "ok"), (2, 0, 48, "right", "bad"),
                                                (2, 2.5, 48, "right", "look"), (-30, -30, 720, "left", "ok"),
                                                (2, 2, None, "right", "bad")):
            self.check.facts.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                self.check.check_slide({**rig, "facing": facing}, frames(near, far), 24, 1.0, travel)
            self.assertEqual(self.check.facts[0]["level"], level, self.check.facts[0])
        self.assertEqual(self.check.facts[0]["value"], "没写 travel")

    def test_side_jump_has_one_ordered_pair_of_flight_events(self):
        valid = {"frames": 24, "fps": 24, "loop": False, "events": [[6, "takeoff"], [18, "land"]]}
        for change, level in (({}, "ok"), ({"loop": True}, "bad"), ({"events": []}, "bad"),
                              ({"events": [[6, "land"], [18, "takeoff"]]}, "bad"),
                              ({"events": [[6, "takeoff"], [17, "land"], [18, "land"]]}, "bad"), ({"fps": 48}, "look")):
            self.check.facts.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                self.check.check_jump({**valid, **change})
            self.assertEqual(self.check.facts[0]["level"], level, self.check.facts[0])

    def test_an_edge_without_ink_is_found_but_effects_are_not(self):
        picture_of = lambda paint: (lambda image: (paint(ImageDraw.Draw(image)), np.asarray(image).astype(np.float32))[1])(Image.new("RGBA", (200, 200)))
        closed = lambda draw: draw.rectangle([40, 40, 160, 160], fill=RED, outline=INK, width=5)
        self.assertEqual(self.check.bare_rims(picture_of(closed)), [])
        broken = lambda draw: (closed(draw), draw.rectangle([154, 80, 160, 110], fill=RED))
        (size, x, y), = self.check.bare_rims(picture_of(broken))
        self.assertTrue(15 <= size <= 31 and 155 <= x <= 161 and 85 <= y <= 105, (size, x, y))
        star = lambda draw: (closed(draw), draw.ellipse([10, 10, 30, 30], fill=(255, 220, 90)))
        self.assertEqual(self.check.bare_rims(picture_of(star)), [])
        self.assertEqual([len(group) for group in self.check.gather([(9, 1.0, 10, 10), (20, 1.1, 30, 20), (7, 2.0, 150, 10)])], [2, 1])

    def test_background_that_was_filled_in_is_found(self):
        ref, layers, work = self.root / "ref.png", self.root / "layers", self.root / "work"
        layers.mkdir()
        work.mkdir()
        SOURCE.save(ref)
        for index, part in enumerate((body, arms, head)):
            Image.fromarray(images.cut_out(picture(part), SIZE)).save(layers / f"{index:02d}_x.png")
        clear = np.zeros((360, 280, 4), np.uint8)
        clear[20:340, 20:260] = images.cut_out(SOURCE, SIZE)
        for filled, expected in ((False, []), (True, [(65, 190)])):
            if filled:
                clear[170:250, 82:88] = (255, 255, 255, 255)  # 手臂和身体之间的空当
            self.check.node = lambda *values: Image.fromarray(clear).save(values[3])
            self.check.spots.clear()
            with contextlib.redirect_stdout(io.StringIO()):
                self.check.check_paper(self.root, ref, layers, work, [-20, -20, 280, 360])
            self.assertEqual(len(self.check.spots), len(expected))
            for spot, (x, y) in zip(self.check.spots, expected):
                self.assertTrue(abs(spot["x"] - x) <= 3 and abs(spot["y"] - y) <= 15, spot)


class BuildCase(Case):
    """制作的测试共用：预览、验收和挑毛病换成假的。"""

    def setUp(self):
        super().setUp()
        self.patch(build, "KIT", self.root / "kit")
        build.install_kit()
        # 没有浏览器也能测：预览、验收和挑毛病换成假的
        self.patch(build, "tool", self.tool)
        self.levels, self.looks = [], []
        self.real_look = build.look_for_flaws
        self.patch(build, "look_for_flaws", self.look)
        self.patch(critic, "sheets", self.sheets)

    def look(self, task, run, out, report, face, target=None):
        found = self.looks.pop(0) if self.looks else []
        if isinstance(found, Exception):
            raise found
        run.found += sum(flaw.what not in [old["what"] for old in run.flaws] for flaw in found)
        return None, found

    def sheets(self, show, flaws, folder):
        folder.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (30, 20)).save(folder / "1.png")
        return [folder / "1.png"]

    def tool(self, command, limit):
        if str(command[1]).endswith("check.py"):
            work = Path(command[command.index("--work") + 1])
            work.mkdir(parents=True)
            level = self.levels.pop(0) if self.levels else "ok"
            (work / "report.json").write_text(json.dumps({"facts": [{"id": "rest", "label": "静止时和原图", "value": "99%", "level": level}], "spots": [], "parts": 1}), encoding="utf-8")
            for name in build.PICTURES:
                Image.new("RGB", (20, 20)).save(work / f"{name}.png")
        elif str(command[1]).endswith("poses.mjs"):
            Image.new("RGB", (566, 700)).save(command[3])
        return ""

    def layers(self, backend):
        picture_of = lambda part: build.images.cut_out(picture(part), SIZE)
        records = []
        for name, label, z, part in (("torso", "身体", 5, body), ("face", "脸", 7, head)):
            data = io.BytesIO()
            Image.fromarray(picture_of(part)).save(data, format="PNG")
            backend.files[f"layers/{name}-1.png"] = data.getvalue()
            records.append({"name": name, "item": name, "label": label, "z": z, "engine": "nanobanana", "file": f"layers/{name}-1.png", "check": {"ok": name == "face", "why": "画到轮廓外面 5%"}, **({"face": True} if name == "face" else {})})
        data = io.BytesIO()
        DRAWINGS["closed"]().save(data, format="PNG")
        backend.files["extras/closed-1.png"] = data.getvalue()
        return {"layers": records, "extras": [{"id": "closed", "kind": "expression", "title": "闭眼", "file": "extras/closed-1.png", "check": {"ok": True, "why": ""}}, {"id": "no_arms", "kind": "hint", "title": "去掉手臂", "file": None, "check": {"ok": False, "why": "没有画出来"}}]}

    def make_character(self, out: Path, broken=False) -> None:
        (out / "textures").mkdir(parents=True, exist_ok=True)
        (out / "actions").mkdir(parents=True, exist_ok=True)
        Image.new("RGBA", (20, 30), (200, 10, 10, 255)).save(out / "textures/body.png")
        character = {
            "version": 1, "name": "小人", "stage": [0, 0, 240, 320], "controls": {"breath": {"label": "呼吸", "fields": [{"label": "呼吸", "min": 0, "max": 1, "unit": "比例", "default": 0}]}},
            "bones": [{"id": "hip", "at": [120, 280], "control": [0, ["breath", 0, -5]]}],
            "parts": [{"id": "body", "label": "身体", "texture": "textures/none.png" if broken else "textures/body.png", "rect": [100, 100, 20, 30], "z": 1, "bind": "hip", "mesh": [10, 10]}],
        }
        (out / "character.json").write_text(json.dumps(character, ensure_ascii=False), encoding="utf-8")
        (out / "actions/idle.json").write_text(json.dumps({"label": "待机", "fps": 24, "frames": 24, "loop": True, "channels": {"breath": [[0, 0], [12, 1], [24, 0]]}}), encoding="utf-8")



class BuildTests(BuildCase):
    def test_names_written_by_the_agent_cannot_become_markup(self):
        sys.path.insert(0, str(build.KIT))
        self.addCleanup(sys.path.remove, str(build.KIT))
        spec = importlib.util.spec_from_file_location("kit_pack", build.KIT / "pack.py")
        pack = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pack)
        out = self.root / "out"
        self.make_character(out)
        character = json.loads((out / "character.json").read_text(encoding="utf-8"))
        character["name"] = "</title><script>alert(1)</script>"
        character["parts"][0]["label"] = "<!--<script>"
        (out / "character.json").write_text(json.dumps(character), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(pack.pack(out), [])
        page = (out / "idle.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>alert", page)
        self.assertNotIn("<!--<script>", page)
        self.assertEqual(page.count("<script>"), 2)

    def test_the_brief_is_complete(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend), options={"agent": "astra", "wish": "打个喷嚏"})
        workdir, run, pictures = build.prepare(task)
        text = (workdir / "BRIEF.md").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\{(name|width|height|seconds|frames|example|minutes|face|character|layers|extras|parts|poses|story|wish)\}")
        for piece in ("「小人」", "8 秒左右", "192 帧", "`layers/00_torso.png`：身体（检查没过：画到轮廓外面 5%，只当参考）", "`closed.png`：闭眼。只改眼睛：闭上", "以这句为准：打个喷嚏", '{"width": 240, "height": 320}', "1. **0～2 秒**：站着"):
            self.assertIn(piece, text)
        self.assertNotIn("no_arms.png", text)
        self.assertTrue(all(path.is_file() for path in [*pictures, workdir / "inputs/closed.png", workdir / "kit/engine.js", workdir / "kit/schema.py"]))
        left, top, right, bottom = map(int, build.face_box([({"face": True}, images.cut_out(picture(head), SIZE))], SIZE).split(","))
        self.assertTrue(left < 60 < 180 < right and top < 40 < 160 < bottom)

    def test_restarting_with_a_different_view_changes_the_brief(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend), options={"agent": "astra"})
        workdir, _, _ = build.prepare(task)
        front = (workdir / "stamp.txt").read_text()
        self.assertNotIn("footN", (workdir / "BRIEF.md").read_text())
        task.job["options"]["view"] = "front"
        build.prepare(task)
        self.assertEqual(front, (workdir / "stamp.txt").read_text())
        task.job["options"]["view"] = "side"
        build.prepare(task)
        self.assertNotEqual(front, (workdir / "stamp.txt").read_text())
        text = (workdir / "BRIEF.md").read_text()
        for word in ("--view side", "footN", "footF", "armN", "armF"):
            self.assertIn(word, text)
        for word in ("<!--side-->", "<!--front-->", "armL", "armR"):
            self.assertNotIn(word, text)

    def test_a_good_result_is_checked_and_delivered(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend), options={"agent": "astra", "credits": 0})
        rounds = []
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("留着", encoding="utf-8")

        def run_codex(session, prompt, pictures, allowance):
            rounds.append(prompt)
            self.make_character(session.workdir / "out", broken=len(rounds) == 1)
            (session.workdir / "work").mkdir(exist_ok=True)
            (session.workdir / "work/frames").mkdir(exist_ok=True)
            (session.workdir / "work/frames/f0000.png").write_bytes(b"x")
            (session.workdir / "work/cut.py").write_text("剪件", encoding="utf-8")
            if len(rounds) == 1:
                (session.workdir / "work/outside").symlink_to(outside)
            session.run.thread, session.run.reply = "T1", "做完了"

        with patch.object(agents, "run_codex", run_codex):
            build.run(task)
        self.assertEqual(len(rounds), 2)
        self.assertIn("播放器打不开", rounds[1])
        report = backend.delivered["report"]
        self.assertEqual((report["summary"], report["agent"], report["effort"], report["week"], report["window"], set(report["images"])), ("做完了", "astra", "max", 0, 0, set(build.PICTURES)))

        with zipfile.ZipFile(io.BytesIO(backend.delivered["bundle"])) as archive:
            self.assertEqual(sorted(archive.namelist()), ["actions/idle.json", "character.json", "source.png", "textures/body.png"])
        self.assertFalse((task.folder / "run.json").exists())
        self.assertEqual([(task.folder / name).exists() for name in ("check/frames", "build/out/character.json", "check/report.json")], [False, True, True])
        self.assertEqual([path.name for path in (task.folder / "build/work").iterdir()], ["cut.py"])  # 图删掉，脚本留着
        self.assertTrue((outside / "keep.txt").is_file())  # 草稿里的链接指到外面，也不能跟着删

    def test_the_last_good_version_is_used_when_the_end_is_broken(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend))

        def run_codex(session, prompt, pictures, allowance):
            out = session.workdir / "out"
            self.make_character(out)
            session.watch()
            session.watch()
            self.make_character(out, broken=True)

        with patch.object(agents, "run_codex", run_codex):
            build.run(task)
        self.assertIsNotNone(backend.delivered)
        self.assertTrue(any("preview" in (shown.get("layers") or {}) for shown in backend.shown))

    def test_a_complete_version_is_delivered_when_the_agent_gives_up(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend))

        def run_codex(session, prompt, pictures, allowance):
            self.make_character(session.workdir / "out")
            session.watch()
            session.watch()
            raise agents.AgentError("这一周的额度用完了")

        with patch.object(agents, "run_codex", run_codex):
            build.run(task)
        self.assertEqual(backend.delivered["report"]["cut_short"], "这一周的额度用完了")
        fresh = FakeBackend()
        with patch.object(agents, "run_codex", lambda *_: (_ for _ in ()).throw(agents.AgentError("没开始就断了"))):
            build.run(self.task(fresh, job_id="l2j_other", layers=self.layers(fresh)))
        self.assertEqual((fresh.delivered, fresh.released["error"]), (None, "没开始就断了"))

    def test_a_delivered_version_can_be_improved_in_the_same_conversation(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        seen = []

        def run_codex(session, prompt, pictures, allowance):
            seen.append((session.run.thread, prompt, pictures, (session.task.folder / "good").exists()))
            session.run.thread = "T1"
            if len(seen) == 2:
                session.watch()
                session.watch()
                raise agents.AgentError("没有接上")
            self.make_character(session.workdir / "out")
            session.watch()
            session.watch()

        with patch.object(agents, "run_codex", run_codex):
            build.run(self.task(backend, layers=layers))
            again = agents.Run(settings.JOBS / "l2j_test/run.json", thread="T1", attempts=1, minutes=30, stalled=82, prompt="袖口多了一条线")
            again.save()
            first, backend.delivered = backend.delivered, None
            build.run(self.task(backend, layers=layers))  # 没有改动就断了：不能把交过的那一版再交一次
            self.assertEqual((backend.delivered, backend.released["error"]), (None, "没有接上"))
            again.save()
            build.run(self.task(backend, layers=layers))
        self.assertIsNotNone(first)
        self.assertEqual(seen[1:], [("T1", "袖口多了一条线", [], False)] * 2)
        self.assertEqual((backend.delivered["report"]["minutes"], backend.delivered["report"]["stalled"]), (30, 82))

    def flawed(self, *groups):
        self.looks = [[critic.Flaw(1.0, 10, 20, text, "改好", 2) for text in group] if isinstance(group, tuple) else group for group in groups]

    def polished(self, backend, break_at=0):
        """每说一次话就把身体染成另一种颜色，好认出交出去的是哪一版。"""
        prompts = []

        def run_codex(session, prompt, pictures, allowance):
            prompts.append((prompt, pictures, session.run.thread))
            session.run.thread, session.run.reply = "T1", f"第 {len(prompts)} 次"
            if len(prompts) == break_at:
                raise agents.AgentError("这一周的额度用完了")
            self.make_character(session.workdir / "out")
            Image.new("RGBA", (20, 30), (len(prompts) * 10, 10, 10, 255)).save(session.workdir / "out/textures/body.png")
            session.watch()
            session.watch()

        with patch.object(agents, "run_codex", run_codex):
            build.run(self.task(backend, layers=self.layers(backend), options={"agent": "astra", "credits": 0}))
        shade = None
        if backend.delivered:
            with zipfile.ZipFile(io.BytesIO(backend.delivered["bundle"])) as archive:
                shade = Image.open(io.BytesIO(archive.read("textures/body.png"))).getpixel((0, 0))[0] // 10
        return prompts, shade

    def fact(self, backend):
        return next(fact for fact in backend.delivered["report"]["facts"] if fact["id"] == "flaws")

    def test_flaws_go_back_to_the_same_conversation_until_they_are_gone(self):
        backend = FakeBackend()
        self.flawed(("耳朵重影", "袖口断线"), ("袖口断线", "多一个黑点"), ("多一个黑点",))
        prompts, shade = self.polished(backend)
        self.assertEqual((len(prompts), shade), (3, 3))
        self.assertIn("1. （停下来看得见）1.0 秒 (10,20)：耳朵重影。改好。", prompts[1][0])
        self.assertIn("`work/flaws_1/1.png`", prompts[1][0])
        self.assertIn("现在是第 0 分钟，做到第 12 分钟左右收尾", prompts[1][0])
        self.assertEqual((prompts[1][2], [path.name for path in prompts[1][1]]), ("T1", ["1.png"]))
        self.assertIn("还有这些地方没改好", prompts[2][0])
        report = backend.delivered["report"]
        self.assertEqual((self.fact(backend)["value"], self.fact(backend)["level"], report["flaws"]), ("挑出 3 处，改好 2 处，还剩 1 处", "look", ["1.0 秒 (10,20)：多一个黑点。改好。"]))
        self.assertEqual((report["summary"], "flaws" in report["images"]), ("第 3 次", True))

    def test_the_second_look_goes_through_the_old_list_too(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend))
        workdir, run, _ = build.prepare(task)
        self.make_character(workdir / "out")
        film(task.folder / "check/frames")
        yes, no = lambda number: {"number": number, "real": True}, lambda number: {"number": number, "real": False}
        asked, answers = [], [{"flaws": [{"kind": "draw", "time": 1.0, "x": 120, "y": 200, "what": "新看到的", "should": "", "weight": 1}]}, {"checked": [yes(1), yes(2)]}, {"checked": [yes(1), no(2)]}]
        run.rounds, run.found = 1, 2
        run.flaws = [vars(critic.Flaw(0.5, 60, 90, "没改好的")), vars(critic.Flaw(0.5, 150, 90, "改好的"))]
        report = {"facts": [], "spots": [{"time": 0.0, "x": 45, "y": 240, "what": "没有描线", "should": "补上"}]}
        with patch.object(agents, "ask", lambda task, run, folder, prompt, pictures, shape: (asked.append(prompt), answers.pop(0))[1]):
            _, left = self.real_look(task, run, workdir / "out", report, "60,40,180,160")
            self.assertEqual(([flaw.what for flaw in left], run.found, len(asked)), (["没改好的", "没有描线", "新看到的"], 4, 3))
            # 改够两轮以后不再从头找，只看单子上的改好没有
            run.rounds, run.flaws = 2, [vars(flaw) for flaw in left]
            answers.append({"checked": [no(1), yes(2), no(3)]})
            _, left = self.real_look(task, run, workdir / "out", {"facts": []}, "60,40,180,160")
        self.assertEqual(([flaw.what for flaw in left], run.found, len(asked)), (["没有描线"], 4, 4))

    def test_nothing_is_changed_when_nothing_is_wrong(self):
        backend = FakeBackend()
        prompts, shade = self.polished(backend)
        self.assertEqual((len(prompts), shade, self.fact(backend)["value"], backend.delivered["report"]["flaws"]), (1, 1, "没有挑出毛病", []))
        self.assertNotIn("flaws", backend.delivered["report"]["images"])

    def test_a_repair_that_makes_it_worse_is_taken_back(self):
        backend = FakeBackend()
        self.flawed(("耳朵重影",))
        self.levels = ["ok", "bad", "ok"]
        prompts, shade = self.polished(backend)
        self.assertEqual((len(prompts), shade, self.fact(backend)["value"]), (2, 1, "挑出 1 处，改好 0 处，还剩 1 处"))

    def test_a_finished_character_is_delivered_even_if_nobody_can_look(self):
        backend = FakeBackend()
        self.flawed(agents.AgentError("没有回答"))
        prompts, shade = self.polished(backend)
        self.assertEqual((len(prompts), shade, self.fact(backend)["value"], self.fact(backend)["level"]), (1, 1, "这次没有做", "look"))
        self.assertIn("没有回答", self.fact(backend)["hint"])
        # 改到一半额度用完：交改之前最近一次完整的，说明停在哪
        backend = FakeBackend()
        self.flawed(("耳朵重影",), ())
        prompts, shade = self.polished(backend, break_at=2)
        report = backend.delivered["report"]
        self.assertEqual((len(prompts), shade, report["cut_short"]), (2, 1, "毛病改到一半，这一周的额度用完了"))
        self.assertEqual((self.fact(backend)["value"], report["flaws"], "flaws" in report["images"]), ("挑出 1 处，改过以后没有再看", [], False))  # 改到哪里说不准，不能说都没改好
        # 改完了，第二次没有看成
        backend = FakeBackend()
        self.flawed(("耳朵重影",), agents.AgentError("没有回答"))
        prompts, shade = self.polished(backend)
        self.assertEqual((len(prompts), shade, self.fact(backend)["value"], backend.delivered["report"]["flaws"]), (2, 2, "挑出 1 处，改过以后没有再看", []))

    def test_a_repair_that_cannot_even_be_checked_is_taken_back(self):
        backend = FakeBackend()
        self.flawed(("耳朵重影",))
        checks, plain = [], build.check

        def check(task, out, face, target=build.WHOLE):
            checks.append(out)
            if len(checks) == 2:
                raise RuntimeError("浏览器没有起来")
            return plain(task, out, face, target)

        with patch.object(build, "check", check):
            prompts, shade = self.polished(backend)
        self.assertEqual((len(prompts), shade, len(checks), self.fact(backend)["value"]), (2, 1, 3, "挑出 1 处，改好 0 处，还剩 1 处"))

    def test_the_list_is_told_again_when_the_repair_was_interrupted(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        workdir, run, _ = build.prepare(self.task(backend, layers=layers))
        self.make_character(workdir / "out")
        run.thread, run.attempts, run.rounds, run.request = "T1", 1, 1, "1. 耳朵重影"
        run.save()
        prompts = []
        with patch.object(agents, "run_codex", lambda session, prompt, pictures, allowance: prompts.append(prompt)):
            build.run(self.task(backend, layers=layers, plan={**json.loads(json.dumps(PLAN)), "poses": []}))  # 旧清单读出来多一个空的 poses，不算换了材料
        self.assertEqual(len(prompts), 1)
        self.assertRegex(prompts[0], r"(?s)^刚才中断了.*要做的还是这些.*1\. 耳朵重影")
        self.assertIsNotNone(backend.delivered)

    def test_a_restart_goes_on_with_the_list_and_not_from_the_start(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        task = self.task(backend, layers=layers)
        workdir, run, _ = build.prepare(task)
        self.make_character(workdir / "out")
        run.thread, run.attempts, run.made = "T1", 1, True
        run.save()
        self.flawed(("耳朵重影",))
        prompts = []
        with patch.object(agents, "run_codex", lambda session, prompt, pictures, allowance: prompts.append(prompt)):
            build.run(self.task(backend, layers=layers))
        self.assertEqual(len(prompts), 1)  # 做完的那一轮不再说一遍，直接去挑毛病
        self.assertIn("耳朵重影", prompts[0])

    def test_the_hands_are_cut_from_the_pose_picture(self):
        backend = FakeBackend()
        layers, plan = self.layers(backend), json.loads(json.dumps(PLAN))
        self.assertNotIn("动作姿势图", (build.prepare(self.task(backend, job_id="l2j_none", layers=layers))[0] / "BRIEF.md").read_text(encoding="utf-8"))
        backend.files["extras/wave-1.png"] = backend.files["extras/closed-1.png"]
        layers["extras"].append({"id": "wave", "kind": "pose", "title": "挥手", "file": "extras/wave-1.png", "check": {"ok": True, "why": ""}})
        plan["poses"] = [{"id": "wave", "title": "挥手", "ask": "只改左臂：举起来", "use": True}]
        workdir, _, _ = build.prepare(self.task(backend, layers=layers, plan=plan))
        text = (workdir / "BRIEF.md").read_text(encoding="utf-8")
        self.assertIn("- `wave.png`：挥手。只改左臂：举起来\n\n**手照姿势图剪", text)
        self.assertNotIn("{poses}", text)
        self.assertTrue((workdir / "inputs/wave.png").is_file())

    def test_links_are_refused_and_errors_go_back_to_the_user(self):
        backend = FakeBackend()
        task = self.task(backend, layers=self.layers(backend))

        def run_codex(session, prompt, pictures, allowance):
            out = session.workdir / "out"
            self.make_character(out)
            (out / "textures/body.png").unlink()
            (out / "textures/body.png").symlink_to("/etc/hostname")

        with patch.object(agents, "run_codex", run_codex):
            build.run(task)
        self.assertIsNone(backend.delivered)
        self.assertIn("请重新制作", backend.released["error"])

    def finished(self, backend, layers) -> Path:
        """先完整做一版，再写下 Codex 记录里的对话编号，和真的做完一样。"""
        with patch.object(agents, "run_codex", lambda session, prompt, pictures, allowance: (setattr(session.run, "thread", "T1"), self.make_character(session.workdir / "out"))):
            build.run(self.task(backend, layers=layers, options={"mode": "mixed", "agent": "astra"}))  # 后端存的选项里总有 agent
        events = settings.JOBS / "l2j_test/agent/events.jsonl"
        events.parent.mkdir(parents=True, exist_ok=True)
        events.write_text('{"type":"thread.started","thread_id":"T0"}\n{"type":"item.completed"}\n{"type":"thread.started","thread_id":"T1"}\n', encoding="utf-8")
        backend.delivered = backend.released = None
        return settings.JOBS / "l2j_test/build"

    def test_a_revise_request_from_the_page_goes_on_in_the_same_conversation(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        self.finished(backend, layers)
        revise = {"id": "r1", "prompt": "把转头放到 ±20°", "minutes": 54, "stalled": 3, "credits": 182.4}
        seen = []

        def run_codex(session, prompt, pictures, allowance):
            seen.append((session.run.thread, prompt, pictures, allowance, session.run.credits))
            self.make_character(session.workdir / "out")
            session.watch()
            session.watch()

        with patch.object(agents, "run_codex", run_codex):
            build.run(self.task(backend, layers=layers, options={"mode": "mixed", "agent": "astra", "credits": 600, "revise": revise}))
        self.assertEqual(seen, [("T1", "把转头放到 ±20°", [], 600.0, 182.4)])
        self.assertEqual((backend.delivered["report"]["minutes"], backend.delivered["report"]["stalled"]), (54, 3))
        self.assertFalse((settings.JOBS / "l2j_test/run.json").exists())

    def test_a_revise_request_is_said_once_even_after_a_restart(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        self.finished(backend, layers)
        task = self.task(backend, layers=layers, options={"mode": "mixed", "agent": "astra", "revise": {"id": "r1", "prompt": "改袖口", "minutes": 54}})
        _, run, _ = build.prepare(task)
        self.assertEqual((run.thread, run.prompt, run.revise, run.minutes, run.attempts), ("T1", "改袖口", "r1", 54.0, 1))
        run.prompt, run.attempts = "", 2  # 已经说过，制作服务在半路重启了
        run.save()
        _, again, _ = build.prepare(task)
        self.assertEqual((again.prompt, again.revise, again.attempts), ("", "r1", 2))
        _, newer, _ = build.prepare(self.task(backend, layers=layers, options={"mode": "mixed", "agent": "astra", "revise": {"id": "r2", "prompt": "再改领口"}}))
        self.assertEqual((newer.prompt, newer.revise, newer.thread), ("再改领口", "r2", "T1"))

    def test_a_revise_request_never_starts_over(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        workdir = self.finished(backend, layers)
        (workdir / "work/cut.py").write_text("print('剪件')", encoding="utf-8")
        revise = {"mode": "mixed", "agent": "astra", "revise": {"id": "r1", "prompt": "改一下"}}
        with patch.object(agents, "run_codex", lambda *args: self.fail("不该开始制作")):
            changed = json.loads(json.dumps(layers))
            changed["layers"][0]["label"] = "上衣"
            build.run(self.task(backend, layers=changed, options=revise))
            self.assertIn("接不上原来的对话", backend.released["error"])
            (settings.JOBS / "l2j_test/agent/events.jsonl").write_text('{"type":"item.completed"}\n', encoding="utf-8")
            build.run(self.task(backend, layers=layers, options=revise))
            self.assertIn("找不到原来的对话", backend.released["error"])
        self.assertTrue((workdir / "work/cut.py").exists())
        self.assertIsNone(backend.delivered)

    def test_an_interrupted_run_is_picked_up_with_the_same_materials(self):
        backend = FakeBackend()
        layers = self.layers(backend)
        task = self.task(backend, layers=layers)
        workdir, run, _ = build.prepare(task)
        run.thread, run.attempts = "T1", 1
        run.save()
        (workdir / "work/half.txt").write_text("做到一半", encoding="utf-8")
        seen = []
        with patch.object(agents, "run_codex", lambda session, prompt, pictures, allowance: (seen.append((session.run.thread, prompt, pictures)), self.make_character(session.workdir / "out"))):
            build.run(self.task(backend, layers=layers))
        self.assertEqual((seen[0][0], "接着做" in seen[0][1], seen[0][2]), ("T1", True, []))
        run.save()  # 当作又断了一次
        (workdir / "work/half.txt").write_text("做到一半", encoding="utf-8")
        _, same, _ = build.prepare(self.task(backend, layers={**layers, "preview": "checks/preview-1.png"}))  # 途中上传过预览图，不算换了材料
        self.assertEqual((same.thread, (workdir / "work/half.txt").exists()), ("T1", True))
        # 换了图层就从头来
        run.save()
        layers["layers"][0]["label"] = "上衣"
        _, fresh, _ = build.prepare(self.task(backend, layers=layers))
        self.assertEqual((fresh.thread, (workdir / "work/half.txt").exists()), ("", False))


class NanoTests(Case):
    def fake_aidraw(self, script: str) -> None:
        path = self.root / "aidraw"
        path.write_text(f"#!{sys.executable}\nimport json, pathlib, sys, time\nargs = sys.argv[1:]\ncalls = pathlib.Path({str(self.root / 'calls')!r})\ncalls.open('a').write(json.dumps(args) + '\\n')\nout = lambda data, code=0: (print(json.dumps(data)), sys.exit(code))\nvalue = lambda name: args[args.index(name) + 1]\n{script}", encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
        self.patch(settings, "AIDRAW", str(path))

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]

    def test_failures_are_retried_until_hopeless(self):
        self.patch(nano.time, "sleep", lambda seconds: None)
        self.fake_aidraw("tries = len(calls.read_text().splitlines())\nout({'ok': False, 'error': '生成失败：超时'}, 1) if tries < 3 else out({'ok': True, 'images': [{'file': value('--out') + '/a.png'}]})")
        path = nano.draw("画", [Path("ref.png")], self.root / "raw/tail", "session-x", lambda: False)
        self.assertEqual((path, len(self.calls())), (self.root / "raw/tail/a.png", 3))
        self.fake_aidraw("out({'ok': False, 'error': 'Antigravity 登录已失效'}, 1)")
        with self.assertRaises(nano.NanoUnavailable):
            nano.draw("画", [], self.root / "raw/tail", "session-x", lambda: False)
        self.assertEqual(len(self.calls()), 4)

    def test_a_limit_is_waited_out_before_giving_up(self):
        self.patch(nano, "WAITS", (1, 1))
        self.fake_aidraw("tries = len(calls.read_text().splitlines())\nout({'ok': False, 'error': 'Antigravity 订阅额度不足'}, 1) if tries < 3 else out({'ok': True, 'images': [{'file': value('--out') + '/a.png'}]})")
        said = []
        nano.draw("画", [], self.root / "raw/tail", "session-x", lambda: False, said.append)
        self.assertEqual((len(self.calls()), len(said), "再试" in said[0]), (3, 2, True))
        self.fake_aidraw("out({'ok': False, 'error': 'Antigravity 订阅额度不足'}, 1)")
        with self.assertRaises(nano.NanoUnavailable):
            nano.draw("画", [], self.root / "raw/tail", "session-x", lambda: False)
        self.assertEqual(len(self.calls()), 6)
        # 限流时也会报成“没有图片”：第一次马上再试，第二次起才等
        said.clear()
        self.fake_aidraw("out({'ok': False, 'error': '生成失败：Antigravity 未返回有效图片，请检查描述后重试'}, 1)")
        with self.assertRaises(nano.NanoError) as caught:
            nano.draw("画", [], self.root / "raw/tail", "session-x", lambda: False, said.append)
        self.assertEqual((len(self.calls()), len(said), type(caught.exception)), (10, 2, nano.NanoError))

    def test_an_interrupted_generation_is_waited_for_first(self):
        self.fake_aidraw("out({'ok': True, 'images': [{'file': value('--out') + '/a.png'}]})")
        log = self.root / "raw/nano.jsonl"
        log.parent.mkdir()
        submitted = {"event": "gen_submitted", "task_id": "T", "session_id": "S", "reply_id": "R", "request": {"prompt": "画尾巴"}}
        log.write_text(json.dumps(submitted) + "\n", encoding="utf-8")
        nano.draw("画尾巴", [], self.root / "raw/tail", "session-x", lambda: False)
        nano.draw("画耳朵", [], self.root / "raw/ears", "session-x", lambda: False)  # 不是同一张，重新画
        log.write_text(json.dumps(submitted) + "\n" + json.dumps({"event": "gen"}) + "\n", encoding="utf-8")
        nano.draw("画尾巴", [], self.root / "raw/tail", "session-x", lambda: False)  # 已经有结果了
        self.assertEqual([call[1:7] if call[1] == "wait" else call[1] for call in self.calls()], [["wait", "T", "--session", "S", "--message", "R"], "gen", "gen"])

    def test_stopping_cancels_only_its_own_generation(self):
        self.fake_aidraw("pathlib.Path(value('--job')).open('a').write(json.dumps({'event': 'gen_submitted', 'task_id': 'mine'}) + '\\n') if 'gen' in args else None\ntime.sleep(60) if 'gen' in args else out({'ok': True})")
        started = time.monotonic()
        with self.assertRaises(nano.NanoError):
            nano.draw("画", [], self.root / "raw/tail", "session-x", lambda: time.monotonic() - started > 1.5)
        self.assertEqual(self.calls()[-1], ["stop", "--task", "mine"])


class BackendTests(unittest.TestCase):
    def test_half_an_answer_is_asked_for_again(self):
        class Reply:
            ok, status_code = True, 200

            def __init__(self, text):
                self.text = text

            def json(self):
                return json.loads(self.text)

        answers = [requests.exceptions.ChunkedEncodingError("断了"), Reply('{"st'), Reply('{"stop": false}')]

        class Http:
            def request(self, *_, **__):
                answer = answers.pop(0)
                if isinstance(answer, Exception):
                    raise answer
                return answer

        service = Backend.__new__(Backend)
        service.client = type("Client", (), {"http": Http(), "url": lambda self, path: path, "_headers": lambda self, auth: {}})()
        with patch("backend.time.sleep"):
            self.assertFalse(service.progress("l2j_x", text="画"))
        self.assertEqual(answers, [])


class WorkerTests(Case):
    def test_a_broken_answer_does_not_end_the_loop(self):
        answers = [ValueError("回答只收到一半"), {"job_id": "l2j_bad"}, KeyboardInterrupt()]  # 最后一个只是为了让测试停下来
        released = []

        class Broken:
            def claim(self, accept, abilities):
                answer = answers.pop(0)
                if isinstance(answer, BaseException):
                    raise answer
                return {"name": "甲", **answer}

            def release(self, job_id, **fields):
                released.append((job_id, fields["error"]))

        self.patch(worker, "Backend", Broken)
        self.patch(worker, "Task", lambda backend, job: (_ for _ in ()).throw(OSError("磁盘满了")))
        self.patch(worker.time, "sleep", lambda seconds: None)
        with self.assertRaises(KeyboardInterrupt):
            worker.Worker().work("split")
        self.assertEqual(released, [("l2j_bad", "制作服务出错了：磁盘满了")])

    def test_old_folders_and_session_records_are_swept(self):
        self.patch(settings, "CODEX_HOME", self.root / "codex")
        long_ago = time.time() - (settings.KEEP_DAYS + 1) * 86400
        service = worker.Worker()
        service.busy["build"] = "l2j_busy"
        records = self.root / "codex/sessions/2026/01/01"
        records.mkdir(parents=True)
        for name in ("l2j_old", "l2j_busy", "l2j_new"):
            (settings.JOBS / name).mkdir()
        for name in ("old.jsonl", "new.jsonl"):
            (records / name).write_text("{}", encoding="utf-8")
        for path in (settings.JOBS / "l2j_old", settings.JOBS / "l2j_busy", records / "old.jsonl"):
            os.utime(path, (long_ago, long_ago))
        service.sweep()
        self.assertEqual((sorted(path.name for path in settings.JOBS.iterdir()), [path.name for path in records.iterdir()]), (["l2j_busy", "l2j_new"], ["new.jsonl"]))


class ModelTests(unittest.TestCase):
    def test_model_layers_follow_the_plan(self):
        blank = lambda: np.zeros((320, 240, 4), np.uint8)
        found = {"handwear-r": blank(), "handwear-l": blank(), "legwear": images.cut_out(picture(arms), SIZE), "footwear": images.cut_out(picture(body), SIZE)}
        found["handwear-r"][10:20, 10:20] = 255
        layers = split.from_model(PLAN["images"][1], found)
        self.assertEqual([(info["name"], info["label"], int((layer[..., 3] > 0).sum())) for info, layer in layers], [("arms-1", "左臂", 100), ("arms-2", "右臂", 0)])
        legs = {**PLAN["images"][1], "id": "legs", "title": "腿", "seethrough": ["legwear"]}
        self.assertEqual(len(split.from_model(legs, found)), 2)
        joined = split.from_model({**legs, "seethrough": ["footwear"]}, found)
        self.assertEqual((joined[0][0]["name"], "分开" in joined[0][0]["note"]), ("legs", True))
        self.assertIsNone(split.from_model({**legs, "seethrough": ["tail"]}, found))
        self.assertEqual(len(set(seethrough.ORDER)), 28)

    def test_only_its_own_task_is_withdrawn(self):
        class Http:
            def __init__(self, running, pending):
                self.queue, self.posts = {"queue_running": [[0, name] for name in running], "queue_pending": [[0, name] for name in pending]}, []

            def get(self, url, timeout):
                return type("Reply", (), {"json": lambda _: self.queue if url.endswith("/queue") else {}})()

            def post(self, url, json=None, timeout=0):
                self.posts.append((url.rsplit("/", 1)[1], json))

        for running, pending, posts in ((["mine"], ["other"], [("interrupt", None)]), (["other"], ["mine"], [("queue", {"delete": ["mine"]})]), (["other"], [], [])):
            http = Http(running, pending)
            with patch.object(seethrough.time, "sleep", lambda seconds: None), self.assertRaisesRegex(seethrough.SeeThroughError, "已停止"):
                seethrough._follow(http, "mine", lambda: True)
            self.assertEqual(http.posts, posts)
        with patch.object(seethrough.time, "sleep", lambda seconds: None), self.assertRaisesRegex(seethrough.SeeThroughError, "消失了"):
            seethrough._follow(Http([], []), "mine", lambda: False)  # 用户清空了队列，不能一直等下去

    def test_faint_noise_from_the_model_is_removed(self):
        layer = np.zeros((80, 80, 4), np.uint8)
        layer[..., 3] = 12
        layer[20:40, 20:40] = (10, 20, 30, 255)
        layer[60:62, 60:62] = (10, 20, 30, 255)
        cleaned = seethrough.clean(layer)
        self.assertEqual((cleaned[30, 30, 3], cleaned[5, 5, 3], cleaned[61, 61, 3]), (255, 0, 0))


if __name__ == "__main__":
    unittest.main()


class ActionBackend(FakeBackend):
    """工程放在“服务器”上的样子：一个小人，有待机。"""

    def __init__(self, document):
        super().__init__()
        self.document, self.actioned = document, None
        for part in document["character"]["parts"]:
            data = io.BytesIO()
            Image.new("RGBA", tuple(part["rect"][2:]), (200, 10, 10, 255)).save(data, format="PNG")
            self.files[f"project/{part['texture']}"] = data.getvalue()

    def project(self, project_id):
        return {"project_id": project_id, "revision": 4, "base_url": "/uploads/live2d/1/job/project/", "document": json.loads(json.dumps(self.document))}

    def deliver_action(self, job_id, package, report):
        self.actioned = {"package": package, "report": report}
        return "attack"


class ActionTests(BuildCase):
    """给做好的角色加一个动作：工作目录、任务书、只许新增的比对、交付的动作包。"""

    def document(self):
        out = self.root / "made"
        self.make_character(out)
        character = json.loads((out / "character.json").read_text(encoding="utf-8"))
        character["parts"][0]["texture"] = "textures/body-0123456789.png"
        character["source"] = {"width": 240, "height": 320}
        character["panels"] = [{"id": "pose", "label": "姿势", "fields": [["breath", 0]]}]
        idle = json.loads((out / "actions/idle.json").read_text(encoding="utf-8"))
        return {"character": character, "actions": [{"id": "idle", **idle}], "active": "idle"}

    def action_task(self, backend, **more):
        plan = {"name": "挥拳攻击", "id": "attack", "loop": False, "seconds": 1.1, "story": [{"time": "0～0.3 秒", "text": "收拳蓄力"}, {"time": "0.3～0.4 秒", "text": "出拳"}],
                "events": [{"time": 0.38, "name": "hit"}], "images": [], "hints": [], "expressions": [], "poses": [{"id": "punch", "title": "出拳", "ask": "只改画面右边的那条手臂和手：伸直握拳", "use": True}]}
        data = io.BytesIO()
        DRAWINGS["closed"]().save(data, format="PNG")
        backend.files["extras/punch-1.png"] = data.getvalue()
        layers = {"layers": [], "extras": [{"id": "punch", "kind": "pose", "title": "出拳", "file": "extras/punch-1.png", "check": {"ok": True, "why": ""}}]}
        return self.task(backend, kind="action", project_id="l2d_x", name="挥拳攻击", plan=plan, layers=layers, options={"agent": "astra", "wish": "挥拳攻击", **more})

    def attack(self, out, touch_old=False):
        """AI 做的：新动作、一件拳头、一个换拳头的滑块，呼吸的范围放宽。touch_old 时还改了已有的部件。"""
        character = json.loads((out / "character.json").read_text(encoding="utf-8"))
        Image.new("RGBA", (8, 6), (10, 10, 10, 255)).save(out / "textures/fist.png")
        if any(part["id"] == "fist" for part in character["parts"]):  # 接着上一轮改，已经加过了
            character["parts"][0]["z"] = 3 if touch_old else character["parts"][0]["z"]
            (out / "character.json").write_text(json.dumps(character, ensure_ascii=False), encoding="utf-8")
            return
        character["parts"].append({"id": "fist", "label": "拳头", "texture": "textures/fist.png", "rect": [150, 120, 8, 6], "z": 2, "bind": "hip", "mesh": [8, 6], "opacity": ["punchOn", .5, .51]})
        character["controls"]["punchOn"] = {"label": "换拳头", "fields": [{"label": "换拳头", "min": 0, "max": 1, "unit": "比例", "default": 0}]}
        character["controls"]["breath"]["fields"][0]["max"] = 1.5
        character["panels"][0]["fields"].append(["punchOn", 0])
        if touch_old:
            character["parts"][0]["z"] = 3
        (out / "character.json").write_text(json.dumps(character, ensure_ascii=False), encoding="utf-8")
        (out / "actions/attack.json").write_text(json.dumps({"label": "挥拳攻击", "fps": 24, "frames": 26, "loop": False, "channels": {"punchOn": [[0, 0], [8, 1], [26, 0]]}, "events": [[9, "hit"]]}), encoding="utf-8")

    def test_profile_cycles_can_start_mid_stride(self):
        doc = self.document()
        doc["character"]["facing"] = "right"
        task = self.action_task(ActionBackend(doc), wish="走路")
        task.job["plan"].update(name="走路", id="walk", loop=True, seconds=1)
        workdir, *_ = action.prepare(task)
        text = (workdir / "BRIEF.md").read_text(encoding="utf-8")
        self.assertIn("第 0 帧可以是迈开腿的接触姿态", text)
        self.assertIn("travel", text)
        self.assertNotIn("所有通道是 0", text)
        self.assertNotIn("正面战斗的动作", text)
        self.assertNotIn("<!--", text)

    def test_the_action_brief_and_folder_follow_the_project(self):
        backend = ActionBackend(self.document())
        task = self.action_task(backend)
        workdir, run, pictures, target = action.prepare(task)
        text = (workdir / "BRIEF.md").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\{[a-z]+\}")
        for piece in ("「小人」加一个动作「挥拳攻击」", "编号 `attack`", "只播一遍", "1.1 秒左右", "约 26 帧", "第 0.38 秒 `hit`", "`inputs/punch.png`：出拳。只改画面右边", "用户想要的是：挥拳攻击", "--action attack"):
            self.assertIn(piece, text)
        self.assertEqual((target.name, target.label, target.whole), ("attack", "挥拳攻击", False))
        for path in ("out/character.json", "out/actions/idle.json", "out/textures/body-0123456789.png", "inputs/base/actions/idle.json", "inputs/ref.png", "inputs/punch.png", "kit/check.py"):
            self.assertTrue((workdir / path).is_file(), path)
        self.assertTrue((task.folder / "base/character.json").is_file())
        self.assertEqual([path.name for path in pictures], ["ref.png", "punch.png"])
        self.assertEqual(target.problems(workdir / "out"), ["还没有 actions/attack.json"])
        # 编号被占用时换一个；再来一次用的还是这份材料
        again = action.prepare(task)
        self.assertEqual(again[3].name, "attack")
        self.assertEqual(action.free_name("idle", {"idle"}), "idle-2")
        left, top, right, bottom = map(int, action.face_box({"stage": [0, 0, 240, 320], "volumes": {"turn": {"center": [120, 80, 40, 40], "yaw": "faceX"}}}).split(","))
        self.assertTrue(left < 80 < 160 < right and top < 40 < 120 < bottom)

    def test_only_new_things_are_delivered_and_old_ones_must_stay(self):
        backend = ActionBackend(self.document())
        task = self.action_task(backend)
        rounds = []

        def run_codex(session, prompt, pictures, allowance):
            rounds.append(prompt)
            self.attack(session.workdir / "out", touch_old=len(rounds) == 1)
            if len(rounds) == 2:
                character = json.loads((session.workdir / "out/character.json").read_text(encoding="utf-8"))
                character["parts"][0]["z"] = 1
                (session.workdir / "out/character.json").write_text(json.dumps(character, ensure_ascii=False), encoding="utf-8")
            session.run.thread, session.run.reply = "T1", "出拳做好了"

        with patch.object(agents, "run_codex", run_codex):
            action.run(task)
        self.assertEqual(len(rounds), 2)
        self.assertIn("已有的部件被改了或删了：body", rounds[1])
        report = backend.actioned["report"]
        self.assertEqual((report["summary"], report["effort"], set(report["images"])), ("出拳做好了", "max", set(build.PICTURES)))
        with zipfile.ZipFile(io.BytesIO(backend.actioned["package"])) as archive:
            self.assertEqual(sorted(archive.namelist()), ["action.json", "additions.json", "textures/fist.png"])
            made, adds = json.loads(archive.read("action.json")), json.loads(archive.read("additions.json"))
        self.assertEqual((made["id"], made["label"], made["events"]), ("attack", "挥拳攻击", [[9, "hit"]]))
        self.assertEqual([part["id"] for part in adds["parts"]], ["fist"])
        self.assertEqual(adds["controls"], {"punchOn": {"label": "换拳头", "fields": [{"label": "换拳头", "min": 0, "max": 1, "unit": "比例", "default": 0}]}, "breath": {"label": "呼吸", "fields": [{"min": 0, "max": 1.5}]}})
        self.assertEqual(adds["panels"], [{"id": "pose", "label": "姿势", "fields": [["punchOn", 0]]}])
        self.assertNotIn("bones", adds)
        self.assertFalse((task.folder / "run.json").exists())

    def test_changes_to_what_was_there_are_named(self):
        base = self.document()
        character, actions = base["character"], {"idle": {key: value for key, value in base["actions"][0].items() if key != "id"}}
        out = self.root / "out"
        self.make_character(out)
        (out / "character.json").write_text(json.dumps(character, ensure_ascii=False), encoding="utf-8")
        (out / "actions/idle.json").write_text(json.dumps(actions["idle"]), encoding="utf-8")
        self.assertEqual(action.changes(character, actions, out), [])
        broken = json.loads(json.dumps(character))
        broken["controls"]["breath"]["fields"][0]["max"] = .5
        broken["stage"] = [10, 10, 100, 100]
        broken["bones"][0]["at"] = [0, 0]
        (out / "character.json").write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
        (out / "actions/idle.json").write_text(json.dumps({**actions["idle"], "frames": 48}), encoding="utf-8")
        found = " | ".join(action.changes(character, actions, out))
        for piece in ("已有的骨头被改了或删了：hip", "滑块 breath 的范围被收窄了", "stage 只能放大", "actions/idle.json 被改了"):
            self.assertIn(piece, found)

    def test_an_old_part_may_only_gain_a_switch_on_a_new_slider(self):
        base = self.document()
        character, actions = base["character"], {"idle": {key: value for key, value in base["actions"][0].items() if key != "id"}}
        out = self.root / "out"
        self.make_character(out)
        (out / "actions/idle.json").write_text(json.dumps(actions["idle"]), encoding="utf-8")
        field = {"label": "换身体", "min": 0, "max": 1, "unit": "比例", "default": 0}

        def write(binding, new_control=True):
            now = json.loads(json.dumps(character))
            now["parts"][0]["opacity"] = binding
            if new_control:
                now["controls"]["swapBody"] = {"label": "换身体", "fields": [field]}
            (out / "character.json").write_text(json.dumps(now, ensure_ascii=False), encoding="utf-8")
            return now

        now = write(["swapBody", .51, .5])
        self.assertEqual(action.changes(character, actions, out), [])
        self.assertEqual(action.additions_of(character, now)["patches"], [{"id": "body", "opacity": ["swapBody", .51, .5]}])
        for binding, new_control in ((["swapBody", .5, .51], True), (["breath", .51, .5], False)):
            write(binding, new_control)
            self.assertIn("已有的部件被改了或删了：body", " ".join(action.changes(character, actions, out)))  # 静止时会被藏起来，或者用的是旧滑块
