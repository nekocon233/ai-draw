"""检查数据格式，并把 character.json、动作和贴图打包成两个能直接打开的网页：idle.html（播放）和 rest.html（静止，应该和原图一样）。

用法：python kit/pack.py <成品目录> [--action idle]
引擎固定用 kit/engine.js，不要改它。
"""
import argparse
import base64
import html
import json
import sys
from pathlib import Path

KIT = Path(__file__).resolve().parent
sys.path.insert(0, str(KIT))
import schema  # noqa: E402

PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{title}</title>
<style>html,body{{height:100%;margin:0;display:grid;place-items:center;overflow:hidden}}#stage{{width:min(100vw,{ratio:.4f}vh);height:auto;display:block}}</style>
<canvas id="stage"></canvas><script>{engine}</script><script>
MeshPlayer.create(document.getElementById('stage'),{character},{action},{sources}).then(player=>{{window.__player=player;window.__ready=true}});
</script></html>"""


def dump(value) -> str:
    """放进网页脚本里的数据。尖括号全部转义，数据里写什么都变不成标签。"""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def pack(out: Path, action_name: str = "idle") -> list[str]:
    """返回数据问题；没有问题时写好两个网页。"""
    problems, notes = schema.check_folder(out)
    print("\n".join([*problems, *(f"提醒　{note}" for note in notes)] or ["格式正确"]))
    if problems:
        return problems
    character = json.loads((out / "character.json").read_text(encoding="utf-8"))
    action = json.loads((out / f"actions/{action_name}.json").read_text(encoding="utf-8"))
    engine = (KIT / "engine.js").read_text(encoding="utf-8")
    sources = {part["texture"]: "data:image/png;base64," + base64.b64encode((out / part["texture"]).read_bytes()).decode("ascii") for part in character["parts"]}
    _, _, width, height = character["stage"]
    for name, clip in (("idle", action), ("rest", {"fps": 24, "frames": 1, "channels": {}})):
        page = PAGE.format(title=html.escape(str(character.get("name") or "角色")), ratio=width / height * 100, engine=engine, character=dump(character), action=dump(clip), sources=dump(sources))
        (out / f"{name}.html").write_text(page, encoding="utf-8")
        print(f"{name}.html {len(page) // 1024} KB")
    return []


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out")
    parser.add_argument("--action", default="idle")
    args = parser.parse_args()
    sys.exit(1 if pack(Path(args.out), args.action) else 0)
