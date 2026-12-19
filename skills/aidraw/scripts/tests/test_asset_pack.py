"""asset_pack: registration keeps the pack's layout; the spec drives delivery checks."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import asset_pack  # noqa: E402

PACK = {
    "characters": {"files": [{"url": "assets/characters/heroine.png", "type": "image", "key": "heroine"}]},
    "audio": {"files": [{"type": "audio", "key": "step", "url": ["assets/audio/step.ogg"]}]},
    "meta": {"app": "Phaser Editor 2D - Asset Pack Editor", "version": 2},
}


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = asset_pack.main([str(item) for item in argv])
    return code, json.loads(out.getvalue())


class AssetPackTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        (self.root / "public/assets/characters").mkdir(parents=True)
        Image.new("RGBA", (151, 340)).save(self.root / "public/assets/characters/heroine.png")
        self.pack = self.root / "public/assets/asset-pack.json"
        self.pack.write_text(json.dumps(PACK, indent=4))
        self.spec = self.root / "art/spec.json"

    def test_register_updates_in_place_adds_new_keys_and_keeps_meta_last(self):
        code, result = run("register", self.pack, "--key", "heroine", "--url", "assets/characters/heroine.png")
        self.assertEqual((code, result["action"]), (0, "updated"))
        code, result = run("register", self.pack, "--key", "heroine_walk", "--url", "assets/characters/heroine_walk.png",
                           "--type", "spritesheet", "--frame-width", "160", "--frame-height", "340", "--section", "characters")
        self.assertEqual(result["action"], "added")
        pack = json.loads(self.pack.read_text())
        self.assertEqual(list(pack), ["characters", "audio", "meta"])
        self.assertEqual(pack["characters"]["files"][1]["frameConfig"], {"frameWidth": 160, "frameHeight": 340})
        self.assertTrue(self.pack.read_text().startswith('{\n    "characters"'))

    def test_spec_init_set_and_check(self):
        code, result = run("spec-init", "--pack", self.pack, "--root", self.root / "public", "--project", "demo", "-o", self.spec)
        self.assertEqual((code, result["count"]), (0, 1))
        spec = json.loads(self.spec.read_text())
        self.assertEqual(spec["assets"]["heroine"]["size"], {"w": 151, "h": 340})
        self.assertEqual(run("spec-set", self.spec, "heroine", "status=final", 'size={"w":"auto","h":340}')[0], 0)
        self.assertEqual(run("spec-set", self.spec, "heroine", "status=done")[0], 1)
        code, result = run("check", "--spec", self.spec, "--root", "/", "--pack", self.pack)
        self.assertEqual(code, 0, result)
        Image.new("RGB", (151, 300)).save(self.root / "public/assets/characters/heroine.png")
        code, result = run("check", "--spec", self.spec, "--root", "/", "--pack", self.pack, "heroine")
        self.assertEqual(code, 1)
        self.assertEqual(len(result["results"][0]["problems"]), 2)
        run("spec-init", "--pack", self.pack, "--root", self.root / "public", "--project", "demo", "-o", self.spec)
        self.assertEqual(json.loads(self.spec.read_text())["assets"]["heroine"]["status"], "final", "re-running keeps annotations")

    def test_check_animation_counts_frames_blank_cells_and_end_frame(self):
        sheet = Image.new("RGBA", (3 * 20, 2 * 30), (0, 0, 0, 0))
        for index in range(5):  # 3 × 2 cells, the sixth is blank
            sheet.paste((200, 0, 0, 255), ((index % 3) * 20 + 5, (index // 3) * 30 + 5, (index % 3) * 20 + 15, (index // 3) * 30 + 25))
        sheet.save(self.root / "public/assets/characters/heroine_idle.png")
        run("register", self.pack, "--key", "heroine_idle", "--url", "assets/characters/heroine_idle.png", "--type", "spritesheet",
            "--frame-width", "20", "--frame-height", "30", "--section", "characters")
        self.spec.parent.mkdir(parents=True, exist_ok=True)
        self.spec.write_text(json.dumps({"version": 1, "assets": {"heroine_idle": {
            "path": str(self.root / "public/assets/characters/heroine_idle.png"), "kind": "animation",
            "size": {"w": 20, "h": 30}, "frames": 5, "alpha": True, "status": "generated"}}}))
        code, result = run("check", "--spec", self.spec, "--pack", self.pack, "heroine_idle")
        self.assertEqual(code, 1, "the blank sixth cell would play as a frame")
        self.assertEqual(result["results"][0]["blank_cells"], [5])
        self.assertIn("endFrame 应为 4", result["results"][0]["problems"][0])
        run("register", self.pack, "--key", "heroine_idle", "--url", "assets/characters/heroine_idle.png", "--type", "spritesheet",
            "--frame-width", "20", "--frame-height", "30", "--end-frame", "4")
        code, result = run("check", "--spec", self.spec, "--pack", self.pack, "heroine_idle")
        self.assertEqual(code, 0, result)
        spec = json.loads(self.spec.read_text())
        spec["assets"]["heroine_idle"]["frames"] = 6
        self.spec.write_text(json.dumps(spec))
        code, result = run("check", "--spec", self.spec, "--pack", self.pack, "heroine_idle")
        self.assertEqual(code, 1)
        self.assertTrue(any("第 5 格是空的" in problem for problem in result["results"][0]["problems"]))


class Live2DCheckTests(unittest.TestCase):
    """Live2D Studio 角色：<key>.json、同名图集和缩略图，asset pack 里登记为 live2d。"""
    setUp = AssetPackTests.setUp  # 借用同一套临时目录，不继承 AssetPackTests 的测试

    def write_character(self, frames=None, thumb=True):
        folder = self.root / "public/assets/live2d/mage"
        folder.mkdir(parents=True)
        data = {"format": "ai-draw-live2d", "default": "idle", "actions": {"idle": {}}, "character": {"parts": [{}, {}]},
                "atlas": {"frames": frames or {"textures/a.png": [0, 0, 30, 40]}}}
        (folder / "mage.json").write_text(json.dumps(data))
        Image.new("RGBA", (64, 64)).save(folder / "mage.png")
        if thumb:
            Image.new("RGBA", (16, 16)).save(folder / "mage.thumb.png")
        self.spec.parent.mkdir(parents=True, exist_ok=True)
        self.spec.write_text(json.dumps({"version": 1, "assets": {"mage": {"path": "public/assets/live2d/mage/mage.json", "kind": "live2d", "status": "generated"}}}))

    def test_a_registered_character_passes(self):
        self.write_character()
        code, result = run("register", self.pack, "--key", "mage", "--url", "assets/live2d/mage/mage.json", "--type", "live2d")
        self.assertEqual((code, result["entry"]), (0, {"url": "assets/live2d/mage/mage.json", "type": "live2d", "key": "mage"}))
        code, result = run("check", "--spec", self.spec, "--root", self.root, "--pack", self.pack, "mage")
        self.assertEqual(code, 0, result)
        self.assertEqual((result["results"][0]["actions"], result["results"][0]["parts"]), (["idle"], 2))

    def test_spec_init_includes_live2d_and_keeps_delivery_records(self):
        self.write_character()
        run("register", self.pack, "--key", "mage", "--url", "assets/live2d/mage/mage.json", "--type", "live2d")
        fresh = self.root / "art/new.json"
        args = ("spec-init", "--pack", self.pack, "--root", self.root / "public", "--project", "demo", "-o", fresh)
        self.assertEqual(run(*args)[1]["count"], 2)
        self.assertEqual(json.loads(fresh.read_text())["assets"]["mage"]["kind"], "live2d")
        run("spec-set", fresh, "mage", "status=final", 'source={"revision":9}')
        run(*args)
        mage = json.loads(fresh.read_text())["assets"]["mage"]
        self.assertEqual((mage["status"], mage["source"]), ("final", {"revision": 9}))

    def test_check_uses_both_views_of_the_shared_atlas(self):
        self.write_character()
        run("register", self.pack, "--key", "mage", "--url", "assets/live2d/mage/mage.json", "--type", "live2d")
        path = self.root / "public/assets/live2d/mage/mage.json"
        data = json.loads(path.read_text())
        data["character"]["parts"] = [{"texture": "textures/a.png"}]
        data["alternate"] = {"default": "run", "actions": {"run": {}},
                             "character": {"facing": "right", "parts": [{"texture": "side/textures/a.png"}]}}
        path.write_text(json.dumps(data))
        args = ("check", "--spec", self.spec, "--root", self.root, "--pack", self.pack, "mage")
        self.assertEqual(run(*args)[0], 1)
        data["atlas"]["frames"]["side/textures/a.png"] = [32, 0, 30, 40]
        path.write_text(json.dumps(data))
        code, check = run(*args)
        self.assertEqual(code, 0, check)
        self.assertEqual(check["results"][0]["views"]["side"]["actions"], ["run"])
        self.assertEqual(check["results"][0]["parts"], 2)

    def test_missing_files_outside_frames_and_wrong_type_are_reported(self):
        self.write_character(frames={"textures/a.png": [40, 40, 30, 40]}, thumb=False)
        run("register", self.pack, "--key", "mage", "--url", "assets/live2d/mage/mage.json")
        code, result = run("check", "--spec", self.spec, "--root", self.root, "--pack", self.pack, "mage")
        problems = " / ".join(result["results"][0]["problems"])
        self.assertNotEqual(code, 0)
        for expected in ("缺少缩略图", "装不下 1 张", "应为 live2d"):
            self.assertIn(expected, problems)


if __name__ == "__main__":
    unittest.main()
