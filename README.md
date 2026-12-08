# ig-queue

Instagramの投稿案（1投稿＝1フォルダ `YYYY-MM-DD/`）。`tools/ig_make.py` が置き、`tools/ig_post.py` が投稿日の9時に出す。

- 止める：投稿日の前に `<日付>/skip` を置くか、フォルダを消す
- 投稿したら `<日付>/posted.json` が書かれる
