#!/usr/bin/env python3
"""
Instagramの投稿案（5枚のカルーセルとキャプション）を作り、ig-queue ブランチに置く（2026-12-08〜）

元にするのは、GBPへ出す確認済みの投稿案（gbp-queue ブランチ）。効果をうたう言い方を外した後の文なので、
自動生成の記事をそのまま使うより安全。投稿日（木曜）の前日のGBPの案を使い、無ければ直前7日の案から選ぶ。

1枚の作り方（藤さんと決めたA案・2026-11-18／12-03）:
    1. Claude が4枚分の文（見出し・項目）と、絵の場面と、キャプションの本文を書く
    2. gpt-image-2 が、藤さんの見本を手本に、文字も含めて1枚ずつ描く
    3. よつめちゃんは描かせず、いただいた画像を重ねる（顔や持ち物の形を毎回同じにするため）
    4. Claude が出来上がりの文字を読み取り、書いたとおりか・よつめちゃんが文字に重なっていないかを確かめる。
       通らなければ描き直す（3回まで）。それでも通らなければ、案を置かずに止めて知らせる
    5枚目は藤さんの見本の店舗紹介をそのまま使う

ig-queue ブランチの形（1投稿＝1フォルダ）:
    YYYY-MM-DD/1.jpg … 5.jpg   1080×1350。Instagramには raw.githubusercontent.com の公開URLで渡す
    YYYY-MM-DD/caption.txt
    YYYY-MM-DD/meta.json        元にしたGBPの案・各枚の文・描き直しの回数

Usage:
    python tools/ig_make.py --gbp <gbp-queueの場所> --queue <ig-queueの場所> [--date YYYY-MM-DD] [--out DIR] [--notify]
    --date を省くと、次の木曜（今日が木曜なら来週）。--out を付けると queue には置かず、そこに書くだけ
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import os
import re
import sys
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import anthropic
from openai import OpenAI
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).parent))
from notify import notify  # noqa: E402

JST = timezone(timedelta(hours=9))
ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "references" / "ig"
W, H = 1080, 1350
CLAUDE_MODEL = "claude-sonnet-5"
CLAUDE_MAX_TOKENS = 64000
IMAGE_MODEL = "gpt-image-2"
TRIES = 3
REJECTED = Path("rejected")
REPO = os.environ.get("GITHUB_REPOSITORY", "Rplus-shop/eyecare-labo")

# GBPと同じ禁止語（Mac側の gbp-batch-check.py と合わせる）
BANNED = (
    "本来のピント", "ピント調節力", "取り戻す", "引き出す", "驚かれる", "喜びの声",
    "改善します", "治ります", "回復します", "血流を促す", "コリ", "血流改善",
    "改善", "治る", "治す", "効く", "効果", "解消", "回復", "視力が上が", "視力アップ",
)
DISCLAIMER = "※当店は医療機関ではありません。眼の痛みや見え方の異常、長く続く症状などがある場合は、眼科へご相談ください😌"
HASHTAGS = "#アイケアLaBo四ツ谷店 #眼の整体 #目の疲れ #アイケア #四ツ谷"
SLIDE4_LEAD = "アイケアLaBo四ツ谷店では、"
SLIDE4_MESSAGE = ["眼まわりや首・肩にアプローチする", "「眼の整体」をご用意しています"]

# よつめちゃんを置く候補（1080×1350 の座標。左上と高さ）。上から順に試す
MASCOT_SPOTS = {
    "check":    [(735, 470, 320), (60, 470, 300), (790, 1000, 240)],
    "message":  [(735, 460, 320), (60, 460, 300)],  # 見出しの横は文字に近いので候補にしない（12/8 試験で見出しに接した）
    # 右下は「続きを見る→」と3つ目の項目、右上は項目の囲みに必ずかかるので候補にしない（12/22 に3回続けて止まった）
    "numbered": [(60, 1000, 240), (50, 1050, 200), (300, 1050, 200)],
}

claude = anthropic.Anthropic()
openai_client = OpenAI()


# ---------- 1. 元の案を選ぶ ----------

def next_thursday(today: date) -> date:
    days = (3 - today.weekday()) % 7 or 7
    return today + timedelta(days=days)


def used_stems(queue: Path) -> set[str]:
    out = set()
    for meta in queue.glob("*/meta.json"):
        try:
            out.add(json.loads(meta.read_text(encoding="utf-8"))["source"]["stem"])
        except (ValueError, KeyError):
            pass
    return out


def pick_source(gbp: Path, day: date, used: set[str]) -> dict:
    """前日（水曜）のGBPの案。無ければ直前7日で、まだInstagramに使っていない案（新しい順）"""
    for back in [1, 2, 3, 4, 5, 6, 7]:
        p = gbp / f"{(day - timedelta(days=back)).isoformat()}.json"
        if p.exists():
            item = json.loads(p.read_text(encoding="utf-8"))
            if item["stem"] not in used:
                return item
    raise RuntimeError(f"{day} の元にするGBPの案が、直前7日の gbp-queue にありません")


# ---------- 2. 文を書く ----------

PLAN_PROMPT = """あなたはアイケアLaBo四ツ谷店（眼の整体のサロン）のInstagram担当です。
下のGoogleビジネスプロフィール用の投稿文を元に、Instagramのカルーセル（1〜4枚目）の文と、キャプションの本文を書いてください。

# 守ること
- 元の投稿文に書いてある事実だけを使う。新しい効能・数字・医学的な説明を足さない
- 施術の効果をうたわない（「改善」「治る」「効く」「効果」「解消」「回復」「視力が上がる」などは使わない）
- 1〜3枚目は眼のセルフケア・生活の話。お店の宣伝は4枚目だけ
- 画像に入る文は短く。指定の字数を超えない（全角で数える）

# 4枚の形（この順で固定）
1枚目 layout="check"：読む人が「あるある」と思う場面。見出し2行（各13字以内・1行目は季節や場面、2行目は問いかけ）と、チェック項目3つ（各13字以内）
2枚目 layout="message"：仕組みの説明。見出し2行（各15字以内）と、囲みの前置き1行（12字以内）と、囲みの本文2行（各13字以内）
3枚目 layout="numbered"：すぐできること3つ。見出し2行（各13字以内）と、番号つきの項目3つ（各2行・各行8字以内）
4枚目 layout="message"：お店の紹介。見出し2行（各12字以内）だけを書く。囲みの文（「アイケアLaBo四ツ谷店では、」「眼まわりや首・肩にアプローチする」「「眼の整体」をご用意しています」）はこちらで入れる。
  見出しは、読む人の眼をいたわる呼びかけにする。店名・施術の名前・アクセスは見出しに入れない（囲みと重なるため）。2行で1つの句になること。例：「がんばり続ける眼に、」「ケアの時間を」／「忙しい12月の」「眼にひと休みを」

# キャプションの本文
- 下の「いまのキャプションの例」と同じ書き方（絵文字を各段落に1つ程度・です/ます・最後に「プロフィールから」へ誘導）
- 300〜450字。最後の注意書きとハッシュタグはこちらで足すので書かない

# 日本語の質
- 各枚の文は、上から続けて読んで自然な日本語になること。囲みの本文2行は、続けて読むと1つの文になる
- 助詞の重なり（「〜を〜を」「〜が〜が」）や、体言止めで意味が切れる文を作らない
- 見出しと囲みで同じ言葉をくり返さない

# 絵の場面
各枚に scene を英語で1〜2文。日本人の女性（20〜40代・茶色の髪・青いカーディガン）が出てくる、柔らかい水彩風のイラストの場面。
季節は投稿日（{day}）に合わせる。文字・ロゴ・キャラクターは場面に含めない

# いまのキャプションの例
{examples}

# 元の投稿文（タイトル：{title}）
{body}

# 出力
次のJSONだけを出す（前後に文を付けない）:
{{"slides":[
 {{"layout":"check","headline":["…","…"],"items":["…","…","…"],"scene":"…"}},
 {{"layout":"message","headline":["…","…"],"lead":"…","message":["…","…"],"scene":"…"}},
 {{"layout":"numbered","headline":["…","…"],"items":[["…","…"],["…","…"],["…","…"]],"scene":"…"}},
 {{"layout":"message","headline":["…","…"],"scene":"…"}}
],"caption":"…"}}
"""

CAPTION_EXAMPLE = """眼の整体、気になるけど…👀

「ちょっと眼が疲れる程度でも大丈夫？」
「施術は痛くない？」

興味はあっても、なかなか聞きにくいことってありますよね😌

今回は、来店前に気になる3つの疑問にお答えしました！

毎日使い続ける眼だからこそ、歯や身体と同じように、ケアする習慣を🍀

アイケアLaBo四ツ谷店では、お一人おひとりのお悩みに合わせたアイケアを提供しています✨

気になる方は、プロフィールから詳細をご覧ください😊"""

LIMITS = {
    "check": {"headline": 13, "items": 13},
    "message": {"headline": 15, "lead": 12, "message": 13},
    "numbered": {"headline": 13, "items": 8},
}


def ask_claude(content) -> str:
    """Claude に聞く。max_tokens は考える分も含む上限なので、考える途中で切れないよう大きめに取る"""
    with claude.messages.stream(
        model=CLAUDE_MODEL, max_tokens=CLAUDE_MAX_TOKENS, messages=[{"role": "user", "content": content}]
    ) as stream:
        resp = stream.get_final_message()
    print(f"    Claudeの出力：{resp.usage.output_tokens}トークン（{resp.stop_reason}）")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if resp.stop_reason != "end_turn" or not text:
        raise ValueError(f"Claudeの返答が途中で終わりました（stop_reason={resp.stop_reason}・出力{resp.usage.output_tokens}トークン）")
    return text


def parse_json(text: str):
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"JSONが返ってきませんでした：{text[:200]}")
    return json.loads(m.group(0))


def ask_json(content):
    """JSON で答えさせる。返答が途中で切れた・JSON でないときは、1回だけ聞き直す"""
    try:
        return parse_json(ask_claude(content))
    except ValueError as e:  # json.JSONDecodeError も ValueError
        print(f"  聞き直します：{e}")
        return parse_json(ask_claude(content))


def plan_problems(plan: dict) -> list[str]:
    out = []
    slides = plan.get("slides", [])
    if [s.get("layout") for s in slides] != ["check", "message", "numbered", "message"]:
        return ["4枚の形が指定と違います"]
    for i, s in enumerate(slides, 1):
        lim = LIMITS[s["layout"]] if i != 4 else {"headline": 12}
        texts = []
        for key, n in lim.items():
            vals = s.get(key)
            if vals is None:
                out.append(f"{i}枚目の {key} がありません")
                continue
            flat = [vals] if isinstance(vals, str) else [v for x in vals for v in (x if isinstance(x, list) else [x])]
            texts += flat
            out += [f"{i}枚目の「{v}」が{n}字を超えています" for v in flat if len(v) > n]
        out += [f"{i}枚目に「{w}」があります" for w in BANNED for t in texts if w in t]
    out += [f"キャプションに「{w}」があります" for w in BANNED if w in plan.get("caption", "")]
    return out


REVIEW_PROMPT = """次はInstagramの画像に入れる文です。日本語として不自然な行（助詞の重なり・意味が通らない・文が途中で切れている・
囲みの本文2行を続けて読むと1つの文にならない）を指摘してください。問題が無ければ空の配列。
{{"problems":["2枚目の囲み「…」：理由"]}} のJSONだけを返す。

{plan}"""


def review(plan: dict) -> list[str]:
    texts = [{k: s.get(k) for k in ("headline", "items", "lead", "message") if s.get(k)} for s in plan["slides"]]
    return ask_json(REVIEW_PROMPT.format(plan=json.dumps(texts, ensure_ascii=False, indent=1))).get("problems", [])


def write_plan(item: dict, day: date) -> dict:
    prompt = PLAN_PROMPT.format(day=day.isoformat(), examples=CAPTION_EXAMPLE, title=item["title"], body=item["body"])
    last = []
    for attempt in range(1, TRIES + 2):  # 文は描くより安いので、1回多く試す
        plan = ask_json(prompt)
        last = plan_problems(plan) or review(plan)
        print(f"  文：{attempt}回目" + ("（通過）" if not last else "：" + "／".join(last)))
        if not last:
            plan["slides"][3]["lead"] = SLIDE4_LEAD
            plan["slides"][3]["message"] = SLIDE4_MESSAGE
            return plan
        prompt += "\n\n# 前回の案の直すところ\n" + "\n".join(f"- {p}" for p in last)
    raise RuntimeError("文が条件を満たしませんでした：" + "／".join(last))


# ---------- 3. 描く ----------

STYLE = """Design an Instagram carousel slide (portrait 4:5) for "Eye Care LaBo Yotsuya", a Japanese eye-care salon.
Match the attached reference slides exactly in design system: thick royal-blue outer frame, very light blue grid-paper background,
bold navy Japanese headline at the top with a soft yellow highlighter stroke under key words,
a soft watercolor-style illustration band in the middle, rounded light-blue boxes for text, and a small outlined box
at the bottom-right that reads 「続きを見る→」. Do NOT copy any text from the references; use only the text given below.
Render every Japanese character exactly as given, clearly and without typos. Do not add any other text, logos, or characters (no mascot)."""

LAYOUT_TEXT = {
    "check": """Layout: headline (2 lines) at top. Illustration band below it, with the woman on the LEFT two-thirds;
keep the RIGHT third of the illustration band simple (plain wall/window/plant only), because a mascot will be added there later.
Below the illustration: three stacked rounded boxes, each with an empty checkbox square on the left and one line of text.""",
    "message": """Layout: headline (2 lines) at top. Illustration band below it, with the woman on the LEFT two-thirds;
keep the RIGHT third of the illustration band simple (plain wall/window/plant only), because a mascot will be added there later.
Below the illustration: one large rounded light-blue box. Inside it, a small white pill label with the lead text, then the main message in 2 large bold lines.""",
    "numbered": """Layout: headline (2 lines) at top. Below it, the illustration on the LEFT half (the woman), and on the RIGHT half three stacked
rounded boxes, each with a navy circle number (1, 2, 3) and two short lines of text.
The illustration ends at about 85% of the canvas height. Keep the BOTTOM-LEFT corner of the illustration (the lower quarter of the left half) simple:
only plain blanket, floor or background, with no face, no hands and no text, because a mascot will be added there later.
All three boxes must stay entirely inside the right half.""",
}


def slide_text(s: dict) -> tuple[str, list[str]]:
    """描く指示に入れる文と、確かめるときに探す文"""
    head = s["headline"]
    lines = [f'Headline line 1: 「{head[0]}」', f'Headline line 2: 「{head[1]}」']
    expect = list(head)
    if s["layout"] == "check":
        lines += [f'Checkbox item {i}: 「{t}」' for i, t in enumerate(s["items"], 1)]
        expect += s["items"]
    elif s["layout"] == "message":
        lines += [f'Lead (in the white pill): 「{s["lead"]}」'] + [f'Message line {i}: 「{t}」' for i, t in enumerate(s["message"], 1)]
        expect += [s["lead"], *s["message"]]
    else:
        for i, pair in enumerate(s["items"], 1):
            lines.append(f'Item {i}: 「{pair[0]}」 / 「{pair[1]}」 (two lines)')
            expect += pair
    lines.append("Bottom-right small box: 「続きを見る→」")
    return "\n".join(lines), expect + ["続きを見る"]


def out_of_credits(e: Exception) -> bool:
    text = str(e)
    return "no credits remaining" in text or "insufficient_quota" in text


def draw(s: dict, note: str = "") -> Image.Image:
    text, _ = slide_text(s)
    prompt = f"{STYLE}\n\n{LAYOUT_TEXT[s['layout']]}\n\nText (exact):\n{text}\n\nIllustration scene: {s['scene']}"
    if note:
        prompt += f"\n\nThe previous attempt had problems: {note}. Fix them."
    refs = [open(REF / f"style_{i}.png", "rb") for i in (1, 2, 3)]
    try:
        try:
            r = openai_client.images.edit(model=IMAGE_MODEL, image=refs, prompt=prompt, size="1088x1360", quality="high", n=1)
            im = Image.open(io.BytesIO(base64.b64decode(r.data[0].b64_json))).convert("RGB")
        except Exception as e:  # noqa: BLE001  4:5 の大きさが通らないときは縦長で描いて上下を切る
            if out_of_credits(e):  # 大きさを変えても描けない。何をすればよいかを知らせて止める
                raise RuntimeError("画像を作るOpenAIの残高がありません。クレジットを追加すると、作り直せます\n"
                                   "https://platform.openai.com/settings/organization/billing/") from e
            print(f"    1088x1360 が通らないため 1024x1536 で描きます（{type(e).__name__}: {str(e)[:120]}）")
            for f in refs:
                f.seek(0)
            r = openai_client.images.edit(
                model=IMAGE_MODEL, image=refs, size="1024x1536", quality="high", n=1,
                prompt=prompt + "\n\nThe canvas is taller than 4:5. Put the whole design (frame included) in the central 1024x1280 area; fill the top and bottom 128px with the plain grid background.",
            )
            im = Image.open(io.BytesIO(base64.b64decode(r.data[0].b64_json))).convert("RGB")
            im = im.crop((0, 128, 1024, 1408))
    finally:
        for f in refs:
            f.close()
    return im.resize((W, H), Image.LANCZOS)


# ---------- 4. よつめちゃんを重ねる ----------

def mascot(h: int) -> Image.Image:
    ch = Image.open(REF / "yotsume_tote.png").convert("RGBA")
    ch = ch.resize((round(ch.width * h / ch.height), h), Image.LANCZOS)
    pad = 8  # 絵の上に載るため、藤さんの見本3枚目と同じく白いふちを付ける
    big = Image.new("RGBA", (ch.width + pad * 2, ch.height + pad * 2), (0, 0, 0, 0))
    big.alpha_composite(ch, (pad, pad))
    a = big.getchannel("A").point(lambda v: 255 if v > 40 else 0)
    a = a.filter(ImageFilter.MaxFilter(pad * 2 + 1)).filter(ImageFilter.GaussianBlur(1.2))
    white = Image.new("RGBA", big.size, (255, 255, 255, 255))
    white.putalpha(a)
    white.alpha_composite(big)
    return white


def spots_of(layout: str) -> list[tuple[int, int, int, int]]:
    out = []
    for x, y, h in MASCOT_SPOTS[layout]:
        m = mascot(h)
        w = min(m.width, W - x - 10)
        out.append((x, y, w, min(m.height, H - y - 10)))
    return out


def b64(im: Image.Image) -> dict:
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=85)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}}


def choose_spots(base: Image.Image, layout: str) -> list[tuple[int, int, int]]:
    """候補の枠を描いた画像を Claude に見せ、文字・人の顔や手にかからない枠をすべて選ばせる（上から順に試す）"""
    marked = base.copy()
    d = ImageDraw.Draw(marked)
    try:
        font = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 60)
    except OSError:
        font = ImageFont.load_default()
    for i, (x, y, w, h) in enumerate(spots_of(layout), 1):
        d.rectangle((x, y, x + w, y + h), outline=(255, 0, 0), width=6)
        d.text((x + 12, y + 8), str(i), fill=(255, 0, 0), font=font)
    ans = ask_json([
        b64(marked),
        {"type": "text", "text": "赤い枠（番号つき）のうち、中に文字・文字の囲み・人物の顔や手が一切入っていない枠の番号を、"
                                 "枠の外側20ピクセル以内にも文字や文字の囲みが無いものだけを、小さい順に JSON で返してください。例：{\"ok\":[1,3]}。ほかの文は書かない"},
    ])
    ok = ans.get("ok", [])
    return [MASCOT_SPOTS[layout][i - 1] for i in sorted(set(ok)) if 1 <= i <= len(MASCOT_SPOTS[layout])]


def put_mascot(base: Image.Image, spot: tuple[int, int, int]) -> Image.Image:
    x, y, h = spot
    m = mascot(h)
    out = base.convert("RGBA")
    out.alpha_composite(m, (min(x, W - m.width - 4), min(y, H - m.height - 4)))
    return out.convert("RGB")


# ---------- 5. 確かめる ----------

def norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"[\s、。，．,.!！?？「」『』・→\-ー〜~…]", "", s)


def check(final: Image.Image, expect: list[str]) -> list[str]:
    res = ask_json([
        b64(final),
        {"type": "text", "text": "このInstagram画像に書かれている日本語の文字を、見えるとおりに1行ずつすべて書き出してください。"
                                 "推測で直さず、崩れた字や読めない字は「■」にしてください。"
                                 "あわせて、キャラクター（クローバーの頭の白いキャラクター）が文字や文字の囲みに重なっている、または接している（すき間が無い）かを答えてください。"
                                 '次のJSONだけを返す：{"lines":["…"],"garbled":true/false,"mascot_over_text":true/false}'},
    ])
    got = norm("".join(res.get("lines", [])))
    out = [f"「{t}」が見つかりません" for t in expect if norm(t) not in got]
    if res.get("garbled") or "■" in "".join(res.get("lines", [])):
        out.append("崩れた字があります")
    if res.get("mascot_over_text"):
        out.append(MASCOT_OVER)
    return out


MASCOT_OVER = "よつめちゃんが文字に重なっています"


def keep_rejected(im: Image.Image, name: str) -> None:
    """確認を通らなかった絵を残す（止まったあとに Artifacts で見る）"""
    REJECTED.mkdir(exist_ok=True)
    im.save(REJECTED / f"{name}.jpg", "JPEG", quality=85)


def make_slide(s: dict, n: int) -> tuple[Image.Image, int]:
    _, expect = slide_text(s)
    note = ""
    for attempt in range(1, TRIES + 1):
        print(f"  {n}枚目：{attempt}回目を描きます")
        base = draw(s, note)
        spots = choose_spots(base, s["layout"])
        if not spots:
            note = "the area reserved for the mascot was not left empty"
            print("    よつめちゃんを置ける場所がありません")
            keep_rejected(base, f"{n}-{attempt}-base")
            continue
        for k, spot in enumerate(spots, 1):
            final = put_mascot(base, spot)
            problems = check(final, expect)
            if not problems:
                return final, attempt
            note = "; ".join(problems)
            print(f"    場所{spot}：" + "／".join(problems))
            keep_rejected(final, f"{n}-{attempt}-spot{k}")
            if problems != [MASCOT_OVER]:
                break  # 文字のほうが崩れているので、場所を変えても通らない。描き直す
    raise RuntimeError(f"{n}枚目が{TRIES}回描いても確認を通りませんでした（{note}）")


# ---------- 6. 置く・知らせる ----------

def caption_of(plan: dict) -> str:
    return f"{plan['caption'].strip()}\n\n{DISCLAIMER}\n\n{HASHTAGS}"


def preview(day: date, folder: str, caption: str) -> None:
    """#96-i_kachitto に5枚とキャプションを出す。画像は公開リポジトリのURL"""
    token, channel = os.environ.get("SLACK_TOKEN", ""), os.environ.get("SLACK_CHANNEL", "")
    if not (token and channel):
        print("Slackの設定が無いため、お知らせは出していません")
        return
    import requests

    wd = "月火水木金土日"[day.weekday()]
    head = f"【アイケアLaBo 自動投稿】{day.month}月{day.day}日（{wd}）9:00 にInstagramへ投稿する案です。止める場合はこのスレッドでお知らせください"
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": head}}]
    for i in range(1, 6):
        url = f"https://raw.githubusercontent.com/{REPO}/ig-queue/{folder}/{i}.jpg"
        blocks.append({"type": "image", "image_url": url, "alt_text": f"{i}枚目"})
    blocks.append({"type": "section", "text": {"type": "plain_text", "text": caption[:2900]}})
    resp = requests.post(
        "https://slack.com/api/chat.postMessage",
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": channel, "text": head, "blocks": blocks, "unfurl_links": False},
        timeout=20,
    ).json()
    if not resp.get("ok"):
        raise RuntimeError(f"案は置きましたが、Slackへのお知らせが送れませんでした（{resp.get('error')}）")


def run(gbp: Path, queue: Path | None, out: Path | None, day: date) -> str:
    folder = day.isoformat()
    if queue is not None and (queue / folder).exists():
        return f"{folder} の案はすでにあります"
    item = pick_source(gbp, day, used_stems(queue) if queue else set())
    print(f"元にするGBPの案：{item['date']} {item['title']}")
    plan = write_plan(item, day)
    dest = (out or queue) / folder
    dest.mkdir(parents=True, exist_ok=True)
    tries = []
    for n, s in enumerate(plan["slides"], 1):
        im, t = make_slide(s, n)
        im.save(dest / f"{n}.jpg", "JPEG", quality=92)
        tries.append(t)
    Image.open(REF / "slide5_store.jpg").convert("RGB").save(dest / "5.jpg", "JPEG", quality=92)
    caption = caption_of(plan)
    (dest / "caption.txt").write_text(caption + "\n", encoding="utf-8")
    meta = {"date": folder, "source": {k: item[k] for k in ("date", "stem", "title")}, "slides": plan["slides"],
            "tries": tries, "made_at": datetime.now(JST).isoformat(timespec="seconds")}
    (dest / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return f"{folder} の案を作りました（元：{item['title']}・描いた回数 {tries}）"


def main() -> int:
    p = argparse.ArgumentParser(description="Instagramの投稿案を作る")
    p.add_argument("--gbp", required=True, type=Path)
    p.add_argument("--queue", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--date")
    p.add_argument("--notify", action="store_true", help="止まったときに #96 へ知らせる")
    p.add_argument("--preview", help="作らずに、ig-queue の <日付> の案を #96 に出すだけ")
    a = p.parse_args()
    if a.preview:
        cap = (a.queue / a.preview / "caption.txt").read_text(encoding="utf-8").strip()
        try:
            preview(date.fromisoformat(a.preview), a.preview, cap)
        except Exception as e:  # noqa: BLE001
            notify(f"【アイケアLaBo 自動投稿】Instagram（{a.preview}）{e}")
            return 1
        return 0
    day = date.fromisoformat(a.date) if a.date else next_thursday(datetime.now(JST).date())
    try:
        print(run(a.gbp, a.queue, a.out, day))
    except Exception as e:  # noqa: BLE001
        text = f"【アイケアLaBo 自動投稿】Instagram（{day}）の案づくりが止まりました\n{e}"
        if a.notify:
            notify(text)
        print(text, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
