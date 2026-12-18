# SNS 자동 게시 (인스타그램 · 스레드)

GitHub Actions가 **대표님이 머지한 게시물만** 정해진 시각에 jjokjipge.official(인스타·스레드)에 올립니다.
PC·노트북이 꺼져 있어도 됩니다. 비용 0원.

## 흐름

1. Claude가 매주 게시물 PR을 올립니다: 이미지 `public/sns/<id>/1.jpg…` + 게시물 `sns/queue/<id>.json`
2. PR에서 `sns-check`가 자동 검사합니다 (금지 표현, 글자 수, 이미지 파일, 형식).
3. **대표님이 PR을 보고 머지 = 승인.** 머지하지 않은 게시물은 절대 올라가지 않습니다.
4. 머지 2~3분 뒤 이미지가 `https://jjokjipge.vercel.app/sns/<id>/…`에 공개되고,
   매일 **20:03 / 20:33 (한국 시간)** `sns-publish`가 게시 시각이 지난 게시물을 올립니다.
5. 결과(게시물 링크)는 Actions 실행 화면 요약과 `sns-state` 브랜치 `published.json`에 남습니다.
   실패하면 GitHub가 메일로 알려 줍니다.

안전장치
- 실제 게시는 **한국 시간 19:30~자정 사이에만** 합니다. GitHub 예약 실행은 몇 시간씩 밀릴 때가 있어서,
  밀린 실행이 새벽·낮에 돌아도 올리지 않고 그날(또는 다음 날) 저녁으로 미룹니다.
  매일 20:05에는 Claude 예약 작업이 이 워크플로를 한 번 더 직접 실행합니다 (GitHub 예약이 늦을 때 대비).
- 게시 시각이 **36시간 넘게 지난** 게시물은 올리지 않고 건너뜁니다 (오래된 글이 뒤늦게 올라가는 사고 방지).
- 한 번 올린 게시물은 기록해 두고 다시 올리지 않습니다.
- 이미지가 아직 안 열리면(배포 중) 다음 실행 때 다시 시도합니다.

## 게시물 파일 (`sns/queue/<id>.json`)

인스타 (여러 장 / 1장)
```json
{
  "id": "2026-12-16-ig-exam-check",
  "platform": "instagram",
  "account": "jjokjipge",
  "type": "carousel",
  "images": ["/sns/2026-12-16-ig-exam-check/1.jpg", "/sns/2026-12-16-ig-exam-check/2.jpg"],
  "caption": "본문 (2,200자까지, 해시태그 30개까지)",
  "publish_at": "2026-12-16T20:00:00+09:00"
}
```

스레드 (글만 / 사진 1장)
```json
{
  "id": "2026-12-14-th-wrong-notes",
  "platform": "threads",
  "account": "jjokjipge",
  "type": "text",
  "text": "글 (500자까지)",
  "publish_at": "2026-12-14T20:00:00+09:00"
}
```

- 파일 이름은 `id`와 같게, 이미지는 **JPG**만.
- 금지 표현은 `tools/instagram-publisher/accounts.json`의 `forbidden` (성적 보장, 대필 등).

## 처음 한 번 설정 (대표님)

GitHub 저장소 → **Settings → Secrets and variables → Actions → New repository secret**

| 이름 | 값 |
|---|---|
| `IG_JJOKJIPGE_USER_ID` | 메타 개발자 화면 "액세스 토큰 생성"의 jjokjipge.official 아래 숫자 |
| `IG_JJOKJIPGE_TOKEN` | 같은 화면 **토큰 생성** → 복사한 값을 **바로** 여기 붙여넣기 |
| `THREADS_JJOKJIPGE_TOKEN` | (스레드 연결 후) 스레드 토큰 |

- 토큰은 **채팅·카톡·메모·업무일지에 절대 붙여넣지 않습니다.**
- 넣은 뒤 **Actions → sns-publish → Run workflow → verify** 를 누르면 게시 없이 연결만 확인합니다 (`✅ instagram-jjokjipge: @jjokjipge.official 연결됨`).
- 토큰은 7일마다 자동 연장됩니다. 연장된 토큰은 암호를 걸어 `sns-state` 브랜치에 둡니다.
  토큰이 끊기면 메타 화면에서 새로 **토큰 생성** → 같은 비밀값에 덮어쓰면 자동으로 새 토큰을 씁니다.

## 검사

```
cd tools/sns && python3 -m unittest test_sns_publish
python3 tools/sns/sns_publish.py check
```
