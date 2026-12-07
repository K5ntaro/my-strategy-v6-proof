"""このリポジトリの記録を、だれでも手元で確かめるためのスクリプト（Python 3.9 以上、標準ライブラリのみ）。

使い方:
    git clone <このリポジトリ> && cd <フォルダ>
    python3 verify_public.py

確かめること
  1. 封（commitments/<日付>.sha256）が GitHub に届いた時刻
     GitHub がサーバー側で記録する push の時刻（リポジトリのアクティビティ）を使う。
     手元で変えられるコミット時刻は使わない。建てる日の 9:00 JST より前なら「寄り付き前に封あり」。
  2. ビットコインの証明（proofs/<日付>.json.ots）が、封と同じハッシュを指していること
     証明そのもの（どのブロックに入ったか）は https://opentimestamps.org に .ots と公開後の .json を
     落とすか、`ots verify` で確かめる。GitHub を信用しなくても時刻が確かめられる。
  3. 公開済みの中身（signals/<日付>.json）のハッシュが、封と一致すること
  4. ledger.csv の日次損益のうち、寄り付き前に封があった日だけでシャープを出す

GitHub の API は未ログインだと 1 時間に 60 回まで。足りないときは環境変数 GITHUB_TOKEN を設定する。
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import ssl
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent
OTS_MAGIC = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True).stdout.strip()


def ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def github_pushes() -> list[tuple[datetime, str]]:
    url = git("remote", "get-url", "origin")
    slug = url.split("github.com")[-1].lstrip(":/").removesuffix(".git")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "verify-public"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    pushes, page, ctx = [], f"https://api.github.com/repos/{slug}/activity?per_page=100", ssl_context()
    while page:
        with urllib.request.urlopen(urllib.request.Request(page, headers=headers), context=ctx) as r:
            for a in json.load(r):
                if a["activity_type"] in ("push", "force_push", "branch_creation"):
                    pushes.append((datetime.fromisoformat(a["timestamp"].replace("Z", "+00:00")), a["after"]))
            link = r.headers.get("Link", "")
            page = next((p.split(";")[0].strip(" <>") for p in link.split(",") if 'rel="next"' in p), None)
    return sorted(pushes)


def is_ancestor(a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", str(REPO), "merge-base", "--is-ancestor", a, b],
                          capture_output=True).returncode == 0


def ots_digest(path: Path) -> str | None:
    b = path.read_bytes()
    if not b.startswith(OTS_MAGIC) or b[len(OTS_MAGIC)] != 1 or b[len(OTS_MAGIC) + 1] != 0x08:
        return None
    return b[len(OTS_MAGIC) + 2: len(OTS_MAGIC) + 34].hex()


def main() -> None:
    pushes = github_pushes()
    rows = []
    for c in sorted((REPO / "commitments").rglob("*.sha256")):
        meta = dict(line.split(" ", 1) for line in c.read_text(encoding="utf-8").splitlines() if " " in line)
        rel = c.relative_to(REPO / "commitments")
        open_at = datetime.fromisoformat(meta["trade_at"][:10] + "T09:00:00+09:00")
        added = git("log", "--diff-filter=A", "--format=%H", "--", str(c.relative_to(REPO))).splitlines()
        pushed = next((ts for ts, after in pushes if added and is_ancestor(added[-1], after)), None)
        proof = REPO / "proofs" / rel.with_suffix(".json.ots")
        sig = REPO / "signals" / rel.with_suffix(".json")
        rows.append({
            "date": meta["signal_date"],
            "pushed": pushed.astimezone(open_at.tzinfo) if pushed else None,
            "on_time": bool(pushed and pushed < open_at),
            "proof": "一致" if proof.exists() and ots_digest(proof) == meta["sha256"] else ("なし" if not proof.exists() else "不一致"),
            "reveal": ("一致" if hashlib.sha256(sig.read_bytes()).hexdigest() == meta["sha256"] else "不一致")
                      if sig.exists() else "未公開",
        })

    print(f"{'シグナル日':<11} {'GitHub に届いた時刻(JST)':<20} {'寄り前':<4} {'BTC証明':<4} 公開中身")
    for r in rows:
        when = f"{r['pushed']:%Y-%m-%d %H:%M}" if r["pushed"] else "-"
        print(f"{r['date']:<14} {when:<26} {'○' if r['on_time'] else '×':<6} {r['proof']:<7} {r['reveal']}")
    bad = [r["date"] for r in rows if r["proof"] == "不一致" or r["reveal"] == "不一致"]
    if bad:
        print("\n!! ハッシュが一致しない日があります:", ", ".join(bad))

    ok = {r["date"] for r in rows if r["on_time"]}
    with open(REPO / "ledger.csv", encoding="utf-8") as f:
        led = list(csv.DictReader(f))
    x = [float(r["net"]) for r in led if r["signal_date"] in ok]
    print(f"\n損益が確定した日 {len(led)} 日のうち、寄り付き前に封があった日 {len(x)} 日")
    if len(x) > 1:
        m = sum(x) / len(x)
        sd = math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))
        print(f"  その日だけの成績: シャープ {m / sd * math.sqrt(252):.2f}、累積 {sum(x) * 100:+.2f}%（単純合計）")
    print("\nビットコインの時刻は .ots を https://opentimestamps.org で確かめられます（中身の公開後）。")


if __name__ == "__main__":
    main()
