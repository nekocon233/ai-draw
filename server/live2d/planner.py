"""看图列清单：一张角色图要拆成哪些图层、补画哪些被挡住的地方、准备哪些表情和手势、待机演什么。

清单由大模型写，用户在界面里改，制作服务照着画。normalize_plan 对两边来的数据用同一套规则。
"""
import json
import re
from typing import Any, Iterable, Optional

from utils.llm import LanguageModel

# See-through 会拆出的层。-r 是角色自己的右边，也就是画面左边
SEETHROUGH = {
    "wings": ("翅膀", -2), "tail": ("尾巴", -1), "back_hair": ("后发", 0), "legwear": ("腿", 2), "footwear": ("鞋", 2.5), "bottomwear": ("下装", 3), "neck": ("脖子", 4),
    "topwear": ("上衣", 5), "objects": ("手持物", 5.6), "handwear-r": ("左臂", 6), "handwear-l": ("右臂", 6.1), "ears-r": ("左耳", 6.8), "ears-l": ("右耳", 6.8), "face": ("脸", 7), "earwear": ("耳饰", 7.5),
    "nose": ("鼻子", 8), "mouth": ("嘴", 8.1), "eyewhite-r": ("左眼白", 10), "eyewhite-l": ("右眼白", 10), "irides-r": ("左眼珠", 12), "irides-l": ("右眼珠", 12), "eyelash-r": ("左睫毛", 14), "eyelash-l": ("右睫毛", 14),
    "eyebrow-r": ("左眉", 15), "eyebrow-l": ("右眉", 15), "front_hair": ("前发", 16), "headwear": ("头饰", 18), "eyewear": ("眼镜", 19),
}
ENGINES = ("seethrough", "nanobanana")
SPLITS = ("none", "pair", "face")
IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,30}")
MAX_IMAGES = 30
MAX_EXTRAS = 12
EXTRAS = ("hints", "expressions", "poses")  # 在原图上只改一处的图：补画、表情、动作姿势
# 清单有几千字，比其他看图任务慢得多
REPLY_SECONDS = 420

SYSTEM = """你是资深 2D 角色动画师，做过很多 Live2D 级别的立绘拆件。现在要把一张角色立绘做成会动的待机动画，你负责第一步：看图列清单。

后面的流程是：画图模型照清单把每一部分单独画成完整的图层（被挡住的地方补画完整），另外画几张只改一处的补画图、表情图和动作姿势图；然后动画师沿墨线剪成 60～100 个部件，绑骨架、接弹簧、排待机动作。

只输出一个 JSON 对象，不要代码块标记，不要解释。左右一律按画面说，不按角色自己的左右手。全部用简体中文，id 用小写英文。

字段：
- suitable：能不能做。要求单个角色、全身入镜、没有被画面裁掉、%(view)s、背景干净。不满足时为 false。
- problems：给用户看的提醒，没有就是空数组。例如“左脚被画面裁掉了一点，动起来会看到切口”。
- name：2～8 个字的角色称呼。
- character：角色描述，数组，每项一句话，按 头、身体、左臂、右臂、腿、其他 的顺序。写清颜色、形状、各部分在哪里、谁挡住谁，动画师要靠它认出每一处。
- images：要单独画的图层，10～18 张。
- hints：补画图，1～3 张。在原图上只去掉一样东西，露出它后面的东西。
- expressions：只改脸的表情图，3～5 张；动作里用到的小道具也放在这里，最多 1 个。
- poses：动作姿势图，0～2 张。story 里手或手臂要摆出原图没有的样子时（揉眼、捂嘴、挥手、扶帽子、拿起东西），每个手势一张，动画师照着它剪手；用不到手就给空数组。
- parts：动画师最后至少要分开的部件，数组，10～18 项。每项写一个部位怎么分，例如“双马尾左右各 4 件：上段、中段、外侧尖梢、内侧尖梢”，不要一件写一项。总数 50～80 件，头部占一半以上：头发、脸、衣摆、手这些会动的分细；踩在地上的鞋、整块的武器和镜框不用再拆。
- story：待机动作，6～8 拍，总长 10 秒左右。

images 每项：{"id", "title", "draw", "skip", "split", "labels", "hair", "seethrough", "engine", "z"}
- 一张图只画一样东西，或左右成对的同一样东西。凡是会分开动的都要单独一张：动物耳朵、尾巴、翅膀、飘带、披风、武器、腰带和小包、头饰等。不要漏掉画面上任何一块。
- draw 写画什么：形状、颜色、从哪里到哪里，被挡住的部分要“画完整”。skip 写不画什么：把相邻的、容易一起画进来的东西都列上。
- split：成对的写 "pair"，labels 给出画面左边和右边两个名字；脸底写 "face"；其余写 "none"，labels 给一个名字。
- hair：只给头发、动物耳朵、尾巴这类毛发写 true，发束之间露出来的白底会一起抠掉。衣服、脸、道具都写 false，哪怕它们是白色的，否则白色会被当成背景抠掉。
- seethrough：本地拆层模型里对应的类别，可以有几个，没有对应就给空数组。类别只有：back_hair front_hair face neck topwear bottomwear legwear footwear handwear-l handwear-r headwear earwear objects tail wings ears-l ears-r eyewhite-l eyewhite-r irides-l irides-r eyelash-l eyelash-r eyebrow-l eyebrow-r nose mouth eyewear。-r 是画面左边，-l 是画面右边。
- engine：本地拆层模型一次两分半钟就能拆完，眼珠、上睫毛、眉毛、嘴拆得很好，没有被头饰压住的前发也可以，这几样写 "seethrough"。它经常把上衣和裙子、裤子和腿、头发和尾巴粘在一起，会漏掉动物耳朵，也不补画被挡住的部分，所以脸底、后脑头发、衣服、手臂、腿、鞋、头饰、武器、尾巴、飘带都写 "nanobanana"。
- z：前后次序，大的在前。参考：尾巴 -1，后脑头发 0，动物耳朵 0.5，身后的飘带 1，腿 2，裤子或裙子 3，上衣 5，腰带 5.4，武器 5.6，手臂 6，脸 7，围巾 8，眼珠 12，睫毛 14，前发 16，头饰 18。谁挡住谁要以画面为准。

必须有的图：后脑头发（完整一片，被脸和刘海挡住的部分也画上）、前发（刘海、鬓发、呆毛）、脸底（split 为 "face"，draw 里写“%(eyes)s”，skip 里写上虹膜、瞳孔、高光、睫毛、眉毛、嘴）、眼珠（完整的椭圆，包括瞳孔和高光）、上睫毛（眼睛中间留白）、上身躯干（没有手臂，连着一段脖子）、腿（从大腿根到脚）、每条手臂。

hints 每项：{"id", "title", "ask"}，ask 写“只去掉……，露出……”，再列出必须保持不变的东西。有刘海就一定要有一张去掉刘海、鬓发和呆毛的。
expressions 每项：{"id", "title", "ask"}，ask 写“只改……：……”。一定要有自然闭眼（id 为 closed）。其余按 story 的需要挑，例如微笑、吃惊、害羞、打喷嚏，嘴型要各不相同。小道具的 ask 写“只在画面空白处加一个……，完全不碰到角色”。
poses 每项：{"id", "title", "ask"}，画的是动作做到头的那一刻。ask 写“只改画面左边（或右边）的那条手臂和手：……”，写清楚肘怎么弯、手停在哪里、手指什么样子、挡在什么前面、袖口有什么；接着写“原来垂着的那条手臂不要再画，露出它后面的……”；最后写明头的位置和角度、脸、头发、身体、另一条手臂和腿都不动。表情另外有图，这里不要改脸。手指要自然，和动作的力气相配。

story 每项：{"time": "0～2.3 秒", "text": "……"}。这是待机，不是过场动画：动作小而准，脚不离开原地，最后一拍要回到开头。给角色一个符合性格的小情节，用眼睛、耳朵、头、头发、衣服来演；先后顺序是眼睛先动、头跟上、身体最后。开头两拍是安静站着：呼吸、眨眼、头发衣服轻轻飘。"""

EXAMPLE = {
    "suitable": True, "problems": [], "name": "狐耳忍者",
    "character": ["头：灰白色蓬松短发，两只大狐耳（深灰耳尖、粉色内耳、耳根白绒毛），头顶一撮翘起的呆毛，刘海中间一束垂到鼻子上方。额头有一条深灰色护额。金色眼睛半睁，粗黑上睫毛。画面右边露出一只耳朵，挂着红色耳坠。"],
    "images": [
        {"id": "fox_ears", "title": "狐狸耳朵", "draw": "头顶的两只狐狸耳朵：深灰色耳尖、粉红色内耳、耳根处的白色绒毛，耳根一直画到头顶里面", "skip": "头发、刘海、呆毛、脸、围巾、身体和刀", "split": "pair", "labels": ["左狐耳", "右狐耳"], "hair": True, "seethrough": [], "engine": "nanobanana", "z": 0.5},
        {"id": "legs", "title": "腿和靴子", "draw": "两条从大腿根到脚的完整的腿：肤色的腿、小腿上的灰色绑带、深色短靴", "skip": "裤子、上半身、尾巴和刀", "split": "pair", "labels": ["左腿", "右腿"], "hair": False, "seethrough": ["legwear", "footwear"], "engine": "nanobanana", "z": 2},
        {"id": "sword", "title": "武器", "draw": "一把完整的弯刀，包括棕色护手和被手挡住的刀柄；长度、刀尖的位置与原图一样", "skip": "手、手臂和人物", "split": "none", "labels": ["弯刀"], "hair": False, "seethrough": ["objects"], "engine": "nanobanana", "z": 5.6},
        {"id": "face", "title": "脸底", "draw": "完整的脸、额头上的深灰色护额带子、画面右侧的耳朵和红色耳坠，和两只完全空白的纯白色眼睛", "skip": "虹膜、瞳孔、高光、睫毛、眉毛、嘴、头发、狐狸耳朵、围巾和身体", "split": "face", "labels": ["脸、耳朵、护额"], "hair": False, "seethrough": ["face", "ears-l", "earwear", "nose"], "engine": "nanobanana", "z": 7},
    ],
    "hints": [{"id": "no_bangs", "title": "去掉刘海", "ask": "只去掉这个角色的刘海、脸两侧的鬓发和头顶翘起的呆毛，露出完整的额头、完整的护额带子、两条完整的眉毛、两只完整的眼睛（睫毛两端都在）和完整的脸两侧轮廓，头发从发际线往后梳。狐狸耳朵、后脑勺的头发、耳坠、围巾、身体、刀和尾巴都和原图完全一样"}],
    "expressions": [
        {"id": "closed", "title": "自然闭眼", "ask": "只改这个角色的眼睛：两只眼睛自然闭上，变成两条向下弯的粗黑睫毛弧线。眉毛和嘴不变"},
        {"id": "sneeze", "title": "打喷嚏", "ask": "只改这个角色的脸：正在打喷嚏的那一瞬间，两只眼睛用力闭紧，眉毛皱起来，嘴巴张开成一个小椭圆，能看到深红色口腔。头不要转动"},
        {"id": "leaf", "title": "道具：枫叶", "ask": "只在画面右边的空白处加一片小小的橙红色枫叶，粗黑描边，画风和角色一样，大小和角色的一只眼睛差不多，完全不碰到角色"},
    ],
    "poses": [{"id": "rub_nose", "title": "蹭鼻子", "ask": "只改画面右边的那条手臂和手：肘部弯起来，手抬到鼻子下面，手指松松地握着，用手背轻轻蹭鼻尖；手和前臂挡在围巾和脸的前面，袖口的绑带都在。原来垂着的那条手臂不要再画，露出它后面的上衣、腰带和尾巴。头的位置和角度、脸、头发、身体、画面左边的手臂、刀和腿都不动"}],
    "parts": ["狐耳左右各两件：耳廓、耳根绒毛", "围巾一圈、围巾飘带"],
    "story": [{"time": "0～2.3 秒", "text": "装酷站着：两次呼吸，尾巴慢慢扫一下，围巾飘着，眨一次眼"}, {"time": "4.4～5.4 秒", "text": "枫叶落在鼻尖：对眼看它，眉毛一高一低，头轻轻抖两下"}, {"time": "6.8～8 秒", "text": "打完喷嚏，用画面右边的手背蹭一下鼻子，再若无其事地放下来"}],
}


class PlanError(ValueError):
    """清单有问题，文字直接给用户看。"""


def _text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", value).strip()[:limit] if isinstance(value, str) else ""


def _texts(value: Any, limit: int, most: int) -> list[str]:
    items = value if isinstance(value, list) else [value]
    return [text for text in (_text(item, limit) for item in items) if text][:most]


def _identifier(value: Any, taken: set[str], fallback: str) -> str:
    name = re.sub(r"[^a-z0-9_]+", "_", str(value or "").lower()).strip("_")[:28]
    name = name if IDENTIFIER.fullmatch(name) else fallback
    unique, index = name, 2
    while unique in taken:
        unique, index = f"{name}_{index}", index + 1
    taken.add(unique)
    return unique


def _image(value: dict, taken: set[str], draft: bool) -> Optional[dict]:
    draw, title = _text(value.get("draw"), 400), _text(value.get("title"), 30)
    if not draft and not (draw and title):
        return None
    split = value.get("split") if value.get("split") in SPLITS else "none"
    labels = _texts(value.get("labels"), 30, 2)
    if split == "pair" and len(labels) != 2:
        labels = [f"左{title}", f"右{title}"]
    if split != "pair":
        labels = [labels[0] if labels else title or "新图层"]
    classes = [name for name in dict.fromkeys(_texts(value.get("seethrough"), 20, 12)) if name in SEETHROUGH]
    z = value.get("z")
    return {
        "id": _identifier(value.get("id"), taken, "part"), "title": title, "draw": draw, "skip": _text(value.get("skip"), 400), "split": split, "labels": labels,
        "hair": bool(value.get("hair")), "seethrough": classes,
        # 没有对应类别的，本地模型拆不出来
        "engine": value["engine"] if value.get("engine") in ENGINES and classes else "nanobanana",
        "z": round(float(z), 3) if isinstance(z, (int, float)) and not isinstance(z, bool) and abs(z) < 1000 else float(SEETHROUGH[classes[0]][1] if classes else 5),
        "use": value.get("use") is not False,
    }


def normalize_plan(data: Any, draft: bool = False) -> dict:
    """整理清单：缺的补上，多余的丢掉，长度和数量收在范围内。大模型写的和用户改过的都走这里。

    draft 用在用户边改边存的时候：刚加的、还没写内容的也留着，开始画之前由 missing_text 检查。
    """
    if not isinstance(data, dict):
        raise PlanError("清单格式不对")
    taken: set[str] = set()
    images = [item for item in (_image(value, taken, draft) for value in data.get("images") or [] if isinstance(value, dict)) if item][:MAX_IMAGES]
    if not images:
        raise PlanError("清单里至少要有一张图层")

    def extras(key: str, fallback: str) -> list[dict]:
        result = []
        for value in (data.get(key) or [])[:MAX_EXTRAS] if isinstance(data.get(key), list) else []:
            ask, title = (_text(value.get("ask"), 500), _text(value.get("title"), 30)) if isinstance(value, dict) else ("", "")
            if (ask and title) or (draft and isinstance(value, dict)):
                result.append({"id": _identifier(value.get("id"), taken, fallback), "title": title, "ask": ask, "use": value.get("use") is not False})
        return result

    story = [{"time": _text(beat.get("time"), 24), "text": _text(beat.get("text"), 400)} for beat in data.get("story") or [] if isinstance(beat, dict) and (draft or _text(beat.get("text"), 400))][:14]
    return {
        "suitable": data.get("suitable") is not False, "problems": _texts(data.get("problems") or [], 160, 8), "name": _text(data.get("name"), 20),
        "character": _texts(data.get("character") or [], 500, 14), "images": images, "hints": extras("hints", "hint"), "expressions": extras("expressions", "expression"), "poses": extras("poses", "pose"),
        "parts": _texts(data.get("parts") or [], 240, 90), "story": story,
    }


def missing_text(plan: dict) -> Optional[str]:
    """要画、但还没写清楚画什么的第一张。"""
    for item in [*plan["images"], *(item for key in EXTRAS for item in plan.get(key) or [])]:
        if item["use"] and not (item["title"] and item.get("draw", item.get("ask"))):
            return f"“{item['title'] or '没有名字的一张'}”还没写要画什么"
    return None


def parse_reply(text: str) -> dict:
    """大模型偶尔会带上代码块标记或前后说明，取出其中的 JSON 对象。"""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise PlanError("没有列出清单，请再试一次")
    try:
        return normalize_plan(json.loads(text[start:end + 1]))
    except (ValueError, RecursionError) as error:
        raise PlanError("清单没有写完整，请再试一次") from error


# 横版游戏用的正侧面角色：之后要加走、跑、跳，四肢分近侧、远侧，被挡住的地方都要画完整
SIDE_NOTE = """这张是正侧面、朝画面右边的角色，要做成横版游戏里能走、跑、跳的角色。清单照下面改，和上面的要求不一致时以这里为准：
- 正侧面本身不算不能做，suitable 不因为这个写 false。
- 正侧面只看得见一只眼睛：脸底的 draw 写“看得见的那一只眼睛完全空白、纯白色”，不要写两只，也不画远侧的眼睛；眼珠、睫毛、眉毛和表情都只管这一只。
- 近侧和远侧的手臂、腿都单独一张图，split 写 "none"，不要用 "pair"：它们前后叠在一起，按画面左右分不开。名字写“近侧的腿”“远侧的腿”“近侧的手臂”“远侧的手臂”，title 也这样写。
- 每条腿从大腿根画到鞋：被裙子、衣摆和另一条腿挡住的部分都要画完整，大腿要画到裙子里面的大腿根。每条手臂从肩画到手，被身体挡住的部分也画完整。远侧的腿和手臂 z 比身体小，近侧手臂在躯干前，近侧腿在远侧腿前、裙摆或衣摆后。
- 裙子（或下摆）单独一张，裙子里面的暗色内侧也画上：抬腿时会露出来。
- hints 里要有一张“去掉近侧的手臂，露出身体侧面和腋下”的；有刘海时照常要一张去掉刘海的。
- parts 里写清：每条腿分大腿、小腿（连袜子）、脚三件；每条手臂分上臂、前臂（连袖口）、手三件；裙子按前、后分片。
- story 是侧面的待机：站在原地呼吸、眨眼、看看前后，重心可以轻轻前后换一下，脚不离开地面，最后一拍回到开头。走、跑、跳之后另外加，这里不要写。"""


def make_plan(image: str, wish: str = "", model: Optional[LanguageModel] = None, view: str = "front") -> dict:
    """image 是 data URL。wish 是用户对动作的要求。view 为 side 时是横版游戏用的正侧面角色。"""
    side = view == "side"
    system = SYSTEM % {
        "view": "朝右的正侧面" if side else "正面或四分之三侧面",
        "eyes": "看得见的那一只眼睛完全空白、纯白色" if side else "两只完全空白的纯白色眼睛",
    }
    example = EXAMPLE
    if side:
        system += "\n\n" + SIDE_NOTE
        # 正面示例的成对拆腿和双眼会误导侧面拆层，保留相同的 JSON 结构。
        example = {
            **EXAMPLE,
            "images": [{**EXAMPLE["images"][-1], "draw": "完整的侧脸和近侧耳朵，看得见的那一只眼睛完全空白、纯白色"}],
            "hints": [{"id": "no_arm", "title": "去掉近侧的手臂", "ask": "只去掉近侧的手臂，露出身体侧面和腋下，其余不变"}],
            "expressions": [{"id": "closed", "title": "自然闭眼", "ask": "只改可见的那只眼睛，闭合成一条睫毛弧线"}],
            "poses": [], "parts": ["近侧的腿分大腿、小腿和脚"], "story": EXAMPLE["story"][:1],
        }
    ask = f"输出格式示例（另一个角色，内容有删节）：\n{json.dumps(example, ensure_ascii=False)}\n\n请为附图里的角色写一份完整的清单。"
    if wish.strip():
        ask += f"\n\n用户对待机动作的要求，story、expressions 和 poses 要照着来：{wish.strip()[:600]}"
    model = model or LanguageModel()
    last: Optional[Exception] = None
    for _ in range(2):
        try:
            return parse_reply(model.complete(ask, system=system, images=[image], timeout=REPLY_SECONDS, reasoning_effort="low"))
        except PlanError as error:
            last = error
    raise last or PlanError("没有列出清单")


def describe(items: Iterable[dict]) -> str:
    return "、".join(item["title"] for item in items)


# ------------------------------------------------------------------ 给做好的角色加一个动作
ACTION_SYSTEM = """你是资深 2D 角色动画师，做过很多 Live2D 级别的角色动作。这个角色已经做好了：原画剪成了几十个部件，绑好了骨架和弹簧，有一段待机。现在要给它加一个新动作，你负责第一步：看图写分镜。

后面的流程是：画图模型照你的单子画几张只改一处的姿势图或表情图（和原图逐像素对齐），用户看过以后，动画师用现有的部件、骨架和滑块排出这个动作；姿势图里的手和手臂会剪成新的部件，在动作里换上去。部件和骨架不会重做，所以动作要在现有的滑块范围附近演得出来。

只输出一个 JSON 对象，不要代码块标记，不要解释。左右一律按画面说，不按角色自己的左右手。全部用简体中文，id 用小写英文。

字段：
- suitable：能不能做。动作要在%(view)s就能演：不需要转身、走出画面、躺倒在地、换衣服。做不了时为 false，problems 里说为什么、可以怎么改。
- problems：给用户看的提醒，没有就是空数组。例如“原图双手抱胸，出拳前要先把手放下来，会慢一点”。
- name：动作名，2～6 个字，例如“挥剑攻击”。
- id：动作编号，小写英文，游戏代码里用，例如 attack、hit、victory、cast、down、nod、shake。
- loop：只播一遍的动作（攻击、受击、施法、倒下、胜利、点头、摇头）写 false；会一直重复的（走路、蓄力的循环）写 true。
- seconds：总长，秒。参考：攻击 0.8～1.4，受击 0.5～0.9，施法 1.5～2.5，胜利 1.5～3，倒下 1～1.8，点头摇头 0.8～1.5。
- story：分镜，3～7 拍，每拍 {"time": "0～0.2 秒", "text": "……"}。战斗动作要清楚有力：预备（往反方向收一下）→ 出手（2～4 帧到位）→ 停住（命中那一刻）→ 余势和回收。写清楚眼睛、头、身体、手臂、头发和衣服谁先谁后、往哪边、动多大。不循环的动作最后一拍回到起始姿势附近，游戏会接着播待机；倒下这类可以停在结束的样子。
- events：游戏要用的时刻，[{"time": 0.36, "name": "hit"}]，time 是秒。攻击写命中的那一刻 hit，施法写放出法术的那一刻 cast，脚落地写 step；没有就是空数组。
- poses：动作姿势图，0～2 张。手或手臂要摆出原图没有的样子时（握拳出拳、举剑、举手欢呼、捂住伤口），每个手势一张；只靠转头、弯腰、表情就能演的给空数组。
- expressions：表情图，0～2 张。动作要的表情在原图的五官上做不出来时才要（例如咬牙怒吼、痛得紧闭双眼张大嘴）；眨眼、闭眼、微笑、皱眉现成的滑块就能做，不要画。

poses 每项：{"id", "title", "ask"}，画的是动作最用力的那一刻。ask 写“只改画面左边（或右边）的那条手臂和手：……”，写清楚肘怎么弯、手停在哪里、手指什么样子、挡在什么前面、手里的东西怎么拿；接着写“原来那条手臂不要再画，露出它后面的……”；最后写明头的位置和角度、脸、头发、身体、另一条手臂和腿都不动。两条手臂都要变时写两张，一张只改一条。手指要自然，和动作的力气相配。
expressions 每项：{"id", "title", "ask"}，ask 写“只改这个角色的脸：……”，最后写明头的位置和角度、头发、身体都不动。"""

ACTION_EXAMPLE = {
    "suitable": True, "problems": [], "name": "挥拳攻击", "id": "attack", "loop": False, "seconds": 1.1,
    "story": [
        {"time": "0～0.25 秒", "text": "预备：眼睛先眯起来盯住前方，头微微低下，身体往画面左边收、重心下沉，右手握拳往后拉"},
        {"time": "0.25～0.38 秒", "text": "出拳：胯和胸先往画面右边转，右臂 3 帧内向前伸直，头跟着前探，后脑的头发和裙摆被甩在后面"},
        {"time": "0.38～0.6 秒", "text": "停住：拳头停在最远处，身体前倾，头发和衣角继续往前甩，再弹回来"},
        {"time": "0.6～1.1 秒", "text": "收回：手臂慢慢收回垂下，身体回正，表情放松，回到待机开头的样子"},
    ],
    "events": [{"time": 0.38, "name": "hit"}],
    "poses": [{"id": "punch", "title": "向前出拳", "ask": "只改画面右边的那条手臂和手：手臂向画面右前方伸直，肘几乎不弯，手握成拳，拳面朝前，大拇指压在食指和中指上，袖口和手腕都在；拳头停在胸口的高度，挡在身体的前面。原来垂着的那条手臂不要再画，露出它后面的上衣侧面和裙子。头的位置和角度、脸、头发、身体、画面左边的手臂和腿都不动"}],
    "expressions": [],
}
ACTION_SECONDS = (0.3, 20.0)
MAX_ACTION_EXTRAS = 3


def action_rig(document: dict) -> str:
    """给写分镜的人看的角色现状：滑块和范围、已有的动作。太长时截断。"""
    character = document.get("character") or {}
    lines = []
    for name, control in (character.get("controls") or {}).items():
        fields = control.get("fields") or []
        if control.get("dynamicOnly") or not fields:
            continue
        unit = lambda field: "" if field.get("unit") in (None, "比例") else field["unit"]
        ranges = "、".join(f"{field.get('label') or index}{field.get('min')}～{field.get('max')}{unit(field)}" for index, field in enumerate(fields))
        lines.append(f"- {name}「{control.get('label') or name}」：{ranges}")
    actions = [f"{action.get('label') or action.get('id')}（{action.get('frames', 0) / max(1, action.get('fps') or 24):.1f} 秒，{'循环' if action.get('loop') is not False else '播一遍'}）" for action in document.get("actions") or []]
    text = "现在的滑块（通道编号「名字」：范围）：\n" + "\n".join(lines[:90]) + "\n\n已有的动作：" + ("、".join(actions) or "没有")
    return text[:6000]


def normalize_action_plan(data: Any, draft: bool = False) -> dict:
    """整理动作的分镜，大模型写的和用户改过的都走这里。images、hints 留空，和清单的结构一致，画图那一步照常能用。"""
    if not isinstance(data, dict):
        raise PlanError("分镜格式不对")
    taken: set[str] = set()

    def extras(key: str, fallback: str) -> list[dict]:
        result = []
        for value in (data.get(key) or [])[:MAX_ACTION_EXTRAS] if isinstance(data.get(key), list) else []:
            ask, title = (_text(value.get("ask"), 500), _text(value.get("title"), 30)) if isinstance(value, dict) else ("", "")
            if (ask and title) or (draft and isinstance(value, dict)):
                result.append({"id": _identifier(value.get("id"), taken, fallback), "title": title, "ask": ask, "use": value.get("use") is not False})
        return result

    number = lambda value, low, high, fallback: min(high, max(low, float(value))) if isinstance(value, (int, float)) and not isinstance(value, bool) and value == value else fallback
    seconds = round(number(data.get("seconds"), *ACTION_SECONDS, 1.2), 2)
    events = []
    for value in data.get("events") or [] if isinstance(data.get("events"), list) else []:
        name = _text(value.get("name"), 40) if isinstance(value, dict) else ""
        if name and len(events) < 12:
            events.append({"time": round(number(value.get("time"), 0, seconds, 0), 2), "name": name})
    action_id = re.sub(r"[^a-z0-9_-]+", "_", str(data.get("id") or "").lower()).strip("_-")[:40]
    story = [{"time": _text(beat.get("time"), 24), "text": _text(beat.get("text"), 400)} for beat in data.get("story") or [] if isinstance(beat, dict) and (draft or _text(beat.get("text"), 400))][:10]
    return {
        "suitable": data.get("suitable") is not False, "problems": _texts(data.get("problems") or [], 160, 8), "name": _text(data.get("name"), 20),
        "id": action_id if re.fullmatch(r"[a-z][a-z0-9_-]{0,39}", action_id) else "action", "loop": data.get("loop") is True, "seconds": seconds,
        "story": story, "events": events, "images": [], "hints": [], "expressions": extras("expressions", "expression"), "poses": extras("poses", "pose"),
    }


def parse_action_reply(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise PlanError("没有写出分镜，请再试一次")
    try:
        plan = normalize_action_plan(json.loads(text[start:end + 1]))
    except (ValueError, RecursionError) as error:
        raise PlanError("分镜没有写完整，请再试一次") from error
    if not plan["story"]:
        raise PlanError("分镜是空的，请再试一次")
    return plan


# 横版游戏用的侧面角色：走、跑是原地循环，跳的高度由游戏给
SIDE_ACTION_NOTE = """这个角色是横版游戏用的正侧面角色，朝画面右边。游戏负责左右移动、转身（水平翻转）和跳起的高度，动作都在原地做：
- 侧面演、原地走跑跳都算能做，suitable 不因为这个写 false。
- 走、跑：loop 写 true，原地循环，身体不往前走。一圈两步，左右脚交替：支撑脚踩在地上匀速往后挪，另一只脚抬起来往前迈。seconds：走 0.9～1.1，跑 0.55～0.7。分镜写清接触、下沉、过渡、腾起（跑才有两脚离地）几个阶段，手臂和同侧的腿反向摆（近侧腿前迈时近侧臂向后、远侧臂向前）；跑的时候身体前倾、弯肘。
- 跳：loop 写 false，下蹲蓄力 → 蹬地 → 空中收腿 → 落地缓冲 → 站回原样。events 写 takeoff（脚蹬离地面那一刻）和 land（脚碰到地面那一刻），两个之间留 0.4～0.6 秒，游戏在这段时间里把角色抬起来再落下，所以身体本身不要整体升高。
- 肢体按离镜头的远近说“近侧”“远侧”，不说左右。
- 腿和手臂都能弯，一般不需要姿势图。"""


def make_action_plan(image: str, rig: str, wish: str, model: Optional[LanguageModel] = None, side: bool = False) -> dict:
    """image 是原图的 data URL，rig 是 action_rig() 写的角色现状，wish 是用户想要的动作。side 为 True 时是横版游戏的侧面角色。"""
    system = ACTION_SYSTEM % {"view": "正侧面" if side else "正面或四分之三侧面"}
    if side:
        system += "\n\n" + SIDE_ACTION_NOTE
    ask = (f"输出格式示例（另一个角色）：\n{json.dumps(ACTION_EXAMPLE, ensure_ascii=False)}\n\n{rig}\n\n"
           + f"用户想要的动作：{wish.strip()[:600] or '一个符合角色性格的攻击动作'}\n\n请看附图里的角色，写这个动作的分镜。")
    model = model or LanguageModel()
    last: Optional[Exception] = None
    for _ in range(2):
        try:
            return parse_action_reply(model.complete(ask, system=system, images=[image], timeout=REPLY_SECONDS, reasoning_effort="low"))
        except PlanError as error:
            last = error
    raise last or PlanError("没有写出分镜")
