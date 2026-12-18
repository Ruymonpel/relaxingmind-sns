import json, os, unittest
import ig_publish as ig

HERE = os.path.dirname(__file__)


def sample(**kw):
    with open(os.path.join(HERE, "job-first-carousel.json"), encoding="utf-8") as f:
        j = json.load(f)
    j.update(kw)
    return j


class Jjokjipge(unittest.TestCase):
    def test_sample_passes_check(self):
        self.assertEqual(ig.check_job(sample()), [])

    def test_not_approved_refused(self):
        with self.assertRaises(ig.JobError) as e:
            ig.publish(sample())
        self.assertIn("승인", str(e.exception))

    def test_forbidden_words(self):
        p = ig.check_job(sample(caption="성적 보장! 1등급 확정"))
        self.assertTrue(any("금지 표현" in x for x in p))

    def test_png_and_other_host_refused(self):
        p = ig.check_job(sample(images=["https://example.com/a.png", "https://jjokjipge.vercel.app/marketing/cardnews-1.jpg"]))
        self.assertTrue(any("JPG" in x for x in p))
        self.assertTrue(any("주소" in x for x in p))

    def test_carousel_needs_2_to_10(self):
        self.assertTrue(ig.check_job(sample(images=sample()["images"][:1])))
        self.assertTrue(ig.check_job(sample(images=sample()["images"] * 3)))

    def test_plain_fields_without_signature_refused(self):
        j = sample()
        forged = {**j, "approved": True, "approved_by": "대표님", "approved_hash": ig.content_hash(j)}
        self.assertFalse(ig.is_approved(forged))  # 서명 없이 칸만 채운 가짜


class PinApproval(unittest.TestCase):
    def setUp(self):
        import shutil, tempfile
        import approval_pin
        self.dir = tempfile.mkdtemp()
        os.environ["IG_APPROVER_KEY_FILE"] = os.path.join(self.dir, "key.json")
        approval_pin.setup("73915824", "대표님")
        self.job = os.path.join(self.dir, "job.json")
        shutil.copy(os.path.join(HERE, "job-first-carousel.json"), self.job)

    def tearDown(self):
        os.environ.pop("IG_APPROVER_KEY_FILE", None)

    def load(self):
        with open(self.job, encoding="utf-8") as f:
            return json.load(f)

    def test_right_pin_approves(self):
        ig.approve_with_pin(self.job, "73915824")
        self.assertTrue(ig.is_approved(self.load()))

    def test_wrong_pin_refused(self):
        with self.assertRaises(ig.JobError) as e:
            ig.approve_with_pin(self.job, "00000000")
        self.assertIn("PIN", str(e.exception))
        self.assertFalse(ig.is_approved(self.load()))

    def test_change_after_approval_invalidates(self):
        ig.approve_with_pin(self.job, "73915824")
        j = self.load()
        j["caption"] += " 추가"
        self.assertFalse(ig.is_approved(j))

    def test_fake_signature_refused(self):
        ig.approve_with_pin(self.job, "73915824")
        j = self.load()
        j["approved_sig"] = "00" * 64
        self.assertFalse(ig.is_approved(j))

    def test_weak_pin_rejected(self):
        import approval_pin
        for bad in ("123", "111111", "123456"):
            with self.assertRaises(approval_pin.ApprovalError):
                approval_pin.setup(bad, "대표님", path=os.path.join(self.dir, "x.json"))

    def test_setup_pin_needs_terminal(self):
        import io, sys
        old = sys.stdin
        sys.stdin = io.StringIO("73915824\n73915824\n")
        try:
            with self.assertRaises(ig.JobError):
                ig.setup_pin()
        finally:
            sys.stdin = old


class OtherAccounts(unittest.TestCase):
    def test_three_accounts_configured(self):
        self.assertEqual(sorted(ig.load_accounts()), ["jjokjipge", "melo", "relaxingmind"])

    def test_unknown_account_refused(self):
        self.assertTrue(any("account" in x for x in ig.check_job(sample(account="nope"))))

    def test_image_host_must_be_set_first(self):
        p = ig.check_job(sample(account="melo", caption="AI로 만든 장면이에요"))
        self.assertTrue(any("image_hosts" in x for x in p))

    def test_ai_disclosure_required_for_melo_and_rm(self):
        accounts = ig.load_accounts()
        accounts["melo"]["image_hosts"] = ["jjokjipge.vercel.app"]
        p = ig.check_job(sample(account="melo", caption="13화 예고"), accounts)
        self.assertTrue(any("AI로 만든" in x for x in p))
        self.assertEqual(ig.check_job(sample(account="melo", caption="13화 예고 · AI로 만든 영상이에요 #AI제작"), accounts), [])

    def test_relaxingmind_health_claims_blocked(self):
        accounts = ig.load_accounts()
        accounts["relaxingmind"]["image_hosts"] = ["jjokjipge.vercel.app"]
        p = ig.check_job(sample(account="relaxingmind", caption="불면증 치료 빗소리 #AI제작"), accounts)
        self.assertTrue(any("불면증 치료" in x for x in p))

    def test_jjokjipge_words_do_not_block_other_accounts(self):
        accounts = ig.load_accounts()
        accounts["melo"]["image_hosts"] = ["jjokjipge.vercel.app"]
        self.assertEqual(ig.check_job(sample(account="melo", caption="대신 써 준 편지 · AI로 만든 장면"), accounts), [])


if __name__ == "__main__":
    unittest.main()
