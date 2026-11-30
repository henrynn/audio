import pytest

from app.metrics import accuracy, align, normalize_text, tokenize
from app.metrics.normalize import metric_name, prepare
from app.models import NormalizationOptions

O = NormalizationOptions()


def test_align_counts_classic_example():
    ref = "the cat sat on the mat".split()
    hyp = "the cat sit on mat today".split()
    a = align(ref, hyp)
    assert (a.hits, a.subs, a.dels, a.ins) == (4, 1, 1, 1)
    assert a.error_rate == pytest.approx(3 / 6)


def test_align_identical_and_empty():
    assert align(["a", "b"], ["a", "b"]).error_rate == 0
    a = align(["a", "b"], [])
    assert (a.dels, a.error_rate) == (2, 1.0)
    a = align([], ["x"])
    assert a.ins == 1 and a.error_rate == float("inf")
    assert align([], []).error_rate is None


def test_ops_reconstruct_both_sides():
    ref = list("abcdef")
    hyp = list("azcdxfg")
    a = align(ref, hyp)
    assert [r for _, r, _ in a.ops if r is not None] == ref
    assert [h for _, _, h in a.ops if h is not None] == hyp


def test_normalize_punct_case_fullwidth():
    assert normalize_text("Hello, World!", O) == "hello world"
    assert normalize_text("ＡＢＣ１２３", O) == "abc123"  # NFKC full-width
    assert normalize_text("你好，世界。", O) == "你好 世界"
    assert normalize_text("Don't stop — e-mail me", O) == "don't stop e-mail me"


def test_tokenize_mixed():
    assert tokenize("我在用 azure speech 服务") == ["我", "在", "用", "azure", "speech", "服", "务"]
    assert tokenize("打开GPT4模型") == ["打", "开", "GPT4", "模", "型"]
    assert tokenize("hello world", "char") == list("helloworld")


def test_metric_name():
    assert metric_name(tokenize("hello world"), "auto") == "WER"
    assert metric_name(tokenize("你好世界"), "auto") == "CER"
    assert metric_name(tokenize("你好 world"), "auto") == "MER"


def test_chinese_cer_ignores_punctuation_and_spacing():
    r = accuracy("今天天气很好。", "今天 天气 很好", O)
    assert r["metric"] == "CER" and r["error_rate"] == 0


def test_mixed_error_rate():
    r = accuracy("我喜欢 Azure Speech", "我喜欢 Azure speak", O)
    assert r["metric"] == "MER"
    assert r["ref_tokens"] == 5 and r["subs"] == 1
    assert r["error_rate"] == pytest.approx(1 / 5)


def test_filler_removal():
    opts = NormalizationOptions(remove_fillers=True)
    assert prepare("um so uh I think 嗯 对", opts) == ["so", "i", "think", "对"]
    r_plain = accuracy("so I think", "um so uh I think", O)
    r_filtered = accuracy("so I think", "um so uh I think", opts)
    assert r_plain["ins"] == 2 and r_filtered["error_rate"] == 0


def test_prefix_scoring_ignores_unheard_tail():
    ref = "the quick brown fox jumps over the lazy dog"
    full = accuracy(ref, "the quick brown fax", O)
    assert full["dels"] == 5 and full["error_rate"] == pytest.approx(6 / 9)
    pre = accuracy(ref, "the quick brown fax", O, prefix=True)
    assert (pre["hits"], pre["subs"], pre["dels"], pre["ref_tokens"]) == (3, 1, 0, 4)
    assert pre["error_rate"] == pytest.approx(1 / 4) and pre["ref_tokens_total"] == 9
    # deletions in the middle still count
    mid = accuracy(ref, "the brown fox", O, prefix=True)
    assert mid["dels"] == 1 and mid["ref_tokens"] == 4
