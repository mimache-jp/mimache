"""リッチメニュー（tools/richmenu/richmenu.json と richmenu.png）を LINE に設定する。

.github/workflows/richmenu.yml（手動実行）から動かす。execute を付けないときは、中身を確かめるだけで LINE には何も送らない。
鍵は環境変数 LINE_CHANNEL_TOKEN（GitHub Secrets）だけから読み、表示しない。
"""
import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MENU = ROOT / "tools" / "richmenu" / "richmenu.json"
IMAGE = ROOT / "tools" / "richmenu" / "richmenu.png"
TEXTS = {"受付中", "サービス", "プラン", "解約"}       # worker/src/webhook.js の answerMenu が受ける言葉


def check(menu: dict, image: bytes) -> list[str]:
    errs = []
    if menu["size"] != {"width": 2500, "height": 1686}:
        errs.append("大きさが 2500×1686 ではありません")
    if image[:8] != b"\x89PNG\r\n\x1a\n":
        errs.append("画像が PNG ではありません")
    elif int.from_bytes(image[16:20], "big") != 2500 or int.from_bytes(image[20:24], "big") != 1686:
        errs.append("画像の大きさが 2500×1686 ではありません")
    if len(image) >= 1024 * 1024:
        errs.append("画像が 1MB 以上です")
    texts = {a["action"].get("text") for a in menu["areas"]}
    if texts != TEXTS:
        errs.append(f"ボタンの言葉が違います：{sorted(texts)}")
    return errs


def call(method: str, url: str, token: str, body: bytes | None = None, ctype: str = "application/json") -> dict:
    req = urllib.request.Request(url, data=body, method=method, headers={"Authorization": f"Bearer {token}", "Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--execute", action="store_true", help="LINE に設定する（無ければ確認だけ）")
    a = ap.parse_args(argv)
    menu = json.loads(MENU.read_text(encoding="utf-8"))
    image = IMAGE.read_bytes()
    errs = check(menu, image)
    if errs:
        print("\n".join(errs))
        return 1
    print(f"確認OK：{menu['name']}・画像 {len(image)} bytes・ボタン {', '.join(a_['action']['text'] for a_ in menu['areas'])}")
    if not a.execute:
        print("execute がオフなので、LINE には送っていません")
        return 0
    token = os.environ.get("LINE_CHANNEL_TOKEN")
    if not token:
        print("LINE_CHANNEL_TOKEN がありません")
        return 1
    rid = call("POST", "https://api.line.me/v2/bot/richmenu", token, json.dumps(menu, ensure_ascii=False).encode())["richMenuId"]
    call("POST", f"https://api-data.line.me/v2/bot/richmenu/{rid}/content", token, image, "image/png")
    call("POST", f"https://api.line.me/v2/bot/user/all/richmenu/{rid}", token)
    # 前のメニューは消す（いま設定したもの以外）
    for m in call("GET", "https://api.line.me/v2/bot/richmenu/list", token).get("richmenus", []):
        if m["richMenuId"] != rid:
            call("DELETE", f"https://api.line.me/v2/bot/richmenu/{m['richMenuId']}", token)
    print("LINE に設定しました（全員の既定のメニュー）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
