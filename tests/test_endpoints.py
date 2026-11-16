import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import engine_beeble  # noqa: E402, F401

ENDPOINTS_DIR = Path(__file__).resolve().parent.parent / "engine_beeble" / "endpoints"

CATEGORY_DIRS = {
    "IMG": "IMG-Models",
    "VID": "VID-Models",
    "TXT": "TXT-Models",
    "VISION": "Vision-Models",
}

VALID_TYPES = {"select", "text", "integer", "number", "boolean"}


def _load_all() -> dict[str, list[dict]]:
    out = {}
    for category, dir_name in CATEGORY_DIRS.items():
        entries = []
        for toml_file in sorted((ENDPOINTS_DIR / dir_name).glob("*.toml")):
            with open(toml_file, "rb") as f:
                entries.append(tomllib.load(f))
        out[category] = entries
    return out


PRODUCT_ENDPOINTS = {
    "switchx/switchx-1.0",
    "switchx/switchx-2.0",
    "switchx/switchx-3.0",
    "switchx_finish/switchx-2.0",
    "switchx_finish/switchx-3.0",
    "background_remover/matanyone",
    "vfx_passes/switchlight-3",
    "sdr_to_hdr/sdr-to-hdr-1",
    "sdr_to_hdr/sdr-to-hdr-2",
    "reframe/reframe-1",
}
SWITCHX_API = {"switchx-image", "switchx-video"}


def _switchx_api():
    return [(c, ep) for c, eps in _load_all().items() for ep in eps if ep["endpoint"] in SWITCHX_API]


def _products():
    return [ep for eps in _load_all().values() for ep in eps if "/" in ep["endpoint"]]


def test_catalog_counts():
    catalog = _load_all()
    assert [ep["endpoint"] for ep in catalog["IMG"]] == ["switchx-image"]
    assert {ep["endpoint"] for ep in catalog["VID"]} == PRODUCT_ENDPOINTS | {"switchx-video"}
    assert len(catalog["VID"]) == len(PRODUCT_ENDPOINTS) + 1
    assert len(catalog["TXT"]) == 0
    assert len(catalog["VISION"]) == 0


def test_every_toml_has_required_keys():
    catalog = _load_all()
    for category, entries in catalog.items():
        for ep in entries:
            assert ep["id"], f"{category}: missing id"
            assert ep["label"], f"{ep['id']}: missing label"
            assert ep["category"] == category, f"{ep['id']}: category mismatch"
            assert ep["platform"] == "beeble", f"{ep['id']}: platform must be beeble"
            assert ep["endpoint"], f"{ep['id']}: missing endpoint"
            assert ep["description"], f"{ep['id']}: missing description"


def test_ids_unique_within_category():
    catalog = _load_all()
    for category, entries in catalog.items():
        ids = [ep["id"] for ep in entries]
        assert len(ids) == len(set(ids)), f"duplicate ids in {category}"


def test_select_params_have_options():
    catalog = _load_all()
    for category, entries in catalog.items():
        for ep in entries:
            for name, param in ep.get("params", {}).items():
                if param.get("type") == "select":
                    options = param.get("options") or []
                    assert options, f"{ep['id']}: select param {name} has no options"
                    values = [o["value"] for o in options]
                    assert param.get("default") in values, (
                        f"{ep['id']}: default for {name} not in options"
                    )


def test_params_have_valid_types():
    catalog = _load_all()
    for category, entries in catalog.items():
        for ep in entries:
            for name, param in ep.get("params", {}).items():
                assert param.get("type") in VALID_TYPES, f"{ep['id']}: bad type for {name}"
                assert param.get("label"), f"{ep['id']}: missing label for {name}"


def test_general_image_url_param_is_source_uri():
    for category, ep in _switchx_api():
        general = ep.get("general", {})
        assert general.get("image_url_param") == "source_uri", (
            f"{ep['id']}: image_url_param must be source_uri"
        )
        assert "reference_image_uri" in general.get("slots", [])
        assert "alpha_uri" in general.get("slots", [])
        assert "source_uri" in general.get("required_slots", [])


def test_generation_type_default_matches_category():
    for category, eps in _load_all().items():
        for ep in eps:
            if "generation_type" not in ep["params"]:
                continue
            default = ep["params"]["generation_type"]["default"]
            expected = "video" if category == "VID" else "image"
            assert default == expected, f"{ep['id']}: generation_type default mismatch"


def test_alpha_mode_options_cover_enum():
    for category, ep in _switchx_api():
        values = [o["value"] for o in ep["params"]["alpha_mode"]["options"]]
        assert values == ["auto", "fill", "select", "custom"]


def test_switchx_api_resolution_is_a_number_and_billing_is_offered():
    for category, ep in _switchx_api():
        assert [o["value"] for o in ep["params"]["max_resolution"]["options"]] == [720, 1080]
        assert ep["params"]["max_resolution"]["default"] == 1080
        assert [o["value"] for o in ep["params"]["billing_unit"]["options"]] == ["usd", "credits"]


def test_products_take_source_and_bill_credits():
    for ep in _products():
        params, general = ep["params"], ep.get("general", {})
        assert [o["value"] for o in params["billing_unit"]["options"]] == ["credits"]
        if ep["endpoint"].startswith("switchx_finish/"):
            assert set(params) - {"billing_unit", "idempotency_key", "max_credits", "callback_url"} == {
                "parent_job_id",
                "target_resolution",
            }
            assert [o["value"] for o in params["target_resolution"]["options"]] == [1080, 2160]
            assert general.get("slots") == [] and "image_url_param" not in general
        else:
            assert general["image_url_param"] == "source"
            assert not set(general["slots"]) & {"source_uri", "reference_image_uri", "alpha_uri"}
