"""Check installed defaults, model changes and wildcard user access."""

import json
from pathlib import Path

import pytest
from astrbot_plugin_chat_painter.settings import (
    Problem,
    allowed,
    option_hint,
    options,
)


@pytest.fixture
def config():
    path = Path(__file__).resolve().parents[1] / "_conf_schema.json"
    return {k: v["default"] for k, v in json.loads(path.read_text("utf-8")).items()}


def test_install_and_wildcard(config):
    group = "qq:GroupMessage:101"
    direct = "qq:FriendMessage:202"
    assert not config["users"] and not config["enabled"]
    assert not config["allow_group_context"] and not config["allow_avatars"]
    assert config["edits"] and config["max_count"] == 3
    config.update(enabled=True, groups=["101"], private=True)
    assert not allowed(config, group, "202")
    assert not allowed(config, direct, "202")
    config["users"] = ["*"]
    assert allowed(config, group, "202") and allowed(config, group, "303")
    assert allowed(config, direct, "202")
    assert not allowed(config, "qq:GroupMessage:102", "202")
    assert not allowed(config, direct, "303")
    config["private"] = False
    assert not allowed(config, direct, "202")


@pytest.mark.parametrize("mode", ["images", "responses"])
@pytest.mark.parametrize("model", ["", "acme/paint", "image-v99", "vendor/demo"])
def test_defaults_never_depend_on_model(config, model, mode):
    assert config["profile"] == "custom"
    assert not any(
        config[k]
        for k in ("model", "complexity", "output_format", "max_pixels", "edit_no_store")
    )
    config.update(model=model, mode=mode)
    expected = {"model": model} if model else {}
    assert options(config) == {
        **expected,
        "size": "1024x1024",
        "quality": "high",
        "moderation": "low",
    }
    if mode == "images":
        assert options(config, "2:3", "medium") == {
            **expected,
            "size": "1024x1536",
            "quality": "medium",
            "moderation": "low",
        }
    else:
        with pytest.raises(Problem):
            options(config, "1:1")
    config["profile"] = "auto"
    assert options(config) == expected
    config.update(
        quality="ultra", size="512x768", output_format="jpeg", complexity="high"
    )
    assert options(config) == expected
    assert "留空" in option_hint(config)
    with pytest.raises(Problem):
        options(config, "1:1")


@pytest.mark.parametrize("alias", ["acme/paint", "image-v99"])
def test_custom_options_work_with_any_model(config, alias):
    config["moderation"] = ""
    config.update(
        profile="custom",
        size="",
        model=alias,
        quality="high",
        qualities=["vendor_custom", "draft_v2"],
    )
    assert options(config) == {"model": alias, "quality": "high"}
    assert options(config, quality="vendor_custom") == {
        "model": alias,
        "quality": "vendor_custom",
    }
    with pytest.raises(Problem):
        options(config, quality="unsupported")
    config.update(size="512x768", complexity="balanced", output_format="webp")
    assert options(config) == {
        "model": alias,
        "size": "512x768",
        "quality": "high",
        "complexity": "balanced",
        "output_format": "webp",
    }
    config.update(mode="responses")
    assert options(config)["complexity"] == "balanced"
    assert "vendor_custom" in option_hint(config)


def test_fixed_sizes(config):
    config["moderation"] = ""
    config.update(size="", quality="")
    config.update(
        profile="custom",
        sizes=["512x512", "720x720", "vertical_large", "portrait", "480x960"],
    )
    assert options(config) == {}
    assert options(config, "1:1") == {"size": "720x720"}
    assert options(config, "vertical_large") == {"size": "vertical_large"}
    assert options(config, "1:2") == {"size": "480x960"}
    with pytest.raises(Problem):
        options(config, "3:2")
    with pytest.raises(Problem):
        options(config, "1280x1280")


@pytest.mark.parametrize(
    ("ratio", "frame"),
    [
        ("1:1", "1440x1440"),
        ("16:9", "1920x1080"),
        ("9:16", "1080x1920"),
        ("1:4", "480x1920"),
        ("6:6", "1440x1440"),
        ("1000×800", "1000x800"),
    ],
)
def test_max_resolution_uses_operator_limits(config, ratio, frame):
    config["moderation"] = ""
    config.update(sizes=[], size="", quality="")
    config.update(
        profile="custom", max_pixels=2073600, max_edge=1920, step=8, max_ratio=4
    )
    assert options(config, ratio) == {"size": frame}


@pytest.mark.parametrize(
    "size", ["6:1", "1544x1544", "80x80", "501x500", "1928x800", "0:1", "99999:1"]
)
def test_invalid_frame(config, size):
    config.update(
        profile="custom",
        max_pixels=2073600,
        max_edge=1920,
        step=8,
        max_ratio=4,
        min_pixels=32000,
    )
    with pytest.raises(Problem):
        options(config, size)


def test_only_admin_config_can_enable_free_dimensions(config):
    config["moderation"] = ""
    config.update(sizes=[])
    config.update(profile="custom", size="512x512", quality="fast")
    assert options(config, "1:1") == {"size": "512x512", "quality": "fast"}
    with pytest.raises(Problem):
        options(config, "800x800")
    config.update(max_pixels=1000000)
    assert options(config, "1:1")["size"] == "1000x1000"
    config.update(min_pixels=2000000)
    with pytest.raises(Problem):
        options(config)


def test_decoding_budget_and_safe_option_values(config):
    config.update(profile="custom")
    for key, val in [
        ("size", "9000x9000"),
        ("qualities", ["no\nok"]),
        ("complexity", "wrong header"),
        ("output_format", "svg"),
        ("max_pixels", 99999999),
        ("step", 0),
        ("profile", "unknown"),
    ]:
        with pytest.raises(Problem):
            options({**config, key: val})
