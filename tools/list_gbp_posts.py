#!/usr/bin/env python3
"""
GBPに出ている投稿の一覧を、Business Profile API（v4 localPosts）で読んで JSON に書く（2026-12-12〜）

毎週月曜の投稿案づくり（rplus-gbp-post）が、題材の重なりを避けるために読む。
それまではGBPの管理画面を eyecare@ のログインつきの Chrome で開いて読んでいた。
APIで読めば、ログインを保つ必要がなくなる。

読むだけで、投稿・編集・削除はしない。
管理画面で人が日時を指定して予約した投稿は、APIの一覧に出ない（公開されてから出る）。

必要な環境変数（GitHub Secrets）: GBP_CLIENT_ID / GBP_CLIENT_SECRET / GBP_REFRESH_TOKEN / GBP_ACCOUNT_ID / GBP_LOCATION_ID

Usage:
    python tools/list_gbp_posts.py --out gbp-posts.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parent))
from post_gbp import _env, access_token  # noqa: E402

JST = timezone(timedelta(hours=9))
API = "https://mybusiness.googleapis.com/v4"
HEAD_CHARS = 400  # 題材が分かれば足りる。冒頭の定型文のあとまで入る長さ


def fetch_all() -> list[dict]:
    url = f"{API}/accounts/{_env('GBP_ACCOUNT_ID')}/locations/{_env('GBP_LOCATION_ID')}/localPosts"
    headers = {"Authorization": f"Bearer {access_token()}"}
    posts: list[dict] = []
    token = ""
    for _ in range(20):  # 100件×20ページで止める（実際は数十件）
        params = {"pageSize": 100}
        if token:
            params["pageToken"] = token
        resp = requests.get(url, headers=headers, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        posts.extend(data.get("localPosts", []))
        token = data.get("nextPageToken", "")
        if not token:
            break
    return posts


def to_jst_date(ts: str) -> str:
    if not ts:
        return ""
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(JST).strftime("%Y-%m-%d")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    rows = []
    for p in fetch_all():
        rows.append({
            "date": to_jst_date(p.get("createTime", "")),
            "state": p.get("state", ""),
            "topic_type": p.get("topicType", ""),
            "head": (p.get("summary", "") or "")[:HEAD_CHARS],
            "url": p.get("searchUrl", ""),
        })
    rows.sort(key=lambda r: r["date"], reverse=True)
    out = {"generated_at": datetime.now(JST).isoformat(timespec="seconds"), "count": len(rows), "posts": rows}
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"{len(rows)}件を書きました（最新 {rows[0]['date'] if rows else 'なし'}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
