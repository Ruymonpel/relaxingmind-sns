#!/usr/bin/env python3
"""
SNS 자동 게시 (GitHub Actions용) — 인스타그램 + 스레드

승인 = 대표님이 PR을 main에 머지하는 것.
  - 게시물 파일: sns/queue/<id>.json  (이미지는 public/sns/<id>/*.jpg → SNS_IMAGE_BASE/sns/<id>/…)
  - main에 들어간 게시물만, 정해진 시각(publish_at)이 지난 뒤 36시간 안에만 올립니다.
  - 한 번 올린 게시물은 sns-state 브랜치의 published.json 에 적어 두고 다시 올리지 않습니다.

토큰
  - 처음 토큰은 GitHub 비밀값(accounts.json 의 token_env 이름)으로 받습니다.
  - 60일 토큰은 7일마다 자동 연장하고, 연장된 토큰은 암호를 걸어 sns-state 브랜치에 둡니다.
    암호 열쇠는 비밀값에 넣은 처음 토큰에서 만들어서, 비밀값을 새 토큰으로 바꾸면 자동으로 새 토큰을 씁니다.
  - 토큰은 화면·로그에 절대 찍지 않습니다.

사용법
  python sns_publish.py check            # sns/queue 전체 검사 (PR에서 실행)
  python sns_publish.py run              # 때가 된 게시물 올리기 (Actions에서 실행)
  python sns_publish.py verify           # 토큰 연결 확인만 (게시 안 함)

환경변수: STATE_DIR(sns-state 작업 폴더), STATE_PUSH=1(게시마다 state 커밋·푸시), DRY_RUN=1(실제 게시 안 함)
외부 라이브러리 없이 파이썬 표준 라이브러리 + gpg 만 씁니다.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "tools", "instagram-publisher"))
import ig_publish as ig  # noqa: E402  (인스타 검사·API 호출 재사용)

QUEUE_DIR = os.path.join(ROOT, "sns", "queue")
PUBLIC_DIR = os.path.join(ROOT, "public")
# 이미지가 공개되는 사이트 주소 (예: https://내아이디.github.io/저장소이름). 저장소 변수/환경변수 SNS_IMAGE_BASE 로 설정
SITE = os.environ.get("SNS_IMAGE_BASE", "https://example.github.io/my-channel").rstrip("/")
KST = dt.timezone(dt.timedelta(hours=9))
STALE_HOURS = 36  # 시각이 이만큼 지난 게시물은 올리지 않음 (오래된 글이 뒤늦게 올라가는 사고 방지)
# 실제로 올리는 시간대 (한국 시간). GitHub 예약 실행이 몇 시간씩 밀려도 새벽·낮에는 올리지 않음
POST_WINDOW = (dt.time(19, 30), dt.time(23, 59, 59))
REFRESH_EVERY_DAYS = 7
THREADS_HOST = "https://graph.threads.net"
THREADS_MAX = 500
PLATFORMS = ("instagram", "threads")


class SnsError(Exception):
    pass


# ───────────────────────── 게시물 읽기·검사 ─────────────────────────

def load_jobs(queue_dir: str = QUEUE_DIR) -> list[dict]:
    jobs = []
    if not os.path.isdir(queue_dir):
        return jobs
    for name in sorted(os.listdir(queue_dir)):
        if not name.endswith(".json"):
            continue
        with open(os.path.join(queue_dir, name), encoding="utf-8") as f:
            job = json.load(f)
        job.setdefault("id", name[:-5])
        job["_file"] = name
        jobs.append(job)
    return jobs


def parse_time(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(str(s))
    if t.tzinfo is None:
        t = t.replace(tzinfo=KST)  # 시간대가 없으면 한국 시간
    return t


def image_urls(job: dict) -> list[str]:
    """게시물의 images 는 '/sns/…jpg' 처럼 사이트 경로로 적고, 실제 주소로 바꿔 씀"""
    out = []
    for p in job.get("images") or []:
        out.append(p if p.startswith("https://") else SITE + "/" + p.lstrip("/"))
    return out


def check_job(job: dict, accounts: dict | None = None, public_dir: str = PUBLIC_DIR) -> list[str]:
    accounts = accounts if accounts is not None else ig.load_accounts()
    problems: list[str] = []
    jid = str(job.get("id", ""))
    if not jid or not all(c.isalnum() or c in "-_" for c in jid):
        problems.append("id는 영문·숫자·-·_ 만 써 주세요.")
    if job.get("_file") and job["_file"] != f"{jid}.json":
        problems.append(f"파일 이름은 id와 같아야 해요: {jid}.json")
    platform = job.get("platform")
    if platform not in PLATFORMS:
        return problems + ["platform은 instagram 또는 threads 여야 해요."]
    try:
        parse_time(job.get("publish_at", ""))
    except (TypeError, ValueError):
        problems.append("publish_at 형식이 틀렸어요. 예: 2026-12-15T20:00:00+09:00")
    acc = accounts.get(job.get("account", ""))
    if not acc:
        return problems + [f"account는 {', '.join(accounts)} 중 하나여야 해요."]

    # 이미지 파일이 이 저장소 public/ 안에 실제로 있는지 (사이트 경로로 적은 경우)
    for p in job.get("images") or []:
        if not p.startswith("https://"):
            if not os.path.isfile(os.path.join(public_dir, p.lstrip("/"))):
                problems.append(f"이미지 파일이 없어요: public{p if p.startswith('/') else '/' + p}")

    if platform == "instagram":
        ig_job = {"account": job.get("account"), "type": job.get("type"), "images": image_urls(job), "caption": job.get("caption", "")}
        problems += ig.check_job(ig_job, accounts)
    else:
        kind = job.get("type", "text")
        text = job.get("text", "")
        if kind not in ("text", "image"):
            problems.append("스레드 type은 text 또는 image 여야 해요.")
        if not text.strip():
            problems.append("스레드 글(text)이 비어 있어요.")
        if len(text) > THREADS_MAX:
            problems.append(f"스레드 글은 {THREADS_MAX}자까지예요. (지금 {len(text)}자)")
        imgs = job.get("images") or []
        if kind == "image" and len(imgs) != 1:
            problems.append("스레드 image는 이미지 1장이어야 해요.")
        if kind == "text" and imgs:
            problems.append("스레드 text에는 이미지를 넣지 않아요 (type을 image로).")
        for word in acc.get("forbidden") or []:
            if word in text:
                problems.append(f"금지 표현이 있어요: '{word}' ({acc['label']} 규칙)")
        if acc.get("ai_content") and not any(w in text for w in ig.AI_DISCLOSURE_WORDS):
            problems.append("AI로 만든 콘텐츠라고 글에 밝혀 주세요.")
        if not acc.get("threads_token_env"):
            problems.append(f"{acc['label']}: accounts.json 에 threads_token_env 가 없어요.")
    return problems


def check_all(queue_dir: str = QUEUE_DIR) -> dict:
    jobs = load_jobs(queue_dir)
    result = {}
    ids = [j["id"] for j in jobs]
    for j in jobs:
        p = check_job(j)
        if ids.count(j["id"]) > 1:
            p.append("같은 id가 두 번 있어요.")
        result[j["id"]] = p
    return result


def due_jobs(jobs: list[dict], published: dict, now: dt.datetime) -> tuple[list[dict], list[dict]]:
    """(지금 올릴 것, 너무 늦어 건너뛸 것)"""
    due, stale = [], []
    for j in jobs:
        if j["id"] in published:
            continue
        at = parse_time(j["publish_at"])
        if at > now:
            continue
        if now - at > dt.timedelta(hours=STALE_HOURS):
            stale.append(j)
        else:
            due.append(j)
    return due, stale


def in_post_window(now: dt.datetime) -> bool:
    t = now.astimezone(KST).time()
    return POST_WINDOW[0] <= t <= POST_WINDOW[1]


# ───────────────────────── 상태(sns-state) ─────────────────────────

def _state_dir() -> str:
    d = os.environ.get("STATE_DIR", "").strip()
    if not d:
        raise SnsError("STATE_DIR 이 없어요.")
    os.makedirs(d, exist_ok=True)
    return d


def load_published(state_dir: str) -> dict:
    path = os.path.join(state_dir, "published.json")
    if not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_published(state_dir: str, published: dict) -> None:
    with open(os.path.join(state_dir, "published.json"), "w", encoding="utf-8") as f:
        json.dump(published, f, ensure_ascii=False, indent=2, sort_keys=True)


def commit_state(state_dir: str, message: str) -> None:
    if os.environ.get("STATE_PUSH") != "1":
        return
    run = lambda *a: subprocess.run(["git", "-C", state_dir, *a], check=True, capture_output=True, text=True)  # noqa: E731
    run("add", "-A")
    if subprocess.run(["git", "-C", state_dir, "diff", "--cached", "--quiet"]).returncode == 0:
        return
    run("-c", "user.name=sns-bot", "-c", "user.email=sns-bot@users.noreply.github.com", "commit", "-q", "-m", message)
    for attempt in range(4):
        r = subprocess.run(["git", "-C", state_dir, "push", "-q", "origin", "HEAD:sns-state"], capture_output=True, text=True)
        if r.returncode == 0:
            return
        time.sleep(2 ** attempt)
    raise SnsError("sns-state 저장(push) 실패 — 같은 게시물이 두 번 올라가지 않게 여기서 멈춰요.")


def _mask(secret: str) -> None:
    """GitHub Actions 로그에서 이 값을 *** 로 가림"""
    if secret and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::add-mask::{secret}")


def _key_for(seed: str) -> str:
    return hashlib.sha256(("sns-state:" + seed).encode()).hexdigest()


def _gpg(args: list[str], data: bytes, passphrase: str) -> bytes | None:
    with tempfile.NamedTemporaryFile("w", delete=False) as pf:
        os.chmod(pf.name, 0o600)
        pf.write(passphrase)
    try:
        r = subprocess.run(
            ["gpg", "--batch", "--yes", "--quiet", "--pinentry-mode", "loopback", "--passphrase-file", pf.name, *args],
            input=data, capture_output=True,
        )
        return r.stdout if r.returncode == 0 else None
    finally:
        os.unlink(pf.name)


def load_token(state_dir: str, name: str, seed: str) -> dict:
    """연장된 토큰이 있으면 그것을, 없거나(처음) 비밀값이 바뀌었으면 비밀값 토큰을 씀"""
    path = os.path.join(state_dir, f"{name}.token.gpg")
    if os.path.isfile(path):
        with open(path, "rb") as f:
            raw = _gpg(["--decrypt"], f.read(), _key_for(seed))
        if raw:
            data = json.loads(raw.decode())
            _mask(data.get("token", ""))
            return data
    return {"token": seed, "refreshed_at": None}


def save_token(state_dir: str, name: str, seed: str, data: dict) -> None:
    enc = _gpg(["--symmetric", "--cipher-algo", "AES256"], json.dumps(data).encode(), _key_for(seed))
    if not enc:
        raise SnsError("토큰 암호화 실패")
    with open(os.path.join(state_dir, f"{name}.token.gpg"), "wb") as f:
        f.write(enc)


FB_HOST = "https://graph.facebook.com"


def is_facebook_token(token: str) -> bool:
    """페이스북 로그인(시스템 사용자) 토큰은 EAA 로 시작: graph.facebook.com 으로 부르고, 만료가 없어 연장도 안 함.
    인스타 로그인 토큰(IG…)은 graph.instagram.com."""
    return token.startswith("EAA")


def use_ig_host(token: str) -> None:
    ig.API_HOST = FB_HOST if is_facebook_token(token) else "https://graph.instagram.com"


def needs_refresh(data: dict, now: dt.datetime) -> bool:
    at = data.get("refreshed_at")
    return not at or now - dt.datetime.fromisoformat(at) > dt.timedelta(days=REFRESH_EVERY_DAYS)


def _get_json(url: str, token: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=60) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        raise SnsError(f"API 오류 {e.code}: {e.read().decode(errors='replace').replace(token, '***')[:300]}") from None


def refresh(platform: str, token: str) -> str:
    if platform == "instagram":
        url = f"{ig.API_HOST}/refresh_access_token?" + urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token})
    else:
        url = f"{THREADS_HOST}/refresh_access_token?" + urllib.parse.urlencode({"grant_type": "th_refresh_token", "access_token": token})
    new = _get_json(url, token).get("access_token", "")
    if not new:
        raise SnsError("토큰 연장 응답에 토큰이 없어요.")
    _mask(new)
    return new


def get_token(state_dir: str, platform: str, account: str, acc: dict, now: dt.datetime) -> str:
    env = acc["token_env"] if platform == "instagram" else acc.get("threads_token_env", "")
    seed = os.environ.get(env, "").strip()
    if not seed:
        raise SnsError(f"GitHub 비밀값 {env} 가 없어요.")
    name = f"{platform}-{account}"
    data = load_token(state_dir, name, seed)
    if platform == "instagram" and is_facebook_token(data["token"]):
        return data["token"]  # 만료 없는 토큰: 연장 필요 없음
    if needs_refresh(data, now):
        try:
            data = {"token": refresh(platform, data["token"]), "refreshed_at": now.isoformat()}
            save_token(state_dir, name, seed, data)
            commit_state(state_dir, f"token: {name} 연장")
            print(f"🔑 {name} 토큰 연장")
        except SnsError as e:
            # 발급 24시간 안 된 토큰은 연장이 안 됨 → 다음 실행 때 다시
            print(f"::warning::{name} 토큰 연장 못 함 (다음에 다시 시도): {e}")
    return data["token"]


# ───────────────────────── 게시 ─────────────────────────

def image_reachable(url: str) -> bool:
    """머지 직후엔 사이트 배포가 덜 끝났을 수 있음 → 이미지가 실제로 열리는지 확인"""
    req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status == 200 and "image/jpeg" in res.headers.get("Content-Type", "")
    except (urllib.error.URLError, TimeoutError):
        return False


def publish_instagram(job: dict, acc: dict, token: str) -> dict:
    uid = os.environ.get(acc["user_id_env"], "").strip()
    if not uid:
        raise SnsError(f"GitHub 비밀값 {acc['user_id_env']} 가 없어요.")
    urls, caption, kind = image_urls(job), job.get("caption", ""), job["type"]
    use_ig_host(token)
    try:
        if kind == "carousel":
            children = [ig._call(token, "POST", f"{uid}/media", {"image_url": u, "is_carousel_item": "true"})["id"] for u in urls]
            for cid in children:
                ig._wait_ready(token, cid)
            container = ig._call(token, "POST", f"{uid}/media", {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption})["id"]
        elif kind == "image":
            container = ig._call(token, "POST", f"{uid}/media", {"image_url": urls[0], "caption": caption})["id"]
        else:
            raise SnsError("자동 게시는 carousel / image 만 해요.")
        ig._wait_ready(token, container)
        media_id = ig._call(token, "POST", f"{uid}/media_publish", {"creation_id": container})["id"]
        info = ig._call(token, "GET", media_id, {"fields": "permalink"})
    except ig.JobError as e:
        raise SnsError(str(e)) from None
    return {"media_id": media_id, "permalink": info.get("permalink")}


def _threads_call(token: str, method: str, path: str, params: dict) -> dict:
    params = {**params, "access_token": token}
    url = f"{THREADS_HOST}/v1.0/{path}"
    data = None
    if method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    else:
        data = urllib.parse.urlencode(params).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method), timeout=60) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        raise SnsError(f"스레드 API 오류 {e.code}: {e.read().decode(errors='replace').replace(token, '***')[:500]}") from None


def publish_threads(job: dict, token: str) -> dict:
    uid = _threads_call(token, "GET", "me", {"fields": "id"})["id"]
    params = {"media_type": "TEXT", "text": job["text"]}
    if job.get("type") == "image":
        params = {"media_type": "IMAGE", "image_url": image_urls(job)[0], "text": job["text"]}
    container = _threads_call(token, "POST", f"{uid}/threads", params)["id"]
    time.sleep(5 if params["media_type"] == "TEXT" else 30)  # 메타 권장: 올리기 전 잠깐 기다리기
    post_id = _threads_call(token, "POST", f"{uid}/threads_publish", {"creation_id": container})["id"]
    info = _threads_call(token, "GET", post_id, {"fields": "permalink"})
    return {"media_id": post_id, "permalink": info.get("permalink")}


def run(now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(KST)
    dry = os.environ.get("DRY_RUN") == "1"
    state_dir = _state_dir()
    accounts = ig.load_accounts()
    published = load_published(state_dir)
    jobs = load_jobs()
    bad = {j["id"]: p for j in jobs if (p := check_job(j, accounts))}
    due, stale = due_jobs([j for j in jobs if j["id"] not in bad], published, now)
    failed = False
    summary = []

    for jid, p in bad.items():
        print(f"::error::{jid}: 검사 통과 못 함 — " + " / ".join(p))
        failed = True
    for j in stale:
        print(f"::warning::{j['id']}: 게시 시각이 {STALE_HOURS}시간 넘게 지나서 올리지 않았어요.")
        published[j["id"]] = {"skipped": "stale", "at": now.isoformat()}
        save_published(state_dir, published)
        commit_state(state_dir, f"skip: {j['id']} (늦음)")

    if due and not in_post_window(now):
        start = POST_WINDOW[0].strftime("%H:%M")
        print(f"지금은 게시 시간({start}~자정, 한국 시간)이 아니라서 {len(due)}개를 다음 저녁에 올려요: " + ", ".join(j["id"] for j in due))
        due = []
        waited = True
    else:
        waited = False

    for j in due:
        acc = accounts[j["account"]]
        urls = image_urls(j)
        if not all(image_reachable(u) for u in urls):
            # 배포가 덜 끝났으면 다음 실행 때 다시. 2시간 넘게 안 열리면 실패로 알림
            late = now - parse_time(j["publish_at"]) > dt.timedelta(hours=2)
            print(f"::{'error' if late else 'warning'}::{j['id']}: 이미지 주소가 아직 안 열려요 (사이트 배포 확인).")
            failed = failed or late
            continue
        if dry:
            print(f"[DRY_RUN] {j['id']} ({j['platform']}) 올릴 차례")
            continue
        try:
            token = get_token(state_dir, j["platform"], j["account"], acc, now)
            out = publish_instagram(j, acc, token) if j["platform"] == "instagram" else publish_threads(j, token)
        except SnsError as e:
            print(f"::error::{j['id']}: 게시 실패 — {e}")
            failed = True
            continue
        published[j["id"]] = {"platform": j["platform"], "account": j["account"], "at": now.isoformat(), **out}
        save_published(state_dir, published)
        commit_state(state_dir, f"posted: {j['id']}")
        print(f"✅ {j['id']} → {out.get('permalink')}")
        summary.append(f"- ✅ {j['id']} ({j['platform']}): {out.get('permalink')}")

    # 게시가 없는 날에도 토큰이 만료되지 않게 연장
    if not dry:
        for key, acc in accounts.items():
            for platform, env in (("instagram", acc.get("token_env")), ("threads", acc.get("threads_token_env"))):
                if env and os.environ.get(env, "").strip():
                    try:
                        get_token(state_dir, platform, key, acc, now)
                    except SnsError as e:
                        print(f"::warning::{platform}-{key}: {e}")

    if os.environ.get("GITHUB_STEP_SUMMARY") and summary:
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write("## SNS 게시\n" + "\n".join(summary) + "\n")
    if not due and not stale and not waited:
        print("올릴 게시물이 없어요.")
    return 1 if failed else 0


def verify(now: dt.datetime | None = None) -> int:
    """토큰이 제대로 들어갔는지 확인만 (게시 안 함): 연결된 계정 이름을 보여 줌"""
    now = now or dt.datetime.now(KST)
    state_dir = _state_dir()
    ok_any, failed = False, False
    for key, acc in ig.load_accounts().items():
        for platform, env in (("instagram", acc.get("token_env")), ("threads", acc.get("threads_token_env"))):
            if not env or not os.environ.get(env, "").strip():
                continue
            try:
                token = get_token(state_dir, platform, key, acc, now)
                if platform == "instagram":
                    uid = os.environ.get(acc["user_id_env"], "").strip()
                    if not uid:
                        raise SnsError(f"GitHub 비밀값 {acc['user_id_env']} 가 없어요.")
                    use_ig_host(token)
                    try:
                        name = ig._call(token, "GET", uid, {"fields": "username"}).get("username")
                    except ig.JobError as e:
                        raise SnsError(str(e)) from None
                else:
                    name = _threads_call(token, "GET", "me", {"fields": "username"}).get("username")
                print(f"✅ {platform}-{key}: @{name} 연결됨")
                ok_any = True
            except SnsError as e:
                print(f"::error::{platform}-{key}: {e}")
                failed = True
    if not ok_any and not failed:
        print("::error::토큰 비밀값이 하나도 없어요.")
        failed = True
    return 1 if failed else 0


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("check", "run", "verify"):
        print(__doc__)
        return 2
    try:
        if argv[1] == "check":
            result = check_all()
            for jid, p in result.items():
                print(("✅ " if not p else "❌ ") + jid + ("" if not p else " — " + " / ".join(p)))
            if not result:
                print("sns/queue 에 게시물이 없어요.")
            return 1 if any(result.values()) else 0
        return verify() if argv[1] == "verify" else run()
    except (SnsError, OSError, json.JSONDecodeError, KeyError) as e:
        print(f"::error::{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
