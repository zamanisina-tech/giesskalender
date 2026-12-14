"""Catalog integrity (Wikidata-enriched species list) and the species search in the add-plant form."""
import base64
import json
import pathlib
import re
import subprocess
import unicodedata

import numpy as np
import pytest
from playwright.sync_api import expect

from conftest import FIXTURES
from test_e2e import MODEL_TIMEOUT, add_plant, assert_clean, card, open_app

ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "app/data"
PLANTS = json.loads((DATA / "plants.json").read_text(encoding="utf-8"))
STARTER_DB = pathlib.Path.home() / "Downloads" / "giesskalender-meine-pflanzen.json"
ORIGINAL_IDS = [  # the first catalog – saved plants reference these ids, they must never change
    "pilea", "pilosocereus", "euphorbia_trigona", "pelargonium", "schlumbergera", "gymnocalycium", "echinopsis",
    "cleistocactus", "gasteria", "aloe", "coleus", "epipremnum", "narcissus", "ficus_elastica", "peperomia",
    "ctenanthe", "calathea", "monstera", "sansevieria", "zamioculcas", "spathiphyllum", "phalaenopsis",
    "ficus_benjamina", "ficus_lyrata", "philodendron", "dracaena", "yucca", "chlorophytum", "strelitzia", "maranta",
    "anthurium", "hoya", "crassula", "echeveria", "haworthia", "alocasia", "tradescantia", "begonia", "kentia",
    "dypsis", "hedera", "nephrolepis", "poinsettia", "hippeastrum", "kalanchoe", "basil", "rosmarinus", "senecio",
    "cactus_generic", "succulent_generic"]


def test_catalog_integrity():
    ids = [p["id"] for p in PLANTS]
    assert len(ids) == len(set(ids)) >= 350
    assert ids[:len(ORIGINAL_IDS)] == ORIGINAL_IDS
    for p in PLANTS:
        assert re.fullmatch(r"[a-z_]{2,40}", p["id"]), p
        for key in ("summer", "winter"):
            assert type(p[key]) is int and 1 <= p[key] <= 90, (p["id"], key)
        assert type(p["recognize"]) is bool, p["id"]
        if "wikidata" in p:
            assert re.fullmatch(r"Q[1-9][0-9]*", p["wikidata"]), p["id"]
        if "inat_id" in p:
            assert type(p["inat_id"]) is int and p["inat_id"] > 0, p["id"]
        for key in ("en", "aliases"):
            values = p[key] if key == "en" else p.get(key, [])
            assert isinstance(values, list), (p["id"], key)
            assert values or key == "aliases", p["id"]
            for value in values:
                assert_clean_catalog_text(value, p["id"], key)
                if key == "aliases":
                    assert len(value) <= 60, (p["id"], value)
        for key in ("de", "latin", "tip", "light", "inat", "family"):
            if key != "family" or key in p:
                assert_clean_catalog_text(p[key], p["id"], key)
        assert len(p["de"]) <= 60, p["id"]  # valid as the user's default plant name


def assert_clean_catalog_text(value, species_id, field):
    assert isinstance(value, str) and value and value == value.strip(), (species_id, field)
    assert not re.search(r"[<>]|&(?:#\w+|\w+);", value), (species_id, field, value)
    assert not any(unicodedata.category(char) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for char in value), (
        species_id, field, repr(value)
    )


def historical_catalog(commit):
    return json.loads(subprocess.check_output(
        ["git", "show", f"{commit}:app/data/plants.json"], cwd=ROOT, encoding="utf-8",
    ))


def test_previous_species_ids_and_source_groups():
    previous = {p["id"] for p in historical_catalog("db9f8d6")}
    assert len(previous) == 169
    assert not previous - {p["id"] for p in PLANTS}
    source = json.loads((ROOT / "tools/catalog_source.json").read_text(encoding="utf-8"))
    source_ids = [p["id"] for p in source["species"]]
    assert len(source_ids) == len(set(source_ids))
    assert not set(source_ids).intersection(ORIGINAL_IDS)
    generated = {p["id"]: p["group"] for p in PLANTS if p["id"] not in ORIGINAL_IDS}
    assert generated == {p["id"]: p["group"] for p in source["species"]}
    assert set(generated.values()) <= source["groups"].keys()


def test_original_care_values_unchanged():
    old = historical_catalog("727bf04")
    assert {p["id"] for p in old} == set(ORIGINAL_IDS)
    now = {p["id"]: p for p in PLANTS}
    for o in old:
        for k in ("de", "latin", "summer", "winter", "light", "tip"):
            assert now[o["id"]][k] == o[k], (o["id"], k)


def test_recognition_data_covers_every_species():
    ids = [p["id"] for p in PLANTS]
    text = json.loads((DATA / "text-embeddings.json").read_text())
    assert text["labels"] == ids
    vectors = np.asarray(text["vectors"], dtype=np.float64)
    assert vectors.shape == (len(ids), 512)
    assert np.isfinite(vectors).all()
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4, rtol=0)

    protos = json.loads((DATA / "prototypes.json").read_text())
    recognised = {p["id"] for p in PLANTS if p["recognize"]}
    assert set(protos["labels"]) == recognised  # suggestions only for reliably separable species
    assert set(ORIGINAL_IDS) <= recognised and len(recognised) >= 80
    assert (protos["dim"], protos["scale"]) == (512, 127)
    raw = base64.b64decode(protos["data"], validate=True)
    assert len(raw) == len(protos["labels"]) * protos["dim"]
    quantized = np.frombuffer(raw, dtype=np.int8).reshape(-1, protos["dim"])
    assert quantized.min() >= -127
    decoded = quantized / protos["scale"]
    assert np.isfinite(decoded).all()
    np.testing.assert_allclose(np.linalg.norm(decoded, axis=1), 1, atol=0.02, rtol=0)


@pytest.mark.skipif(not STARTER_DB.is_file(), reason="Private starter backup is unavailable")
def test_private_starter_backup_retains_species(page, server):
    plants = json.loads(STARTER_DB.read_text(encoding="utf-8"))["plants"]
    expected = {p["uid"]: p.get("speciesId") for p in plants}
    assert set(expected.values()) - {None} <= {p["id"] for p in PLANTS}
    open_app(page, server)
    page.get_by_test_id("open-settings").click()
    page.get_by_test_id("import-input").set_input_files(str(STARTER_DB))
    expect(page.get_by_test_id("plant-card")).to_have_count(len(expected))
    imported = page.evaluate("""async () => Object.fromEntries(
        (await window.__app.store.listPlants()).map(p => [p.uid, p.speciesId])
    )""")
    assert imported == expected
    assert_clean(page, server)


def test_species_search_filters_and_selects(page, server):
    page.goto(server + "/app/")
    page.get_by_test_id("add-plant").click()
    search, select = page.get_by_test_id("species-search"), page.get_by_test_id("species-select")
    search.fill("farn")
    labels = select.locator("option").all_inner_texts()
    assert any("Nestfarn" in t for t in labels) and any("Schwertfarn" in t for t in labels)
    assert not any("Aloe" in t for t in labels)
    assert labels[0].endswith("Art wählen …")
    select.select_option("asplenium")
    expect(page.get_by_test_id("name")).to_have_value("Nestfarn")
    expect(page.get_by_test_id("care")).to_contain_text("Asplenium nidus")
    # Latin, accent-insensitive and multi-word search; the current choice is never dropped
    search.fill("goeppertia")
    labels = select.locator("option").all_inner_texts()
    assert any("Korbmarante" in t for t in labels) and any("Nestfarn" in t for t in labels)
    search.fill("geweih farn")
    assert any("Geweihfarn" in t for t in select.locator("option").all_inner_texts())
    search.fill("")
    assert select.locator("option").count() == len(PLANTS) + 1
    page.get_by_test_id("save").click()
    expect(page.get_by_test_id("plant-name")).to_have_text("Nestfarn")


ORIGINAL_CATEGORIES = {
    "indoor": {
        "pilea", "coleus", "epipremnum", "ficus_elastica", "peperomia", "ctenanthe", "calathea",
        "monstera", "zamioculcas", "spathiphyllum", "ficus_benjamina", "ficus_lyrata", "philodendron",
        "dracaena", "yucca", "chlorophytum", "strelitzia", "maranta", "hoya", "alocasia",
        "tradescantia", "begonia", "kentia", "dypsis", "hedera",
    },
    "balcony": {"pelargonium"},
    "herb": {"basil", "rosmarinus"},
    "succulent": {
        "pilosocereus", "euphorbia_trigona", "schlumbergera", "gymnocalycium", "echinopsis",
        "cleistocactus", "gasteria", "aloe", "sansevieria", "crassula", "echeveria", "haworthia",
        "kalanchoe", "senecio", "cactus_generic", "succulent_generic",
    },
    "flowering": {"narcissus", "anthurium", "poinsettia", "hippeastrum"},
    "special": {"phalaenopsis", "nephrolepis"},
}


def open_species_picker(page, server, view):
    open_app(page, server)
    if view == "add":
        page.get_by_test_id("add-plant").click()
        return "species", page.get_by_test_id("species-select")
    add_plant(page, species="pilea")
    card(page, "Ufopflanze").locator(".card-main").click()
    return "detail-species", page.get_by_test_id("detail-species")


def option_ids(select):
    return select.locator("option").evaluate_all("(options) => options.map(o => o.value).filter(Boolean)")


@pytest.mark.parametrize("view", ["add", "detail"])
def test_german_category_keyword_search(page, server, view):
    prefix, select = open_species_picker(page, server, view)
    search = page.get_by_test_id(f"{prefix}-search")
    for query, matching, other in [
        ("balkon", "pelargonium", "phalaenopsis"),
        ("kräuter", "rosmarinus", "aloe"),
        ("krauter", "basil", "aloe"),
        ("kaktus", "pilosocereus", "pelargonium"),
        ("sukkulent", "schlumbergera", "basil"),
        ("orchidee", "phalaenopsis", "aloe"),
        ("farn", "asplenium", "rosmarinus"),
        ("palme", "dypsis", "nephrolepis"),
        ("fleischfressend", "dionaea", "narcissus"),
    ]:
        search.fill(query)
        ids = option_ids(select)
        assert matching in ids and other not in ids, query
    assert_clean(page, server)


@pytest.mark.parametrize("view", ["add", "detail"])
def test_category_chips_cover_catalog_and_reset_on_reentry(page, server, view):
    prefix, select = open_species_picker(page, server, view)
    chips = page.get_by_test_id(f"{prefix}-categories")
    search = page.get_by_test_id(f"{prefix}-search")
    expect(chips).to_have_role("group")
    expect(chips).to_have_accessible_name("Pflanzenkategorie filtern")
    if view == "detail":
        # Clear the saved choice while measuring membership, as it is kept in every result list.
        select.select_option("")
    all_chip = chips.get_by_test_id(f"{prefix}-cat-all")
    expect(all_chip).to_have_attribute("aria-pressed", "true")
    expected_ids = {p["id"] for p in PLANTS}
    seen = set()
    for category, original_ids in ORIGINAL_CATEGORIES.items():
        chip = chips.get_by_test_id(f"{prefix}-cat-{category}")
        chip.focus()
        chip.press("Space")
        expect(chip).to_have_attribute("aria-pressed", "true")
        expect(chips.get_by_role("button", pressed=True)).to_have_count(1)
        ids = set(option_ids(select))
        assert ids.intersection(ORIGINAL_IDS) == original_ids
        seen.update(ids)
    assert seen == expected_ids

    all_chip.tap()
    expect(all_chip).to_have_attribute("aria-pressed", "true")
    expect(select.locator("option")).to_have_count(len(PLANTS) + 1)
    select.select_option("pilea")
    succulent = chips.get_by_test_id(f"{prefix}-cat-succulent")
    succulent.tap()
    expect(select).to_have_value("pilea")
    search.fill("aloe")
    both = set(option_ids(select))
    assert {"pilea", "aloe"} <= both
    all_chip.tap()
    text_only = set(option_ids(select))
    assert both <= text_only
    search.fill("palme")
    assert "dypsis" in option_ids(select)
    succulent.tap()
    assert "dypsis" not in option_ids(select)
    search.fill("kein passender suchbegriff")
    assert option_ids(select) == ["pilea"]
    expect(select).to_have_value("pilea")
    expect(select.locator("option").first).to_have_text("0 Treffer – Art wählen …")

    page.get_by_role("button", name="Zurück").click()
    if view == "add":
        page.get_by_test_id("add-plant").click()
    else:
        card(page, "Ufopflanze").locator(".card-main").click()
        expect(select).to_have_value("pilea")
    expect(all_chip).to_have_attribute("aria-pressed", "true")
    expect(search).to_have_value("")
    expect(select.locator("option")).to_have_count(len(PLANTS) + 1)
    assert_clean(page, server)


@pytest.mark.parametrize("view", ["add", "detail"])
def test_species_picker_has_accessible_name(page, server, view):
    _, select = open_species_picker(page, server, view)
    expect(select).to_have_accessible_name(re.compile(r"\bArt\b|Pflanzenart", re.IGNORECASE), timeout=1_000)


@pytest.mark.parametrize("view", ["add", "detail"])
def test_species_chip_touch_target_height(page, server, view):
    prefix, _ = open_species_picker(page, server, view)
    chip = page.get_by_test_id(f"{prefix}-cat-all")
    assert chip.bounding_box()["height"] >= 44  # the app's shared mobile chip target


def test_recognized_species_is_selected_while_add_filter_is_active(page, server):
    photo = FIXTURES / "IMG_8879.jpg"
    if not photo.is_file():
        pytest.skip("Private Aloe fixture photo is unavailable")
    prefix, select = open_species_picker(page, server, "add")
    page.get_by_test_id(f"{prefix}-cat-herb").click()
    search = page.get_by_test_id(f"{prefix}-search")
    search.fill("rosmarin")
    assert "aloe" not in option_ids(select)
    page.get_by_test_id("photo-input").set_input_files(str(photo))
    suggestion = page.get_by_test_id("suggestion").filter(has_text="Aloe").first
    expect(suggestion).to_be_visible(timeout=MODEL_TIMEOUT)
    expect(select).to_have_value("aloe")
    suggestion.click()
    expect(page.get_by_test_id("care")).to_contain_text("Aloe")
    expect(search).to_have_value("rosmarin")
    expect(select).to_have_value("aloe", timeout=1_000)
    assert_clean(page, server)
