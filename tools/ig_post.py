#!/usr/bin/env python3
"""
ig-queue ブランチに置いたその日の案を、Instagramへカルーセル（5枚）で投稿する（2026-12-08〜）

画像は公開リポジトリの raw.githubusercontent.com のURLで渡す（Instagramは自分で画像を取りに来る）。

二重投稿を防ぐため、次のどれかに当たれば投稿しない:
    - <日付>/posted.json がある（投稿したときに書く）
    - <日付>/skip がある（止めた日）
    - Instagramの直近の投稿に、同じキャプションのものがある

--live を付けないときは、画像の取り込み（コンテナの作成）までして止める。公開はしない。
作ったコンテナは24時間で消える。

Usage:
    python tools/ig_post.py --queue <ig-queueの場所> [--date YYYY-MM-DD] [--live]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))
from notify import notify  # noqa: E402

JST = timezone(timedelta(hours=9))
GRAPH = "https://graph.facebook.com/v21.0"
REPO = os.environ.get("GITHUB_REPOSITORY", "Rplus-shop/eyecare-labo")
BRANCH = "ig-queue"


def env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise RuntimeError(f"{name} が設定されていません")
    return v


def graph(method: str, path: str, **params) -> dict:
    params["access_token"] = env("INSTAGRAM_ACCESS_TOKEN")
    resp = requests.request(method, f"{GRAPH}/{path}", params=params if method == "GET" else None,
                            data=None if method == "GET" else params, timeout=60)
    body = resp.json()
    if "error" in body:
        e = body["error"]
        raise RuntimeError(f"Instagram API：{e.get('message')}（code {e.get('code')}/{e.get('error_subcode')}）")
    return body


def norm(s: str) -> str:
    return re.sub(r"\s", "", s)


def already_posted(caption: str) -> str | None:
    media = graph("GET", f"{env('INSTAGRAM_USER_ID')}/media", fields="caption,permalink", limit=20)
    mine = norm(caption)
    for m in media.get("data", []):
        if norm(m.get("caption") or "") == mine:
            return m.get("permalink")
    return None


def wait_ready(container: str) -> None:
    for _ in range(30):
        st = graph("GET", container, fields="status_code,status").get("status_code")
        if st == "FINISHED":
            return
        if st in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"画像の取り込みに失敗しました（{container}：{st}）")
        time.sleep(5)
    raise RuntimeError(f"画像の取り込みが終わりません（{container}）")


def run(queue: Path, day: str, live: bool) -> str:
    folder = queue / day
    if not folder.exists():
        return f"{day} の案はありません"
    if (folder / "skip").exists():
        return f"{day} は止めた日なので出しません"
    if (folder / "posted.json").exists():
        return f"{day} は投稿済みです"
    files = [folder / f"{i}.jpg" for i in range(1, 6)]
    missing = [f.name for f in files if not f.exists()]
    if missing:
        raise RuntimeError(f"画像がありません：{'、'.join(missing)}")
    caption = (folder / "caption.txt").read_text(encoding="utf-8").strip()
    if "当店は医療機関ではありません" not in caption:
        raise RuntimeError("キャプションに注意書きがありません")
    if len(caption) > 2200:
        raise RuntimeError(f"キャプションが2,200字を超えています（{len(caption)}字）")
    link = already_posted(caption)
    if link:
        return f"{day} と同じキャプションの投稿がすでにあるため、出しません（{link}）"

    uid = env("INSTAGRAM_USER_ID")
    children = []
    for f in files:
        url = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/{day}/{f.name}"
        children.append(graph("POST", f"{uid}/media", image_url=url, is_carousel_item="true")["id"])
    for c in children:
        wait_ready(c)
    carousel = graph("POST", f"{uid}/media", media_type="CAROUSEL", children=",".join(children), caption=caption)["id"]
    wait_ready(carousel)
    if not live:
        return f"（試行）{day} の5枚とキャプションを取り込みました。公開はしていません（{carousel}）"

    media_id = graph("POST", f"{uid}/media_publish", creation_id=carousel)["id"]
    permalink = graph("GET", media_id, fields="permalink").get("permalink", "")
    (folder / "posted.json").write_text(
        json.dumps({"media_id": media_id, "permalink": permalink,
                    "posted_at": datetime.now(JST).isoformat(timespec="seconds")}, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return f"Instagramに投稿しました {permalink}"


def main() -> int:
    p = argparse.ArgumentParser(description="ig-queue のその日の案をInstagramへ出す")
    p.add_argument("--queue", required=True, type=Path)
    p.add_argument("--date", default=datetime.now(JST).date().isoformat())
    p.add_argument("--live", action="store_true")
    a = p.parse_args()
    try:
        msg = run(a.queue, a.date, a.live)
    except Exception as e:  # noqa: BLE001
        text = f"【アイケアLaBo 自動投稿】Instagram（{a.date}）が止まりました\n{e}"
        if a.live:  # 試行の失敗は先方のチャンネルに出さない（Actionsのログで見る）
            notify(text)
        print(text, file=sys.stderr)
        return 1
    print(msg)
    if a.live and msg.startswith("Instagramに投稿しました"):
        notify(f"【アイケアLaBo 自動投稿】{msg}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
