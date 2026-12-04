from functools import cache
from pathlib import Path
from unicodedata import category, normalize

from reviews.models import Cafe


UNKNOWN = "Desconocida"


def normalized_label(value):
    letters = (character for character in normalize("NFD", value.casefold()) if category(character) != "Mn")
    return " ".join("".join(letters).split())


PROVINCES = {
    normalized_label(label): code
    for code, name in Cafe.PROVINCE_CHOICES if code
    for label in (code, name)
}
PROVINCES["capital federal"] = "CABA"
PROVINCES["tierra del fuego, antartida e islas del atlantico sur"] = "Tierra del Fuego"


@cache
def locality_catalog():
    with Path(__file__).with_name("localidades.tsv").open(encoding="utf-8") as file:
        catalog = {
            (province, normalized_label(name)): name
            for province, name in (line.rstrip("\n").split("\t") for line in file)
        }
    for alias in ("CABA", "Capital Federal", "Ciudad Autónoma de Buenos Aires"):
        catalog["CABA", normalized_label(alias)] = "Ciudad de Buenos Aires"
    return catalog


def validated_location(province, locality):
    canonical_province = PROVINCES.get(normalized_label(province), UNKNOWN)
    canonical_locality = locality_catalog().get((canonical_province, normalized_label(locality)), UNKNOWN)
    return canonical_province, canonical_locality
