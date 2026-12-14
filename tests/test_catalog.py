"""Catalog integrity (Wikidata-enriched species list) and the species search in the add-plant form."""
import base64
import json
import pathlib
import re
import subprocess

from playwright.sync_api import expect

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLANTS = json.loads((ROOT / "app/data/plants.json").read_text())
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
    assert len(ids) == len(set(ids)) >= 150
    assert ids[:len(ORIGINAL_IDS)] == ORIGINAL_IDS
    for p in PLANTS:
        assert re.fullmatch(r"[a-z_]{2,40}", p["id"])  # same rule as store.js validation
        assert 1 <= p["summer"] <= 90 and 1 <= p["winter"] <= 90
        assert p["de"] and p["latin"] and p["en"] and p["tip"] and p["light"]
        assert all(isinstance(a, str) and len(a) <= 60 for a in p.get("aliases", []))


def test_original_care_values_unchanged():
    old = json.loads(subprocess.run(["git", "show", "727bf04:app/data/plants.json"], cwd=ROOT,
                                    capture_output=True, text=True, check=True).stdout)
    now = {p["id"]: p for p in PLANTS}
    for o in old:
        for k in ("de", "latin", "summer", "winter", "light", "tip"):
            assert now[o["id"]][k] == o[k], (o["id"], k)


def test_recognition_data_covers_every_species():
    ids = [p["id"] for p in PLANTS]
    text = json.loads((ROOT / "app/data/text-embeddings.json").read_text())
    assert text["labels"] == ids
    protos = json.loads((ROOT / "app/data/prototypes.json").read_text())
    recognised = {p["id"] for p in PLANTS if p["recognize"]}
    assert set(protos["labels"]) == recognised  # suggestions only for reliably separable species
    assert set(ORIGINAL_IDS) <= recognised and len(recognised) >= 80
    assert len(base64.b64decode(protos["data"])) == len(protos["labels"]) * protos["dim"]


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
