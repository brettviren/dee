import pytest

from dee.select import Selector, SelectorError

TAGS = ["home", "seat", "x11"]


@pytest.mark.parametrize(
    "text, name, tags, want",
    [
        ("*", "hal", [], True),
        ("any", "hal", [], True),
        ("haiku", "haiku", [], True),
        ("haiku", "hokum", TAGS, False),
        ("seat", "hokum", TAGS, True),
        ("home+seat", "hokum", TAGS, True),
        ("home+seat", "hal", ["home"], False),
        ("!seat", "hal", ["home"], True),
        ("!seat", "hokum", TAGS, False),
        ("home+!seat", "hal", ["home"], True),
        ("work, hal", "hal", ["home"], True),
        ("work,hal", "hokum", TAGS, False),
        ("work+gpu, home+!x11", "hal", ["home"], True),
        ("work+gpu, home+!x11", "wcgpu0", ["work", "gpu"], True),
        ("work+gpu, home+!x11", "hierocles", ["work", "hub"], False),
        ("! seat", "hal", [], True),
    ],
)
def test_matches(text, name, tags, want):
    assert Selector.parse(text).matches(name, tags) is want


def test_list_is_or():
    s = Selector.parse(["haiku", "work+gpu"])
    assert s.text == "haiku, work+gpu"
    assert s.matches("haiku") and s.matches("w", ["work", "gpu"]) and not s.matches("w", ["work"])


def test_terms():
    assert Selector.parse("a+!b, *, c").terms() == {"a", "b", "c"}


@pytest.mark.parametrize("bad", ["", "a,", "+a", "a+", "!", "a b", "a.b", "a|b", [], [1], 3, None])
def test_bad(bad):
    with pytest.raises(SelectorError):
        Selector.parse(bad)
