#!/usr/bin/env python3
"""
쪽집게 인스타그램 게시 프로그램 (관제탑 AI 직원 Iris용)

인스타그램 공식 게시 API(Instagram API with Instagram Login, graph.instagram.com)만 사용합니다.
아이디·비밀번호 자동 로그인 같은 비공식 방법은 쓰지 않습니다(계정 정지 위험).

여러 인스타 계정(쪽집게 · 멜로 한 스푼 · Relaxing Mind)을 accounts.json 으로 나눠 관리합니다.
게시물(job.json)의 "account" 값으로 어느 계정에 올릴지 정합니다.

사용법
  python ig_publish.py check  job.json            # 검사만 (게시 안 함)
  python ig_publish.py setup-pin                  # 승인 PIN 정하기 (대표님, 처음 한 번)
  python ig_publish.py approve job.json           # 터미널에서 PIN으로 승인 (관제탑 화면은 approve_with_pin 사용)
  python ig_publish.py publish job.json           # 승인된 게시물만 실제 게시

승인 잠금: 대표님 PIN으로만 만들 수 있는 서명(Ed25519)을 승인한 순간의 내용 지문(hash)에 찍습니다.
PIN을 모르는 AI 직원은 승인할 수 없고, 승인 뒤 한 글자라도 바뀌면 서명이 맞지 않아 게시를 거부합니다.
  python ig_publish.py refresh-token <계정키>     # 60일짜리 토큰 연장 (한 달에 한 번)

환경변수 (관제탑 서버의 비밀 설정에만 넣기, 채팅·코드에 붙여넣지 않기)
  계정마다 accounts.json 에 적힌 이름 (예: IG_JJOKJIPGE_USER_ID, IG_JJOKJIPGE_TOKEN)
  IG_API_VERSION    (선택) 기본 v22.0

결과는 표준출력에 JSON 한 줄로 나옵니다 → 업무일지에 그대로 붙이면 됩니다.
외부 라이브러리 없이 파이썬 3.9+ 표준 라이브러리만 씁니다.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_HOST = "https://graph.instagram.com"
MAX_CAROUSEL = 10
MAX_CAPTION = 2200
MAX_HASHTAGS = 30
ACCOUNTS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.json")
# AI로 만든 이미지·영상을 올리는 계정은 본문에 이 중 하나로 밝혀야 함
AI_DISCLOSURE_WORDS = ("AI", "인공지능")


def _load_raw(path: str = ACCOUNTS_FILE) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_accounts(path: str = ACCOUNTS_FILE) -> dict:
    return {k: v for k, v in _load_raw(path).items() if not k.startswith("_")}


def load_approvers(path: str = ACCOUNTS_FILE) -> list[str]:
    return list(_load_raw(path).get("_approvers") or [])


def content_hash(job: dict) -> str:
    """승인 대상 내용의 지문: 이 값이 바뀌면 승인 무효"""
    core = {k: job.get(k) for k in ("account", "type", "images", "video_url", "caption")}
    return hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class JobError(Exception):
    pass


def load_job(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def check_job(job: dict, accounts: dict | None = None) -> list[str]:
    """게시 전 검사. 문제 목록을 돌려줌 (비어 있으면 통과)."""
    accounts = accounts if accounts is not None else load_accounts()
    problems: list[str] = []
    acc = accounts.get(job.get("account", ""))
    if not acc:
        return [f"account는 {', '.join(accounts)} 중 하나여야 해요."]
    hosts = tuple(acc.get("image_hosts") or ())
    kind = job.get("type")
    if kind not in ("carousel", "image", "story", "reel"):
        problems.append("type은 carousel / image / story / reel 중 하나여야 해요.")
    images = job.get("images") or []
    caption = job.get("caption") or ""

    if kind == "carousel":
        if not 2 <= len(images) <= MAX_CAROUSEL:
            problems.append(f"여러 장 게시물은 이미지 2~{MAX_CAROUSEL}장이어야 해요. (지금 {len(images)}장)")
    if kind in ("image", "story") and len(images) != 1 and not job.get("video_url"):
        problems.append("image/story는 이미지 1장이어야 해요.")
    if kind == "reel" and not job.get("video_url"):
        problems.append("reel은 video_url이 필요해요.")

    if images and not hosts:
        problems.append(f"{acc['label']}: accounts.json 에 이미지를 올려 둘 주소(image_hosts)를 먼저 정해 주세요.")
    for url in images:
        parsed = urllib.parse.urlparse(url)
        if hosts and (parsed.scheme != "https" or parsed.hostname not in hosts):
            problems.append(f"이미지는 https://{hosts[0]}/ 아래 주소여야 해요: {url}")
        if not parsed.path.lower().endswith((".jpg", ".jpeg")):
            problems.append(f"인스타 API는 JPG만 받아요: {url}")

    if kind != "story":
        if len(caption) > MAX_CAPTION:
            problems.append(f"본문이 {MAX_CAPTION}자를 넘어요. ({len(caption)}자)")
        if caption.count("#") > MAX_HASHTAGS:
            problems.append(f"해시태그는 {MAX_HASHTAGS}개까지예요.")
    for word in acc.get("forbidden") or []:
        if word in caption:
            problems.append(f"금지 표현이 있어요: '{word}' ({acc['label']} 규칙)")
    if acc.get("ai_content") and kind != "story" and not any(w in caption for w in AI_DISCLOSURE_WORDS):
        problems.append("AI로 만든 콘텐츠라고 본문에 밝혀 주세요 (예: 'AI로 만든 영상이에요', #AI제작).")
    return problems


def is_approved(job: dict, approvers: list[str] | None = None) -> bool:
    """대표님 PIN 서명이 있고, 서명한 뒤 내용이 바뀌지 않았을 때만 True"""
    import approval_pin  # 서명 확인에만 필요 (cryptography 라이브러리)

    approvers = approvers if approvers is not None else load_approvers()
    by = str(job.get("approved_by", "")).strip()
    return (
        job.get("approved") is True
        and by in approvers
        and job.get("approved_hash") == content_hash(job)
        and approval_pin.verify(content_hash(job).encode(), str(job.get("approved_sig", "")), by)
    )


def preview_text(job: dict) -> str:
    """승인 화면에 보여 줄 미리보기"""
    lines = [f"계정: {job.get('account')}  ·  종류: {job.get('type')}"]
    lines += [f"  이미지: {u}" for u in job.get("images") or []]
    if job.get("video_url"):
        lines.append(f"  영상: {job['video_url']}")
    lines.append("본문:\n" + (job.get("caption") or "(없음)"))
    return "\n".join(lines)


def approve_with_pin(path: str, pin: str) -> dict:
    """PIN으로 승인 서명. 관제탑 '승인 대기' 화면(서버)에서 이 함수를 불러 씁니다.
    PIN은 화면 입력값을 그대로 넘기고, 로그·업무일지·파일에 절대 남기지 않습니다."""
    import approval_pin

    job = load_job(path)
    problems = check_job(job)
    if problems:
        raise JobError("검사 통과 못 함: " + " / ".join(problems))
    h = content_hash(job)
    try:
        sig, by = approval_pin.sign(h.encode(), pin)
    except approval_pin.ApprovalError as e:
        raise JobError(str(e)) from None
    if by not in load_approvers():
        raise JobError(f"승인할 수 있는 사람이 아니에요: {by}")
    job.update({"approved": True, "approved_by": by, "approved_at": time.strftime("%Y-%m-%d %H:%M:%S"), "approved_hash": h, "approved_sig": sig})
    with open(path, "w", encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False, indent=2)
    return {"ok": True, "job": job.get("id"), "approved_by": by}


def approve(path: str) -> dict:
    """터미널 승인: 미리보기를 보고 PIN 입력 (화면에 PIN이 보이지 않음)"""
    import getpass

    print("\n" + preview_text(load_job(path)) + "\n")
    return approve_with_pin(path, getpass.getpass("이대로 올리려면 승인 PIN을 입력하세요: "))


def setup_pin(by: str = "대표님") -> dict:
    """승인 PIN 정하기 (처음 한 번, 또는 PIN을 바꿀 때). 사람이 터미널에서 직접."""
    import getpass

    import approval_pin

    if not sys.stdin.isatty():
        raise JobError("PIN 설정은 사람이 터미널에서 직접 해야 해요.")
    pin = getpass.getpass("새 승인 PIN (8자리 이상 추천): ")
    if pin != getpass.getpass("한 번 더 입력: "):
        raise JobError("두 PIN이 달라요.")
    try:
        return approval_pin.setup(pin, by)
    except approval_pin.ApprovalError as e:
        raise JobError(str(e)) from None


# ───────────────────────── API 호출 ─────────────────────────

def _env(name: str) -> str:
    v = os.environ.get(name, "").strip()
    if not v:
        raise JobError(f"환경변수 {name}가 없어요.")
    return v


def _version() -> str:
    return os.environ.get("IG_API_VERSION", "v22.0").strip()


def _call(token: str, method: str, path: str, params: dict) -> dict:
    params = {**params, "access_token": token}
    url = f"{API_HOST}/{_version()}/{path}"
    data = None
    if method == "GET":
        url += "?" + urllib.parse.urlencode(params)
    else:
        data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(url, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as res:
            return json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        # 토큰이 오류 메시지에 섞여 나오지 않게 지움
        raise JobError(f"인스타 API 오류 {e.code}: {body.replace(token, '***')[:500]}") from None


def _wait_ready(token: str, container_id: str, timeout_s: int = 300) -> None:
    """미디어 준비(FINISHED)까지 기다림. 릴스는 오래 걸릴 수 있음."""
    start = time.time()
    while time.time() - start < timeout_s:
        status = _call(token, "GET", container_id, {"fields": "status_code"}).get("status_code")
        if status == "FINISHED":
            return
        if status in ("ERROR", "EXPIRED"):
            raise JobError(f"미디어 처리 실패: {status}")
        time.sleep(5)
    raise JobError("미디어 처리가 너무 오래 걸려요(5분). 잠시 후 다시 시도해 주세요.")


def publish(job: dict, accounts: dict | None = None) -> dict:
    accounts = accounts if accounts is not None else load_accounts()
    problems = check_job(job, accounts)
    if problems:
        raise JobError("검사 통과 못 함: " + " / ".join(problems))
    if not is_approved(job):
        raise JobError("대표님 승인이 없거나, 승인 뒤 내용이 바뀐 게시물은 올리지 않아요. (approve 로 다시 승인)")

    acc = accounts[job["account"]]
    uid = _env(acc["user_id_env"])
    token = _env(acc["token_env"])
    kind = job["type"]
    caption = job.get("caption", "")

    if kind == "carousel":
        children = []
        for url in job["images"]:
            c = _call(token, "POST", f"{uid}/media", {"image_url": url, "is_carousel_item": "true"})
            children.append(c["id"])
        for cid in children:
            _wait_ready(token, cid)
        container = _call(token, "POST", f"{uid}/media", {"media_type": "CAROUSEL", "children": ",".join(children), "caption": caption})["id"]
    elif kind == "image":
        container = _call(token, "POST", f"{uid}/media", {"image_url": job["images"][0], "caption": caption})["id"]
    elif kind == "story":
        params = {"media_type": "STORIES"}
        if job.get("video_url"):
            params["video_url"] = job["video_url"]
        else:
            params["image_url"] = job["images"][0]
        container = _call(token, "POST", f"{uid}/media", params)["id"]
    else:  # reel
        container = _call(token, "POST", f"{uid}/media", {"media_type": "REELS", "video_url": job["video_url"], "caption": caption})["id"]

    _wait_ready(token, container)
    media_id = _call(token, "POST", f"{uid}/media_publish", {"creation_id": container})["id"]
    info = _call(token, "GET", media_id, {"fields": "permalink,timestamp"})
    return {"ok": True, "job": job.get("id"), "account": job["account"], "type": kind, "media_id": media_id, "permalink": info.get("permalink"), "timestamp": info.get("timestamp")}


def refresh_token(account: str, accounts: dict | None = None) -> dict:
    """장기 토큰(60일) 연장. 발급 24시간 뒤부터, 만료 전에 실행."""
    accounts = accounts if accounts is not None else load_accounts()
    acc = accounts.get(account)
    if not acc:
        raise JobError(f"계정 키는 {', '.join(accounts)} 중 하나여야 해요.")
    token = _env(acc["token_env"])
    url = f"{API_HOST}/refresh_access_token?" + urllib.parse.urlencode({"grant_type": "ig_refresh_token", "access_token": token})
    try:
        with urllib.request.urlopen(url, timeout=60) as res:
            data = json.loads(res.read().decode())
    except urllib.error.HTTPError as e:
        raise JobError(f"토큰 연장 실패 {e.code}: {e.read().decode(errors='replace').replace(token, '***')[:300]}") from None
    # 새 토큰은 화면에 그대로 찍지 않음: 관제탑 비밀 설정에 저장하는 건 사람이 함
    return {"ok": True, "account": account, "expires_in_days": round(int(data.get("expires_in", 0)) / 86400), "new_token_saved_to": _save_new_token(data.get("access_token", ""), acc.get("token_file_env", ""))}


def _save_new_token(tok: str, file_env: str) -> str:
    path = os.environ.get(file_env, "") if file_env else ""
    if not tok or not path:
        return f"({file_env or '토큰 파일'} 미설정: 새 토큰을 저장하지 않음)"
    with open(path, "w", encoding="utf-8") as f:
        f.write(tok)
    os.chmod(path, 0o600)
    return path


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("check", "approve", "publish", "refresh-token", "setup-pin"):
        print(__doc__)
        return 2
    try:
        if argv[1] == "setup-pin":
            out = setup_pin()
        elif argv[1] == "refresh-token":
            if len(argv) < 3:
                raise JobError("계정 키를 적어 주세요. 예: python ig_publish.py refresh-token jjokjipge")
            out = refresh_token(argv[2])
        else:
            job = load_job(argv[2])
            if argv[1] == "approve":
                out = approve(argv[2])
            elif argv[1] == "check":
                problems = check_job(job)
                out = {"ok": not problems, "job": job.get("id"), "account": job.get("account"), "approved": is_approved(job), "problems": problems}
            else:
                out = publish(job)
    except (JobError, OSError, json.JSONDecodeError, KeyError, IndexError) as e:
        out = {"ok": False, "error": str(e)}
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
