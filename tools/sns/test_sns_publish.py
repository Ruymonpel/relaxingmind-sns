import datetime as dt
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import sns_publish as sp
sp.SITE = "https://jjokjipge.vercel.app"  # 테스트용 예시 주소 (accounts.json 테스트 항목과 맞춤)

KST = sp.KST


def ig_job(**kw):
    j = {
        "id": "2026-12-15-ig-test",
        "platform": "instagram",
        "account": "jjokjipge",
        "type": "carousel",
        "images": ["/sns/2026-12-15-ig-test/1.jpg", "/sns/2026-12-15-ig-test/2.jpg"],
        "caption": "시험 전날 밤 체크 5가지",
        "publish_at": "2026-12-15T20:00:00+09:00",
    }
    j.update(kw)
    return j


def th_job(**kw):
    j = {"id": "2026-12-14-th-test", "platform": "threads", "account": "jjokjipge", "type": "text", "text": "시험 끝난 과목 시험지, 오늘 10분만 보세요.", "publish_at": "2026-12-14T20:00:00+09:00"}
    j.update(kw)
    return j


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.public = os.path.join(self.tmp, "public")
        os.makedirs(os.path.join(self.public, "sns", "2026-12-15-ig-test"))
        for n in ("1.jpg", "2.jpg"):
            open(os.path.join(self.public, "sns", "2026-12-15-ig-test", n), "wb").close()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def check(self, job):
        return sp.check_job(job, public_dir=self.public)


class Check(Base):
    def test_instagram_ok(self):
        self.assertEqual(self.check(ig_job()), [])

    def test_threads_ok(self):
        self.assertEqual(self.check(th_job()), [])

    def test_image_paths_become_site_urls(self):
        self.assertEqual(sp.image_urls(ig_job())[0], sp.SITE + "/sns/2026-12-15-ig-test/1.jpg")

    def test_missing_image_file(self):
        p = self.check(ig_job(images=["/sns/2026-12-15-ig-test/1.jpg", "/sns/2026-12-15-ig-test/9.jpg"]))
        self.assertTrue(any("이미지 파일이 없어요" in x for x in p))

    def test_forbidden_words_both_platforms(self):
        self.assertTrue(any("금지 표현" in x for x in self.check(ig_job(caption="성적 보장!"))))
        self.assertTrue(any("금지 표현" in x for x in self.check(th_job(text="숙제 대신 해 줘요"))))

    def test_threads_length_limit(self):
        self.assertTrue(any("500자" in x for x in self.check(th_job(text="가" * 501))))

    def test_bad_platform_and_time(self):
        self.assertTrue(self.check(ig_job(platform="tiktok")))
        self.assertTrue(any("publish_at" in x for x in self.check(ig_job(publish_at="내일 저녁"))))

    def test_file_name_must_match_id(self):
        j = ig_job()
        j["_file"] = "other.json"
        self.assertTrue(any("파일 이름" in x for x in self.check(j)))


class Due(unittest.TestCase):
    def test_due_future_stale_published(self):
        now = dt.datetime(2026, 12, 15, 20, 3, tzinfo=KST)
        jobs = [
            ig_job(id="due", publish_at="2026-12-15T20:00:00+09:00"),
            ig_job(id="future", publish_at="2026-12-16T20:00:00+09:00"),
            ig_job(id="stale", publish_at="2026-12-13T20:00:00+09:00"),
            ig_job(id="done", publish_at="2026-12-15T20:00:00+09:00"),
            ig_job(id="no-tz", publish_at="2026-12-15T19:00:00"),  # 시간대 없으면 한국 시간
        ]
        due, stale = sp.due_jobs(jobs, {"done": {}}, now)
        self.assertEqual([j["id"] for j in due], ["due", "no-tz"])
        self.assertEqual([j["id"] for j in stale], ["stale"])


@unittest.skipUnless(shutil.which("gpg"), "gpg 필요")
class Tokens(unittest.TestCase):
    def setUp(self):
        self.state = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.state)

    def test_saved_token_roundtrip_and_seed_change(self):
        sp.save_token(self.state, "instagram-jjokjipge", "seed-1", {"token": "refreshed-1", "refreshed_at": "2026-12-13T20:00:00+09:00"})
        raw = open(os.path.join(self.state, "instagram-jjokjipge.token.gpg"), "rb").read()
        self.assertNotIn(b"refreshed-1", raw)  # 파일에 토큰이 그대로 보이지 않음
        self.assertEqual(sp.load_token(self.state, "instagram-jjokjipge", "seed-1")["token"], "refreshed-1")
        # 대표님이 비밀값을 새 토큰으로 바꾸면 새 토큰을 씀
        self.assertEqual(sp.load_token(self.state, "instagram-jjokjipge", "seed-2"), {"token": "seed-2", "refreshed_at": None})

    def test_needs_refresh(self):
        now = dt.datetime(2026, 12, 20, tzinfo=KST)
        self.assertTrue(sp.needs_refresh({"refreshed_at": None}, now))
        self.assertTrue(sp.needs_refresh({"refreshed_at": "2026-12-12T00:00:00+09:00"}, now))
        self.assertFalse(sp.needs_refresh({"refreshed_at": "2026-12-18T00:00:00+09:00"}, now))


class Hosts(unittest.TestCase):
    def test_token_kind_picks_api_host(self):
        sp.use_ig_host("EAAabc")
        self.assertEqual(sp.ig.API_HOST, "https://graph.facebook.com")
        sp.use_ig_host("IGAAabc")
        self.assertEqual(sp.ig.API_HOST, "https://graph.instagram.com")

    def test_facebook_token_not_refreshed(self):
        acc = {"token_env": "IG_X"}
        with mock.patch.dict(os.environ, {"IG_X": "EAAseed", "STATE_DIR": tempfile.mkdtemp()}), mock.patch.object(sp, "refresh") as r:
            self.assertEqual(sp.get_token(os.environ["STATE_DIR"], "instagram", "x", acc, dt.datetime.now(KST)), "EAAseed")
        r.assert_not_called()


class Run(Base):
    """run(): 게시된 것은 다시 안 올리고, 늦은 것은 건너뛰고 기록"""

    def setUp(self):
        super().setUp()
        self.queue = os.path.join(self.tmp, "queue")
        self.state = os.path.join(self.tmp, "state")
        os.makedirs(self.queue)
        for j in (ig_job(id="a", images=ig_job()["images"]), th_job(id="b"), th_job(id="old", publish_at="2026-12-01T20:00:00+09:00")):
            with open(os.path.join(self.queue, j["id"] + ".json"), "w", encoding="utf-8") as f:
                json.dump(j, f, ensure_ascii=False)
        self.env = mock.patch.dict(os.environ, {"STATE_DIR": self.state, "IG_JJOKJIPGE_TOKEN": "t", "IG_JJOKJIPGE_USER_ID": "1", "THREADS_JJOKJIPGE_TOKEN": "t2"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        super().tearDown()

    def test_run_publishes_once(self):
        now = dt.datetime(2026, 12, 15, 20, 5, tzinfo=KST)
        with mock.patch.object(sp, "load_jobs", lambda: _load(self.queue)), \
             mock.patch.object(sp, "check_job", lambda j, a=None: []), \
             mock.patch.object(sp, "image_reachable", return_value=True), \
             mock.patch.object(sp, "get_token", return_value="tok"), \
             mock.patch.object(sp, "publish_instagram", return_value={"media_id": "m1", "permalink": "https://instagram.com/p/x"}) as pi, \
             mock.patch.object(sp, "publish_threads", return_value={"media_id": "t1", "permalink": "https://threads.net/t/y"}) as pt:
            self.assertEqual(sp.run(now), 0)
            self.assertEqual(sp.run(now), 0)  # 두 번째 실행: 이미 올린 것은 다시 안 올림
        self.assertEqual(pi.call_count, 1)
        self.assertEqual(pt.call_count, 1)
        published = json.load(open(os.path.join(self.state, "published.json"), encoding="utf-8"))
        self.assertEqual(published["a"]["permalink"], "https://instagram.com/p/x")
        self.assertEqual(published["old"]["skipped"], "stale")

    def test_outside_post_window_waits(self):
        # GitHub 예약 실행이 밀려 새벽에 돌아도 올리지 않고, 너무 늦은 것만 정리
        for when in (dt.datetime(2026, 12, 16, 2, 25, tzinfo=KST), dt.datetime(2026, 12, 16, 17, 31, tzinfo=KST)):
            with mock.patch.object(sp, "load_jobs", lambda: _load(self.queue)), \
                 mock.patch.object(sp, "check_job", lambda j, a=None: []), \
                 mock.patch.object(sp, "image_reachable", return_value=True), \
                 mock.patch.object(sp, "get_token", return_value="tok"), \
                 mock.patch.object(sp, "publish_instagram") as pi, \
                 mock.patch.object(sp, "publish_threads") as pt:
                self.assertEqual(sp.run(when), 0)
            pi.assert_not_called()
            pt.assert_not_called()
        published = json.load(open(os.path.join(self.state, "published.json"), encoding="utf-8"))
        self.assertTrue(all(v.get("skipped") == "stale" for v in published.values()))  # 올린 것 없음
        self.assertIn("old", published)

    def test_post_window_edges(self):
        self.assertFalse(sp.in_post_window(dt.datetime(2026, 12, 16, 19, 29, tzinfo=KST)))
        self.assertTrue(sp.in_post_window(dt.datetime(2026, 12, 16, 19, 30, tzinfo=KST)))
        self.assertTrue(sp.in_post_window(dt.datetime(2026, 12, 16, 23, 59, tzinfo=KST)))
        self.assertFalse(sp.in_post_window(dt.datetime(2026, 12, 17, 0, 0, tzinfo=KST)))
        self.assertTrue(sp.in_post_window(dt.datetime(2026, 12, 16, 11, 5, tzinfo=dt.timezone.utc)))  # 한국 20:05

    def test_image_not_ready_waits(self):
        now = dt.datetime(2026, 12, 15, 20, 5, tzinfo=KST)
        with mock.patch.object(sp, "load_jobs", lambda: _load(self.queue)), \
             mock.patch.object(sp, "check_job", lambda j, a=None: []), \
             mock.patch.object(sp, "image_reachable", return_value=False), \
             mock.patch.object(sp, "get_token", return_value="tok"), \
             mock.patch.object(sp, "publish_instagram") as pi, \
             mock.patch.object(sp, "publish_threads", return_value={"media_id": "t1", "permalink": "p"}):
            self.assertEqual(sp.run(now), 0)  # 배포 직후: 실패 아님, 다음에 다시
        pi.assert_not_called()


_ORIG_LOAD = sp.load_jobs


def _load(d):
    return _ORIG_LOAD(d)


if __name__ == "__main__":
    unittest.main()
